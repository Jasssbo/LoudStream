"""Starts LoudStream again if it stops or no longer responds. See loudstream_core/watchdog.py.

Installed as LoudStreamWatchdog.exe and started by the Windows Task Scheduler.
"""

import logging
import logging.handlers
import subprocess
import sys
import time
from pathlib import Path

from loudstream_core import launch
from loudstream_core.heartbeat import login_session, read_beat
from loudstream_core.settings import SettingsStore, user_data_dir
from loudstream_core.watchdog import CHECK_SEC, Reporter, Watchdog

log = logging.getLogger("watchdog")

IS_WINDOWS = sys.platform == "win32"


class Program:
    def __init__(self, data_dir: Path):
        self._data_dir = data_dir
        self._process: subprocess.Popen | None = None
        self._before = 0        # who monitored when it was started

    def command(self) -> list[str]:
        """The window only if the user expects one after a login. Later, an open window is still there."""
        beat = read_beat(self._data_dir)
        crashed = beat is not None and not beat.closed and beat.session == login_session()
        settings = SettingsStore(self._data_dir / "settings.json").load(repair=False)
        return launch.command(self._data_dir, headless=crashed or settings.without_window)

    def start(self) -> None:
        command, beat = self.command(), read_beat(self._data_dir)
        self._before = beat.pid if beat and not beat.closed else 0
        self._process = launch.start(command)

    def kill(self, pid: int) -> bool:
        """End ``pid``, which monitored last. What was started here may only be the window of it."""
        process, self._process = self._process, None
        if process and process.pid != pid:
            if IS_WINDOWS and pid > 0 and self._kill_other(pid):
                return True
            if pid != self._before:
                return False        # it did begin to monitor: a window that is still open goes on
        if process and process.poll() is None:
            process.kill()
            process.wait(10)
            return True
        return IS_WINDOWS and pid > 0 and self._kill_other(pid)

    @staticmethod
    def _kill_other(pid: int) -> bool:
        """Only if it is LoudStream: Windows gives the number of an ended process to another one."""
        def run(*command):
            return subprocess.run(command, capture_output=True, timeout=30, text=True, errors="replace",
                                  creationflags=subprocess.CREATE_NO_WINDOW).stdout
        found = run("tasklist", "/FO", "CSV", "/NH", "/FI", f"PID eq {pid}")
        if not any(f'"{name}","{pid}"' in found for name in launch.EXE_NAMES):
            return False
        run("taskkill", "/F", "/PID", str(pid))
        time.sleep(2)
        return True


def lock(path: Path):
    """The open file if this is the only watchdog, otherwise None. Freed when the process ends."""
    file = open(path, "a+b")  # noqa: SIM115 - stays open
    try:
        if IS_WINDOWS:
            import msvcrt
            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        file.close()
        return None
    return file


def closed_by_user(data_dir: Path, session: str) -> bool:
    """Since the last login. Then there is nothing to watch until LoudStream is opened again."""
    beat = read_beat(data_dir)
    return beat is not None and beat.closed and beat.session == session


def main() -> None:
    """The task of Windows calls this every minute: end quickly if there is nothing to do."""
    data_dir, session = user_data_dir(), login_session()
    if closed_by_user(data_dir, session):
        return
    (data_dir / "logs").mkdir(parents=True, exist_ok=True)
    only_one = lock(data_dir / "watchdog.lock")
    if not only_one:
        return
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
                        handlers=[logging.handlers.RotatingFileHandler(
                            data_dir / "logs" / "watchdog.log", maxBytes=500_000, backupCount=2,
                            encoding="utf-8")])
    log.info("Watching LoudStream")
    reporter = Reporter(data_dir)
    watchdog = Watchdog(data_dir, Program(data_dir), reporter.report, session)
    while not closed_by_user(data_dir, session):
        for step in (watchdog.check, lambda: reporter.process(watchdog.is_down)):
            try:
                step()
            except Exception:
                log.exception("Check failed; trying again")
        time.sleep(CHECK_SEC)
    log.info("LoudStream was closed by the user")


if __name__ == "__main__":
    main()
