import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from loudstream_core import autostart

NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}


def test_task_runs_the_watchdog_of_this_user(monkeypatch):
    monkeypatch.setenv("USERDOMAIN", "PC")
    monkeypatch.setenv("USERNAME", "Bär & Söhne")
    path = Path("C:/Radio & TV/LoudStreamWatchdog.exe")
    text = autostart.task_xml(path)
    task = ET.fromstring(re.sub(r"<\?xml.*?\?>", "", text))
    assert task.findtext(".//t:Command", namespaces=NS) == str(path)
    assert task.findtext(".//t:UserId", namespaces=NS) == "PC\\Bär & Söhne"
    assert task.findtext(".//t:Interval", namespaces=NS) == "PT1M"
    assert task.findtext(".//t:ExecutionTimeLimit", namespaces=NS) == "PT0S"    # never ended by Windows


def test_missing_watchdog_is_an_error(tmp_path):
    with pytest.raises(OSError):
        autostart.enable(tmp_path / "x.exe")


def test_installer_removes_the_same_task():
    installer = (Path(__file__).parents[1] / "Windows" / "installer.iss").read_text(encoding="utf-8")
    assert autostart.TASK_PREFIX.replace(" ", "?") + "*" in installer
    assert installer.count(f"/IM {autostart.WATCHDOG_EXE}") == 2
