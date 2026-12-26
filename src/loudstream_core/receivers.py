"""Receives the streams in child processes, so that more than one processor core can be used.

Python runs one thread at a time: from about 50 streams on, a single process falls behind the
audio. :class:`RemoteWorker` looks like a ``StreamWorker`` to the monitor, but its thread runs in a
child process together with up to ``STREAMS_PER_PROCESS`` others.

Parent and child take turns on one pipe: the child reports, the parent answers with commands. So
neither can wait for the other to read, and a child that no longer reports is noticed and replaced.
A child ends by itself when the pipe closes, also if the parent was killed.
"""

import dataclasses
import itertools
import logging
import multiprocessing
import os
import signal
import threading
import time
import traceback
from collections import deque
from dataclasses import dataclass, field

from .alerts import Reading
from .one_core import OneCore
from .settings import Settings
from .stream_worker import SPECTRUM_FLOOR_DB, DisplayData, Levels, StreamWorker, fft_tables
from .usage import Usage, measure

log = logging.getLogger(__name__)

STREAMS_PER_PROCESS = 32
_TURN_SEC = 0.1          # while something is shown
_HIDDEN_TURN_SEC = 0.25  # as often as the monitor looks
_USAGE_EVERY_SEC = 60.0
_START_SEC = 60.0       # until the first report; a virus scanner may take its time
_SILENT_SEC = 10.0      # without a report: twice this long, and the child is ended


@dataclass(frozen=True)
class Status:
    reading: Reading = Reading(False)
    levels: Levels = Levels()
    error: str = ""
    answered_at: float | None = None
    failure: str = ""
    title: str | None = None


@dataclass
class Report:
    """What a child says in its turn."""

    statuses: dict[int, Status] = field(default_factory=dict)
    displays: dict[int, tuple] = field(default_factory=dict)    # (waveform, spectrum, sample rate)
    logs: list[tuple[str, int, str]] = field(default_factory=list)
    used: tuple[Usage, float] | None = None     # and seconds of processor time


# ── child process ────────────────────────────────────────────────────────────
class _LogBuffer(logging.Handler):
    """Two processes cannot share a rotating log file: the parent writes for all."""

    def __init__(self):
        super().__init__()
        self.lines: deque[tuple[str, int, str]] = deque(maxlen=500)

    def emit(self, record: logging.LogRecord) -> None:
        text = record.getMessage()
        if record.exc_info:
            text += "\n" + "".join(traceback.format_exception(*record.exc_info)).rstrip()
        self.lines.append((record.name, record.levelno, text))

    def take(self) -> list[tuple[str, int, str]]:
        return [self.lines.popleft() for _ in range(len(self.lines))]


class _Receivers:
    """The streams of one child process."""

    def __init__(self):
        self.workers: dict[int, StreamWorker] = {}
        self._sent: dict[int, DisplayData] = {}
        self._next_usage = 0.0

    def add(self, number: int, url: str, settings: Settings, delay: float, seed: Status, shown: bool) -> None:
        worker = StreamWorker(url, settings)
        worker.resume_from(seed.reading, seed.answered_at)
        worker.shown = shown
        self.workers[number], self._sent[number] = worker, DisplayData.empty()
        worker.start(delay)

    def remove(self, number: int) -> None:
        self._sent.pop(number, None)
        if worker := self.workers.pop(number, None):
            worker.stop()

    def configure(self, number: int, settings: Settings) -> None:
        if worker := self.workers.get(number):
            worker.settings = settings

    def show(self, number: int, shown: bool) -> None:
        if worker := self.workers.get(number):
            worker.shown = shown

    def report(self) -> Report:
        report = Report()
        for number, w in self.workers.items():
            report.statuses[number] = Status(w.reading(), w.levels, w.error, w.answered_at, w.failure,
                                              w.title)
            display = self._sent[number]
            if w.shown and w.copy_display(display):
                report.displays[number] = display.waveform, display.spectrum, w.sample_rate
        if time.monotonic() >= self._next_usage:
            self._next_usage = time.monotonic() + _USAGE_EVERY_SEC
            try:
                report.used = measure(), time.process_time()
            except OSError:
                pass
        return report


