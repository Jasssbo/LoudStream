"""Writes the monitor's decisions to the store, in its own thread.

The database can block for many seconds, e.g. while another process holds the file. Neither
monitoring nor the window may wait for it. Work is kept until it succeeds, in order per stream.
"""

import logging
import threading
import time
from collections.abc import Callable

log = logging.getLogger(__name__)

_HANGS_SEC = 600.0      # a locked database gives up after 10 s per operation


class StoreQueue:
    def __init__(self, retry_sec: float = 1.0, clock: Callable[[], float] = time.monotonic):
        self._retry_sec, self._clock = retry_sec, clock
        self._round_began = clock()
        self._waiting: list[tuple[str, Callable[[], None]]] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self.problem = ""       # shown to the user while work fails

    @property
    def started(self) -> bool:
        return self._thread is not None

    @property
    def hangs(self) -> bool:
        """The disk does not answer. Another thread would only wait for the same disk."""
        return self.started and self._clock() - self._round_began > _HANGS_SEC

    def keep_running(self) -> None:
        if self.started and not self._thread.is_alive() and not self._stop.is_set():
            log.error("The thread that stores alerts had stopped; starting it again")
            self.start()

    def start(self) -> None:
        self._round_began = self._clock()
        self._thread = threading.Thread(target=self._run, name="alert-store", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 3.0) -> None:
        """Try waiting work once more. What is lost is found again at the next start."""
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout)
        else:
            self.process()

    def put(self, key: str, work: Callable[[], None]) -> None:
        """``work`` may run several times until it succeeds. Never blocks."""
        with self._lock:
            self._waiting.append((key, work))
        self._wake.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            self._round_began = self._clock()
            self._wake.wait(self._retry_sec)
            self._wake.clear()
            self.process()
        self.process()      # work that arrived during the last round

    def process(self) -> None:
        """Try everything once. After a failure, later work of the same stream has to wait."""
        with self._lock:
            waiting = list(self._waiting)
        failed: set[str] = set()
        for item in waiting:
            key, work = item
            if key in failed:
                continue
            try:
                work()
            except Exception as exc:
                failed.add(key)
                if not self.problem:
                    log.exception("Could not store an alert; trying again")
                self.problem = f"Alert problem: {exc}"
            else:
                with self._lock:
                    self._waiting.remove(item)
        if not failed:
            self.problem = ""
