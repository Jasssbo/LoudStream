import os
import sys
import types

import pytest
from fakes import serve, server, station  # noqa: F401 - shared fixtures


@pytest.fixture(autouse=True)
def isolated_user(tmp_path, monkeypatch):
    """No test may touch the developer's real settings, alerts or keyring."""
    monkeypatch.setenv("LOUDSTREAM_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("LOUDSTREAM_SMTP_PASS", raising=False)
    vault = {}
    fake = types.SimpleNamespace(
        vault=vault,
        set_password=lambda service, user, secret: vault.__setitem__((service, user), secret),
        get_password=lambda service, user: vault.get((service, user)))
    monkeypatch.setitem(sys.modules, "keyring", fake)
    return fake


class Clock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


def pytest_terminal_summary(terminalreporter):
    """On GitHub, show each failure on the page of the run: its log is visible to the owner only."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    for report in terminalreporter.stats.get("failed", []) + terminalreporter.stats.get("error", []):
        text = f"{report.nodeid}\n{report.longreprtext[-3000:]}"
        for char, code in (("%", "%25"), ("\r", "%0D"), ("\n", "%0A")):
            text = text.replace(char, code)
        terminalreporter.write_line(f"::error title=Test failed::{text}")