def _serve(pipe, number: int) -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)    # Ctrl+C in a terminal reaches children, too
    buffer = _LogBuffer()
    logging.basicConfig(level=logging.INFO, handlers=[buffer], force=True)
    core = OneCore(number)
    receivers = _Receivers()
    try:
        while True:
            report = receivers.report()
            report.logs = buffer.take()
            pipe.send(report)
            commands = pipe.recv()
            for name, *values in commands:
                if name == "end":
                    os._exit(0)
                getattr(receivers, name)(*values)
            if not commands:
                shown = any(w.shown for w in receivers.workers.values())
                pause, began = _TURN_SEC if shown else _HIDDEN_TURN_SEC, time.monotonic()
                time.sleep(pause)
                core.woke_up(time.monotonic() - began - pause)
    except (EOFError, OSError):     # the parent has gone
        os._exit(0)                 # threads may still wait for the network


# ── parent process ───────────────────────────────────────────────────────────
class _Host:
    """One child process, seen from the parent."""

    def __init__(self, limit: int, number: int, clock=time.monotonic):
        self.limit, self.number, self._clock = limit, number, clock
        self.workers: dict[int, RemoteWorker] = {}
        self.used: tuple[Usage, float] | None = None
        self.ending = False
        self._commands: deque[tuple] = deque()
        self._heard_at: float | None = None
        self._began = clock()
        self._late_since: float | None = None
        context = multiprocessing.get_context("spawn")      # fork would copy locks held by threads
        self._pipe, theirs = context.Pipe()
        self.process = context.Process(target=_serve, args=(theirs, number), name="receivers", daemon=True)
        self.process.start()
        theirs.close()
        self._thread = threading.Thread(target=self._run, name="receivers", daemon=True)
        self._thread.start()

    def send(self, *command) -> None:
        self._commands.append(command)

    def _run(self) -> None:
        try:
            while True:
                report = self._pipe.recv()
                self._heard_at = self._clock()
                for name, level, text in report.logs:
                    logging.getLogger(name).log(level, "%s", text)
                self.used = report.used or self.used
                for number, status in report.statuses.items():
                    if worker := self.workers.get(number):
                        worker.take(status, report.displays.get(number))
                self._pipe.send([self._commands.popleft() for _ in range(len(self._commands))])
        except (EOFError, OSError):
            pass
        except Exception:
            log.exception("Lost the connection to a receiver process")
        finally:
            self.process.kill()
            self.process.join(5)
            self._pipe.close()
            if not self.ending:
                log.error("A receiver process with %d stream(s) has ended (code %s)",
                          len(self.workers), self.process.exitcode)

    @property
    def failed(self) -> bool:
        if not self._thread.is_alive():
            return True
        now = self._clock()
        late = (now - self._began > _START_SEC if self._heard_at is None
                else now - self._heard_at > _SILENT_SEC)
        if not late:
            self._late_since = None
            return False
        # After the PC was asleep every child looks late until it has had its turn
        if self._late_since is None:
            self._late_since = now
        if now - self._late_since < _SILENT_SEC:
            return False
        self.process.kill()         # ends the thread as well
        return True


class ReceiverPool:
    """``pool.worker`` is the ``worker_factory`` of the monitor."""

    def __init__(self, per_process: int = STREAMS_PER_PROCESS):
        self._per_process = per_process
        self._hosts: list[_Host] = []
        self._numbers = 0
        self._lock = threading.Lock()

    def worker(self, url: str, settings: Settings) -> "RemoteWorker":
        return RemoteWorker(self, url, settings)

    def _limit(self, crashes: int) -> int:
        """If one stream makes the process crash, find it by separating the others: 32, 8, 2, 1."""
        return max(1, self._per_process >> 2 * crashes)

    def _enter(self, worker: "RemoteWorker") -> tuple[_Host, int]:
        limit = self._limit(worker.crashes)
        with self._lock:
            self._hosts = [h for h in self._hosts if not h.ending and not h.failed]
            host = next((h for h in self._hosts if h.limit == limit and len(h.workers) < limit), None)
            if not host:
                used = {h.number for h in self._hosts}
                host = _Host(limit, next(n for n in itertools.count() if n not in used))
                self._hosts.append(host)
            self._numbers += 1
            host.workers[self._numbers] = worker
            return host, self._numbers

    def _leave(self, host: _Host, number: int) -> None:
        with self._lock:
            host.workers.pop(number, None)
            host.send("remove", number)
            if not host.workers:
                host.ending = True
                host.send("end")

    @property
    def processes(self) -> list[int]:
        with self._lock:
            return [h.process.pid for h in self._hosts if not h.ending]

    def used(self) -> tuple[Usage, float]:
        """Memory, threads, handles and processor seconds of all children together."""
        with self._lock:
            known = [h.used for h in self._hosts if h.used and not h.ending]
        return Usage(*(sum(getattr(u, f.name) for u, _ in known) for f in dataclasses.fields(Usage))), \
            sum(cpu for _, cpu in known)


