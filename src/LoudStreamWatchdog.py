"""Starts LoudStream again if it stops or no longer responds. See loudstream_core/watchdog.py.

Installed as LoudStreamWatchdog.exe and started by the Windows Task Scheduler.
"""

import logging
import logging.handlers
import os
import subprocess
import sys
import time
from pathlib import Path

from loudstream_core.heartbeat import login_session, read_beat
from loudstream_core.presets import load_preset
from loudstream_core.settings import SESSION_FILE, user_data_dir
from loudstream_core.watchdog import CHECK_SEC, Reporter, Watchdog

log = logging.getLogger("watchdog")

IS_WINDOWS = sys.platform == "win32"
_HERE = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
_EXE_NAME = "LoudStream.exe" if IS_WINDOWS else "LoudStream"


class Program:
    def __init__(self, data_dir: Path):
        self._data_dir = data_dir
        self._process: subprocess.Popen | None = None

    def command(self) -> list[str]:
        command = ([str(_HERE / _EXE_NAME)] if getattr(sys, "frozen", False)
                   else [sys.executable, str(_HERE / "LoudStream.py")])
        session = self._data_dir / SESSION_FILE
        try:
            if load_preset(session).streams:    # otherwise LoudStream opens its default preset
                command += ["--preset", str(session)]
        except (OSError, ValueError):
            pass
        return command

    def start(self) -> None:
        # The new process must not take over the unpacking state of this one
        env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
        if not IS_WINDOWS:
            self._process = subprocess.Popen(self.command(), env=env, cwd=_HERE)
            return
        try:    # LoudStream must go on if Windows ends the task of the watchdog
            self._process = subprocess.Popen(self.command(), env=env, cwd=_HERE,
                                             creationflags=subprocess.CREATE_BREAKAWAY_FROM_JOB)
        except PermissionError:
            self._process = subprocess.Popen(self.command(), env=env, cwd=_HERE)

    def kill(self, pid: int) -> bool:
        process, self._process = self._process, None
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
        found = run("tasklist", "/FO", "CSV", "/NH", "/FI", f"PID eq {pid}",
                    "/FI", f"IMAGENAME eq {_EXE_NAME}")
        if f'"{pid}"' not in found:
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
