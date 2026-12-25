"""The one place where streams are monitored and configured. Windows only show it and send commands.

Each window has a connection of its own and takes turns with the service: it sends a
:class:`Request`, the service answers with a :class:`State`. The service never waits for a window
anywhere else, so a window that hangs, crashes or is closed cannot disturb the monitoring.

Only programs of the same user on this computer can connect: the port is open on the loopback
address alone, and both sides must prove that they know the key in ``service.json``.
"""

import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from multiprocessing.connection import Client, Connection, Listener
from pathlib import Path

from . import __version__
from .monitor import Monitor, StreamSnapshot
from .notifier import MailHealth
from .presets import MAX_STREAMS, PresetStream, is_valid_stream_url
from .settings import Settings, write_atomic
from .stream_worker import DisplayData

log = logging.getLogger(__name__)

FILE_NAME = "service.json"
HOST = "127.0.0.1"
HANDSHAKE_SEC = 5.0
_SNAPSHOT_SEC = 0.2         # the monitor looks at the streams every 0.25 s
_START_GAP_SEC = 0.1        # between two new streams, for the sake of the network


@dataclass(frozen=True)
class Request:
    commands: list[tuple] = field(default_factory=list)     # (name, *arguments), see COMMANDS
    shown: frozenset[int] = frozenset()                     # streams whose curves are wanted


@dataclass
class State:
    """``None`` stands for: as before."""

    streams: dict[int, PresetStream] | None = None
    preset: str = ""                                    # the one that was loaded last
    settings: Settings | None = None
    snapshots: dict[int, StreamSnapshot] | None = None
    displays: dict[int, tuple] = field(default_factory=dict)    # (waveform, spectrum, its x axis)
    health: MailHealth | None = None
    windows: int = 1
    problems: list[str] = field(default_factory=list)   # of the start, told once


# ── handshake ────────────────────────────────────────────────────────────────
def _hear(connection: Connection) -> bytes:
    if not connection.poll(HANDSHAKE_SEC):
        raise TimeoutError("no answer")
    return connection.recv_bytes(200)


def _proof(key: bytes, side: bytes, *nonces: bytes) -> bytes:
    return hmac.digest(key, side + b"".join(nonces), hashlib.sha256)


def admit(connection: Connection, key: bytes) -> bool:
    """The side of the service. Nothing is unpickled before the other side has proved itself."""
    ours = secrets.token_bytes(32)
    connection.send_bytes(ours)
    answer = _hear(connection)
    theirs, proof = answer[:32], answer[32:]
    if not hmac.compare_digest(proof, _proof(key, b"window", ours, theirs)):
        return False
    connection.send_bytes(_proof(key, b"service", ours, theirs))
    return True


def introduce(connection: Connection, key: bytes) -> bool:
    """The side of the window."""
    theirs, ours = _hear(connection), secrets.token_bytes(32)
    connection.send_bytes(ours + _proof(key, b"window", theirs, ours))
    return hmac.compare_digest(_hear(connection), _proof(key, b"service", theirs, ours))


# ── service ──────────────────────────────────────────────────────────────────
class _Window:
    """What one window has seen so far."""

    def __init__(self):
        self.streams_seen = self.settings_seen = -1
        self.snapshots_at = float("-inf")
        self.shown: frozenset[int] = frozenset()
        self.sent: dict[int, DisplayData] = {}


