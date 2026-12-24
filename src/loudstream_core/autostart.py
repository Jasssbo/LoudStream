"""A task of the Windows Task Scheduler that keeps the watchdog running while the user is logged in."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape

WATCHDOG_EXE = "LoudStreamWatchdog.exe"
TASK_PREFIX = "LoudStream watchdog"     # also used by installer.iss

# Every minute, unless it already runs: this starts it after a login and after it has failed.
# A trigger at login would need administrator rights. Priority 7, the default, is below normal.
_TASK = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Starts LoudStream again if it stops.</Description></RegistrationInfo>
  <Triggers><TimeTrigger>
    <Repetition><Interval>PT1M</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>
    <StartBoundary>2020-01-01T00:00:00</StartBoundary><Enabled>true</Enabled>
  </TimeTrigger></Triggers>
  <Principals><Principal id="Author">
    <UserId>{user}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel>
  </Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>5</Priority>
  </Settings>
  <Actions Context="Author"><Exec><Command>{command}</Command></Exec></Actions>
</Task>
"""


def is_supported() -> bool:
    return sys.platform == "win32" and getattr(sys, "frozen", False)


def _task_name() -> str:
    return f"{TASK_PREFIX} {os.environ.get('USERNAME', '')}".strip()


def _run(*command: str) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, timeout=30, text=True, errors="replace",
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def task_xml(watchdog: Path) -> str:
    user = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}".lstrip("\\")
    return _TASK.format(user=escape(user), command=escape(str(watchdog)))


def is_enabled(watchdog: Path) -> bool:
    """False also if the task starts another copy of the program."""
    found = _run("schtasks", "/Query", "/XML", "/TN", _task_name())
    return found.returncode == 0 and escape(str(watchdog)).lower() in found.stdout.lower()


def enable(watchdog: Path) -> None:
    """Raises OSError if Windows refuses."""
    if not watchdog.is_file():
        raise FileNotFoundError(f"{watchdog} is missing")
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / "task.xml"
        file.write_text(task_xml(watchdog), encoding="utf-16")
        done = _run("schtasks", "/Create", "/F", "/TN", _task_name(), "/XML", str(file))
    if done.returncode:
        raise OSError((done.stderr or done.stdout).strip() or "The task could not be created")
    _run("schtasks", "/Run", "/TN", _task_name())


def disable() -> None:
    if _run("schtasks", "/Query", "/TN", _task_name()).returncode == 0:
        done = _run("schtasks", "/Delete", "/F", "/TN", _task_name())
        if done.returncode:
            raise OSError((done.stderr or done.stdout).strip() or "The task could not be deleted")
    _run("taskkill", "/F", "/IM", WATCHDOG_EXE)