class RemoteWorker:
    """Has the methods of ``StreamWorker`` that the monitor uses."""

    def __init__(self, pool: ReceiverPool, url: str, settings: Settings,
                 seed: Status = Status(), crashes: int = 0):
        self.url, self.crashes = url, crashes
        self._pool = pool
        self._settings = self._without_password(settings)
        self._status = seed
        self._shown = False
        self._host: _Host | None = None
        self._number = 0
        self._stopped = self._not_started = False
        self._display: tuple | None = None
        self._version = 0

    @staticmethod
    def _without_password(settings: Settings) -> Settings:
        return dataclasses.replace(settings, smtp_pass="")

    # ── control ──────────────────────────────────────────────────────────────
    def start(self, delay: float = 0.0) -> None:
        try:
            self._host, self._number = self._pool._enter(self)
        except (OSError, RuntimeError) as exc:      # e.g. no memory: the monitor tries again later
            log.error("A receiver process could not be started: %s", exc)
            self._not_started = True
            self._status = dataclasses.replace(self._status, error=f"LoudStream could not receive it: {exc}")
            return
        self._host.send("add", self._number, self.url, self._settings, delay, self._status, self._shown)

    def stop(self) -> None:
        if self._host and not self._stopped:
            self._pool._leave(self._host, self._number)
        self._stopped = True

    @property
    def settings(self) -> Settings:
        return self._settings

    @settings.setter
    def settings(self, settings: Settings) -> None:
        settings = self._without_password(settings)
        if settings != self._settings:
            self._settings = settings
            if self._host:
                self._host.send("configure", self._number, settings)

    @property
    def shown(self) -> bool:
        return self._shown

    @shown.setter
    def shown(self, shown: bool) -> None:
        if shown != self._shown:
            self._shown = shown
            if self._host:
                self._host.send("show", self._number, shown)

    def replacement(self) -> "RemoteWorker":
        crashed = self._host is not None and self._host.failed
        old = self._status
        reading = dataclasses.replace(old.reading, connected=False, silent_sec=0.0)
        seed = Status(reading, error="The receiver failed inside LoudStream and was started again",
                      answered_at=old.answered_at)
        new = RemoteWorker(self._pool, self.url, self._settings, seed, self.crashes + crashed)
        new._shown, new._version = self._shown, self._version
        return new

    # ── results ──────────────────────────────────────────────────────────────
    def take(self, status: Status, display: tuple | None) -> None:
        self._status = status
        if display:
            self._display = display
            self._version += 1

    @property
    def failure(self) -> str:
        if self._not_started and not self._stopped:
            return "stopped"
        if self._host is None or self._stopped:
            return ""
        return "stopped" if self._host.failed else self._status.failure

    def reading(self) -> Reading:
        return self._status.reading

    @property
    def levels(self) -> Levels:
        return self._status.levels

    @property
    def error(self) -> str:
        return self._status.error

    @property
    def title(self) -> str | None:
        return self._status.title

    @property
    def answered_at(self) -> float | None:
        return self._status.answered_at

    def copy_display(self, into: DisplayData) -> bool:
        display, version = self._display, self._version
        if into.version == version:
            return False
        if display is None:
            into.waveform[:], into.spectrum[:] = 0.0, SPECTRUM_FLOOR_DB
        else:
            into.waveform[:], into.spectrum[:] = display[0], display[1]
            into.spectrum_x = fft_tables(display[2])[2]
        into.version = version
        return True