class Service:
    COMMANDS = ("add", "replace", "remove", "rename", "configure", "stop")

    def __init__(self, monitor: Monitor, settings: Settings, problems: Sequence[str] = ()):
        self._monitor = monitor
        self._settings, self._settings_version = settings, 0
        self._streams: dict[int, PresetStream] = {}
        self._preset, self._version = "", 0
        self._problems = list(problems)
        self._windows: list[_Window] = []
        self._lock = threading.RLock()
        self.stopped_by_user = threading.Event()
        self._path: Path | None = None
        self._listener: Listener | None = None
        self._thread: threading.Thread | None = None
        self._key = secrets.token_bytes(32)
        self._closing = False

    # ── commands ─────────────────────────────────────────────────────────────
    def add(self, streams: Sequence[PresetStream], preset: str | None = None) -> None:
        with self._lock:
            known = {s.url for s in self._streams.values()}
            new = []
            for s in streams:
                if s.url not in known and is_valid_stream_url(s.url) and len(known) < MAX_STREAMS:
                    known.add(s.url)
                    new.append(PresetStream(s.name.strip(), s.url, s.email))
            for n, s in enumerate(new):
                self._streams[self._monitor.add(s.url, s.name, s.email, n * _START_GAP_SEC)] = s
            self._preset = self._preset if preset is None else preset
            self._version += 1

    def replace(self, streams: Sequence[PresetStream], preset: str = "") -> None:
        with self._lock:
            self.remove(*self._streams)
            self.add(streams, preset)

    def remove(self, *stream_ids: int) -> None:
        with self._lock:
            for stream_id in stream_ids:
                if self._streams.pop(stream_id, None):
                    self._monitor.remove(stream_id)
            self._version += 1

    def rename(self, stream_id: int, name: str) -> None:
        with self._lock:
            if old := self._streams.get(stream_id):
                self._streams[stream_id] = PresetStream(name, old.url, old.email)
                self._monitor.rename(stream_id, name)
                self._version += 1

    def configure(self, settings: Settings) -> None:
        with self._lock:
            self._settings = settings
            self._settings_version += 1
            self._monitor.configure(settings)

    def stop(self) -> None:
        log.info("A window ends the monitoring")
        self.stopped_by_user.set()

    # ── state ────────────────────────────────────────────────────────────────
    @property
    def streams(self) -> dict[int, PresetStream]:
        with self._lock:
            return dict(self._streams)

    @property
    def windows(self) -> int:
        return len(self._windows)

    def _answer(self, window: _Window, request: Request) -> State:
        for name, *arguments in request.commands:
            try:
                if name not in self.COMMANDS:
                    raise ValueError(f"unknown command {name!r}")
                getattr(self, name)(*arguments)
            except Exception:
                log.exception("A command of a window failed")
        if request.shown != window.shown:
            window.shown = request.shown
            window.sent = {i: window.sent.get(i) or DisplayData.empty() for i in request.shown}
            self._show()
        with self._lock:
            state = State(preset=self._preset, windows=len(self._windows))
            state.problems, self._problems = self._problems, []
            if window.streams_seen != self._version:
                window.streams_seen, state.streams = self._version, dict(self._streams)
            if window.settings_seen != self._settings_version:
                window.settings_seen, state.settings = self._settings_version, self._settings
            ids = list(self._streams)
        if state.streams is not None or time.monotonic() - window.snapshots_at >= _SNAPSHOT_SEC:
            window.snapshots_at = time.monotonic()
            state.snapshots = {i: s for i in ids if (s := self._monitor.snapshot(i))}
            state.health = self._monitor.health
        for stream_id, display in window.sent.items():
            if self._monitor.copy_display(stream_id, display):
                state.displays[stream_id] = display.waveform, display.spectrum, display.spectrum_x
        return state

    def _show(self) -> None:
        with self._lock:
            self._monitor.show(frozenset().union(*(w.shown for w in self._windows)))

    # ── connections ──────────────────────────────────────────────────────────
    def open(self, folder: Path) -> None:
        self._path = folder / FILE_NAME
        self._listener = Listener((HOST, 0), backlog=8)
        self.keep_running()

    def keep_running(self) -> None:
        """Call this often: windows must always find the service, also after another one has ended."""
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._accept, name="service", daemon=True)
            self._thread.start()
        entry = json.dumps({"port": self._listener.address[1], "key": self._key.hex(), "pid": os.getpid()})
        try:
            if self._path.exists() and self._path.read_text(encoding="utf-8") == entry:
                return
            write_atomic(self._path, entry)     # readable by this user only
        except (OSError, ValueError) as exc:
            log.debug("Could not write %s: %s", self._path.name, exc)

    def close(self) -> None:
        already, self._closing = self._closing, True
        if self._listener and not already:
            try:    # closing alone does not wake the thread that waits for a window
                Client(self._listener.address).close()
            except OSError:
                pass
            self._listener.close()

    def _accept(self) -> None:
        while not self._closing:
            try:
                connection = self._listener.accept()
            except OSError as exc:
                if not self._closing:
                    log.error("A window could not connect: %s", exc)
                    time.sleep(1)
                continue
            if self._closing:
                connection.close()
                return
            threading.Thread(target=self._serve, args=(connection,), name="window", daemon=True).start()

    def _serve(self, connection: Connection) -> None:
        window = _Window()
        try:
            if not admit(connection, self._key):
                log.warning("A connection without the right key was refused")
                return
            connection.send(__version__)
            with self._lock:
                self._windows.append(window)
            while True:
                connection.send(self._answer(window, connection.recv()))
        except (EOFError, OSError):
            pass        # the window was closed
        except Exception:
            log.exception("Lost the connection to a window")
        finally:
            connection.close()
            with self._lock:
                if window in self._windows:
                    self._windows.remove(window)
                    self._show()
