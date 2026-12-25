"""Shows the watchdog, which is another process, that monitoring is running.

The sign of life is the modification time of a small file. Changing only the time also works
when the disk is full, so a full disk never looks like a stopped program.
"""

import json
import logging
import os
import sys
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

from .settings import write_atomic

log = logging.getLogger(__name__)

FILE_NAME = "heartbeat.json"
BEAT_SEC = 5.0


@dataclass(frozen=True)
class Beat:
    changed: float          # wall-clock time of the last sign of life
    pid: int = 0
    session: str = ""       # the login session it ran in
    closed: bool = False    # by the user, who does not want it back


def read_beat(folder: Path) -> Beat | None:
    path = folder / FILE_NAME
    try:
        changed = path.stat().st_mtime
    except OSError:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return Beat(changed, int(data["pid"]), str(data["session"]), data["closed"] is True)
    except (OSError, ValueError, KeyError, TypeError):
        return Beat(changed)


class Heartbeat:
    def __init__(self, folder: Path, alive: Callable[[], bool], session: str, every_sec: float = BEAT_SEC):
        self._path = folder / FILE_NAME
        self._alive, self._session, self._every = alive, session, every_sec
        self._written = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def written(self) -> bool:
        """The file has named this process. False while the disk is full."""
        return self._written

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="heartbeat", daemon=True)
        self._thread.start()

    def stop(self, closed_by_user: bool) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(2)
        if closed_by_user:
            self._write(closed=True)

    def _run(self) -> None:
        while True:
            if self._alive():
                self.beat()
            if self._stop.wait(self._every):
                return

    def beat(self) -> None:
        if not self._written:
            self._written = self._write(closed=False)
        try:
            os.utime(self._path)
        except OSError:
            self._written = False       # the file was deleted

    def _write(self, closed: bool) -> bool:
        beat = asdict(Beat(0.0, os.getpid(), self._session, closed))
        del beat["changed"]
        try:
            write_atomic(self._path, json.dumps(beat))
            return True
        except OSError as exc:
            log.warning("Could not write %s: %s", self._path.name, exc)
            return False


def login_session() -> str:
    """Different after every login, so that a file from before a restart is recognised. Empty if unknown."""
    try:
        if sys.platform == "win32":
            return _windows_logon_time()
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return ""


def _windows_logon_time() -> str:
    import ctypes
    import ctypes.wintypes as wt

    class Info(ctypes.Structure):       # WTSINFOW
        _fields_ = [("State", ctypes.c_int), ("SessionId", wt.DWORD), ("counters", wt.DWORD * 6),
                    ("names", wt.WCHAR * (32 + 17 + 21)), ("ConnectTime", ctypes.c_int64),
                    ("DisconnectTime", ctypes.c_int64), ("LastInputTime", ctypes.c_int64),
                    ("LogonTime", ctypes.c_int64), ("CurrentTime", ctypes.c_int64)]

    wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
    query, free = wts.WTSQuerySessionInformationW, wts.WTSFreeMemory
    query.argtypes = [wt.HANDLE, wt.DWORD, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p),
                      ctypes.POINTER(wt.DWORD)]
    query.restype, free.argtypes = wt.BOOL, [ctypes.c_void_p]
    result, size = ctypes.c_void_p(), wt.DWORD()
    current_session, session_info = 0xFFFFFFFF, 24
    if not query(None, current_session, session_info, ctypes.byref(result), ctypes.byref(size)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return str(ctypes.cast(result, ctypes.POINTER(Info)).contents.LogonTime)
    finally:
        free(result)
