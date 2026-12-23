import json
import stat
import sys

import pytest

from loudstream_core import secrets
from loudstream_core.settings import Settings, SettingsStore, migrate_v11


@pytest.fixture
def path(tmp_path):
    return tmp_path / "settings.json"


def test_round_trip(path):
    s = Settings(smtp_enabled=True, smtp_host="h", smtp_pass="p€ss", metering_standard="YouTube")
    SettingsStore(path).save(s)
    assert "p€ss" not in path.read_text(encoding="utf-8")
    store = SettingsStore(path)
    assert store.load() == s and store.warnings == []


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_file_is_private_even_if_it_was_not_before(path):
    path.write_text("{}")
    path.chmod(0o664)
    SettingsStore(path).save(Settings())
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_damaged_file_is_kept_and_reported(path):
    path.write_text('{"smtp_enabled": true, "smtp_ho')
    store = SettingsStore(path)
    assert store.load() == Settings()
    assert "OFF" in store.warnings[0]
    [backup] = path.parent.glob("*.bak")
    assert "smtp_enabled" in backup.read_text()


@pytest.mark.parametrize("name,value", [
    ("silence_threshold_lufs", float("nan")), ("smtp_port", "465"), ("smtp_enabled", "yes"),
    ("alert_confirm_seconds", 1), ("smtp_security", "tls"), ("global_alert_email", None)])
def test_one_bad_value_does_not_lose_the_others(path, name, value):
    path.write_text(json.dumps({name: value, "smtp_host": "mail.radio.it"}))
    store = SettingsStore(path)
    s = store.load()
    assert s.smtp_host == "mail.radio.it"
    assert getattr(s, name) == getattr(Settings(), name)
    assert name in store.warnings[0]


@pytest.mark.parametrize("port,tls,mode", [(465, True, "ssl"), (587, True, "starttls"), (25, False, "none")])
def test_v11_file(path, port, tls, mode):
    path.write_text(json.dumps({"subject": "Mine", "smtp_port": port, "smtp_tls": tls,
                                "silence_alert_mins": 5.0, "alert_cooldown_mins": 45.0, "smtp_pass": "old"}))
    s = SettingsStore(path).load()
    assert (s.email_subject, s.smtp_security, s.smtp_pass) == ("Mine", mode, "old")
    assert (s.alert_confirm_seconds, s.alert_cooldown_mins) == (30, 45)


def test_unreadable_password_is_never_used_or_destroyed(path, monkeypatch):
    """The encrypted text itself used to be sent as the password."""
    path.write_text(json.dumps({"smtp_pass": "dpapi:AAAA"}))
    monkeypatch.setattr(secrets, "_dpapi", lambda *a: (_ for _ in ()).throw(OSError("other user")))
    store = SettingsStore(path)
    s = store.load()
    assert s.smtp_pass == "" and "password" in store.warnings[0]
    store.save(s)
    assert json.loads(path.read_text())["smtp_pass"] == "dpapi:AAAA"


def test_plaintext_is_flagged_when_no_secure_storage_exists(path, monkeypatch):
    monkeypatch.setattr(secrets, "protect", lambda s: None if s else "")
    store = SettingsStore(path)
    assert store.needs_plaintext(Settings(smtp_pass="x"))
    assert not store.needs_plaintext(Settings())


def test_environment_password_wins_and_is_not_saved(path, monkeypatch):
    monkeypatch.setenv("LOUDSTREAM_SMTP_PASS", "from-env")
    s = SettingsStore(path).load()
    assert s.password == "from-env"
    SettingsStore(path).save(s)
    assert "from-env" not in path.read_text()


def test_password_does_not_leak_into_logs():
    assert "hunter2" not in repr(Settings(smtp_pass="hunter2"))


def test_migration_copies_once_and_leaves_the_old_files(tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    (old / "presets").mkdir(parents=True)
    (old / "presets" / "mine.csv").write_text("name,url,email\n")
    (old / "email_template.json").write_text('{"smtp_host": "h"}')
    migrate_v11(new, [tmp_path / "missing", old])
    assert (new / "presets" / "mine.csv").exists() and (old / "presets" / "mine.csv").exists()
    assert SettingsStore(new / "settings.json").load().smtp_host == "h"
    (new / "presets" / "mine.csv").unlink()
    migrate_v11(new, [old])
    assert not (new / "presets" / "mine.csv").exists()
