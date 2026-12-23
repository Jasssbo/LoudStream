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
