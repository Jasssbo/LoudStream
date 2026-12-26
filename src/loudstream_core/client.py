"""The connection of a window to the service. Starts the service if there is none.

The window reads attributes and sends commands; it never waits. A thread of its own talks to the
service, connects again after a loss, and starts another service if the old one has crashed.
"""

import json
import logging
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable, Collection, Sequence
from multiprocessing.connection import Client, Connection
from pathlib import Path

from . import __version__
from .heartbeat import BEAT_SEC, Heartbeat, login_session, read_beat
from .monitor import StreamSnapshot
from .notifier import MailHealth
from .presets import PresetStream
from .service import FILE_NAME, HOST, Request, State, introduce
from .settings import Settings
from .stream_worker import DisplayData

log = logging.getLogger(__name__)

_TURN_SEC = 0.1             # while curves are shown
_HIDDEN_TURN_SEC = 0.25
_RETRY_SEC = 0.25
_ANSWER_LOOKS = 20          # of one second each: a PC that was asleep does not count as silence
_PATIENCE_SEC = 60.0        # with a service that starts or hangs, before there is another one
_SLOWEST_START_SEC = 60.0


def _number(version: str) -> tuple[int, ...]:
    return tuple(int(x) if x.isdigit() else 0 for x in version.split("."))


class ServiceClient:
    """``start(again)`` starts the service; ``again``: with the streams that were monitored last."""

    def __init__(self, folder: Path, start: Callable[[bool], subprocess.Popen],
                 clock: Callable[[], float] = time.monotonic):
        self._folder, self._start, self._clock = folder, start, clock
        self.connected = False
        self.started_service = False        # by this window, and not found running
        self.began_monitoring = False       # by this window, and not only taken over
        self.heard = False                  # what follows is known, though it may be out of date
        self.streams: dict[int, PresetStream] = {}
        self.settings: Settings | None = None       # None until they are known
        self.preset = ""
        self.windows = 0
        self.problems: list[str] = []
        self._status = "Monitoring is starting"
        self._health: MailHealth | None = None
        self._snapshots: dict[int, StreamSnapshot] = {}
        self._displays: dict[int, tuple[int, tuple]] = {}       # (version, curves)
        self._version = 0
        self._commands: deque[tuple] = deque()
        self._shown: frozenset[int] = frozenset()
        self._process: subprocess.Popen | None = None
        self.was_connected = False
        self._heard_at = clock()        # or began to wait
        self._tries, self._may_start_at = 0, float("-inf")
        self._stop_delivered = False
        self._closing = threading.Event()
        self._wake = threading.Event()
        self._thread = threading.Thread(target=self._run, name="service client", daemon=True)

    # ── commands ─────────────────────────────────────────────────────────────
    def open(self) -> None:
        self._thread.start()

    def _send(self, *command) -> None:
        self._commands.append(command)
        self._wake.set()

    def add(self, streams: Sequence[PresetStream], preset: str | None = None) -> None:
        self._send("add", list(streams), preset)

    def replace(self, streams: Sequence[PresetStream], preset: str) -> None:
        self._send("replace", list(streams), preset)

    def remove(self, *stream_ids: int) -> None:
        self._send("remove", *stream_ids)

    def rename(self, stream_id: int, name: str) -> None:
        self._send("rename", stream_id, name)

    def configure(self, settings: Settings) -> None:
        self._send("configure", settings)

    def show(self, stream_ids: Collection[int]) -> None:
        """Curves are calculated and sent only for these streams."""
        self._shown = frozenset(stream_ids)
        self._wake.set()

    def close(self, stop_service: bool) -> None:
        """Commands that were given before are still delivered."""
        if stop_service:
            self._send("stop")
        self._closing.set()
        self._wake.set()
        if self._thread.is_alive():
            self._thread.join(5)
        if stop_service and not self._stop_delivered:   # it was not reached: it may just be starting
            self._end_own_process()
            Heartbeat(self._folder, lambda: True, login_session()).stop(closed_by_user=True)

    # ── results ──────────────────────────────────────────────────────────────
    def snapshot(self, stream_id: int) -> StreamSnapshot | None:
        """None if nothing is known, also while there is no connection: old values would look good."""
        return self._snapshots.get(stream_id)

    def copy_display(self, stream_id: int, into: DisplayData) -> bool:
        version, curves = self._displays.get(stream_id, (0, None))
        if curves is None or into.version == version:
            return False
        into.waveform, into.spectrum, into.spectrum_x = curves
        into.version = version
        return True

    @property
    def health(self) -> MailHealth:
        return self._health if self.connected and self._health else MailHealth(self._status, 0)

    # ── connection ───────────────────────────────────────────────────────────
    def _run(self) -> None:
        while not self._closing.is_set():
            try:
                if connection := self._connect():
                    with connection:
                        self._talk(connection)
                else:
                    self._provide_service()
            except (EOFError, OSError) as exc:
                log.info("No connection to the service: %s", exc or type(exc).__name__)
            except Exception:
                log.exception("The connection to the service failed")
            self._lost()
            self._closing.wait(_RETRY_SEC)

    def _connect(self) -> Connection | None:
        """None if there is no service. Raises OSError if there is one that does not answer."""
        try:
            entry = json.loads((self._folder / FILE_NAME).read_text(encoding="utf-8"))
            port, key = int(entry["port"]), bytes.fromhex(entry["key"])
            connection = Client((HOST, port))
        except (OSError, ValueError, KeyError, TypeError):
            return None
        try:
            if not introduce(connection, key):
                connection.close()
                return None         # another program has this port now
            version = self._receive(connection)
        except (OSError, EOFError):
            connection.close()
            if self._clock() - self._heard_at > _PATIENCE_SEC:
                return None         # it hangs
            raise
        if version != __version__:
            connection.close()
            if _number(version) > _number(__version__):
                self._status = f"LoudStream {version} is monitoring. This window is version {__version__}"
                raise OSError(self._status)
            log.warning("Replacing the service of version %s", version)
            self._heard_at = float("-inf")
            self.was_connected = True      # its streams are taken over
            return None
        return connection

    @staticmethod
    def _receive(connection: Connection):
        for _ in range(_ANSWER_LOOKS):
            if connection.poll(1.0):
                return connection.recv()
        raise TimeoutError("The service does not answer")

    def _talk(self, connection: Connection) -> None:
        while True:
            self._wake.clear()
            commands = [self._commands.popleft() for _ in range(len(self._commands))]
            connection.send(Request(commands, self._shown))
            self._take(self._receive(connection))
            self._stop_delivered |= ("stop",) in commands
            if self._closing.is_set() and not self._commands:
                return
            self._wake.wait(_TURN_SEC if self._shown else _HIDDEN_TURN_SEC)

    def _take(self, state: State) -> None:
        self._heard_at = self._clock()
        self._tries = 0
        if state.snapshots is not None:
            self._snapshots, self._health = state.snapshots, state.health
        for stream_id, curves in state.displays.items():
            self._version += 1
            self._displays[stream_id] = self._version, curves
        if state.settings is not None:
            self.settings = state.settings
        self.preset, self.windows = state.preset, state.windows
        self.problems += state.problems
        if state.streams is not None:
            self._displays = {i: d for i, d in self._displays.items() if i in state.streams}
            self.streams = state.streams
        self.connected = self.was_connected = self.heard = True

    def _lost(self) -> None:
        if self.connected:
            self._status = "Monitoring was interrupted and is starting again"
        self.connected = False
        self._snapshots, self._displays = {}, {}
        # The numbers of the streams are no longer valid
        for command in [c for c in self._commands if c[0] in ("remove", "rename")]:
            self._commands.remove(command)

    def _provide_service(self) -> None:
        now = self._clock()
        if self._process and self._process.poll() is None:
            if now - self._heard_at < _PATIENCE_SEC:
                return
            log.error("The service does not answer; ending it")
            self._end_own_process()
        if now < self._may_start_at:
            return
        beat = read_beat(self._folder)
        if self.was_connected and beat and beat.closed:
            self._status = "Monitoring was stopped. Open LoudStream again to start it"
            return
        alive = beat and not beat.closed and abs(time.time() - beat.changed) < 3 * BEAT_SEC
        if alive and not self.was_connected and now - self._heard_at < _PATIENCE_SEC:
            return      # it is just starting, e.g. by the watchdog
        if self._process and self._process.returncode:
            self._status = "Monitoring could not be started. See loudstream.log in the folder for logs"
        self._tries += 1
        self._may_start_at = now + min(2.0 ** self._tries, _SLOWEST_START_SEC)
        self._heard_at = now
        again = self.was_connected or bool(alive)
        self.began_monitoring = not again       # before the start: the window may be closing now
        try:
            self._process = self._start(again)
            self.started_service = True
        except OSError as exc:
            log.error("The service could not be started: %s", exc)
            self._status = f"Monitoring could not be started: {exc}"

    def _end_own_process(self) -> None:
        process, self._process = self._process, None
        if process and process.poll() is None:
            process.kill()
            process.wait(10)
