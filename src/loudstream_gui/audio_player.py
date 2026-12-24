"""Audio preview of one stream through ffplay."""

import atexit
import logging
import subprocess
import threading
import time

from PyQt6.QtCore import QObject, pyqtSignal

from loudstream_core.retry_policy import USER_AGENT
from loudstream_core.tls import ffmpeg_options

from .platform_windows import IS_WINDOWS, assign_to_job
from .runtime import BACKGROUND, find_binary

log = logging.getLogger(__name__)

_running: list[subprocess.Popen] = []
_running_lock = threading.Lock()


def _register(proc: subprocess.Popen) -> None:
    with _running_lock:
        _running.append(proc)


def _unregister(proc: subprocess.Popen) -> None:
    with _running_lock:
        if proc in _running:
            _running.remove(proc)


def kill_all_ffplay() -> None:
    with _running_lock:
        procs = list(_running)
        _running.clear()
    for proc in procs:
        try:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=2)
        except Exception:
            log.debug("ffplay did not end cleanly", exc_info=True)


atexit.register(kill_all_ffplay)


class AudioPlayer(QObject):
    stopped = pyqtSignal()

    def __init__(self, url: str, probesize: int, analyzeduration: int):
        super().__init__()
        self.url = url
        self._probesize, self._analyzeduration = probesize, analyzeduration
        self._stop_event = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._kill()  # at once, to release the waiting thread
        thread, self._thread = self._thread, None
        if thread and thread.is_alive():
            BACKGROUND.submit(self._join, thread)

    def _join(self, thread: threading.Thread) -> None:
        thread.join(timeout=2.0)
        if thread.is_alive():
            self._kill()

    def _kill(self) -> None:
        with self._lock:
            proc = self._proc
        if proc and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass  # ended in the meantime

    def _command(self) -> list[str]:
        # ffplay does not start if the address has no use for an option
        tls = ffmpeg_options() if self.url.lower().startswith("https:") else {}
        return [find_binary("ffplay") or "ffplay", "-nodisp", "-user_agent", USER_AGENT,
                "-protocol_whitelist", "http,https,tcp,tls,crypto,data",
                "-fflags", "+nobuffer+flush_packets", "-flags", "low_delay",
                "-probesize", str(self._probesize), "-analyzeduration", str(self._analyzeduration),
                "-timeout", "15000000", "-rw_timeout", "15000000",
                "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5",
                *(part for name, value in tls.items() for part in (f"-{name}", value)),
                "-vn", self.url]

    def _run(self) -> None:
        flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if IS_WINDOWS else {}
        proc = None
        try:
            proc = subprocess.Popen(self._command(), stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, **flags)
            assign_to_job(proc)
            _register(proc)
            with self._lock:
                self._proc = proc
            while not self._stop_event.is_set() and proc.poll() is None:
                time.sleep(0.1)
        except Exception as exc:
            log.error("Audio preview failed (is ffplay installed?): %s", exc)
        finally:
            if proc:
                self._finish(proc)
            with self._lock:
                self._proc = None
            try:
                self.stopped.emit()
            except RuntimeError:
                pass  # the window was closed meanwhile

    @staticmethod
    def _finish(proc: subprocess.Popen) -> None:
        try:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=3)
        except Exception:
            log.warning("ffplay did not end", exc_info=True)
        finally:
            _unregister(proc)
