import json
import stat
import sys
from dataclasses import fields

import pytest

from loudstream_core import secrets, settings
from loudstream_core.settings import _V11_RECOVERY_BODY, VERSION, Settings, SettingsStore, migrate_v11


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


def unreadable(monkeypatch, path, times=10 ** 6):
    """Like a file that a virus scanner holds, or that belongs to somebody else."""
    monkeypatch.setattr(settings, "_READ_AGAIN_SEC", 0)
    real, left = settings.Path.read_text, [times]

    def read_text(self, *args, **options):
        if self == path and left[0]:
            left[0] -= 1
            raise PermissionError("in use")
        return real(self, *args, **options)
    monkeypatch.setattr(settings.Path, "read_text", read_text)


@pytest.mark.parametrize("fault", ["damaged", "unreadable"])
def test_last_good_settings_are_used(path, monkeypatch, fault):
    """The emails used to be off after this, and without a window nobody noticed."""
    good = Settings(smtp_enabled=True, smtp_host="mail.radio.it", smtp_pass="secret")
    SettingsStore(path).save(good)
    if fault == "damaged":
        path.write_text('{"smtp_enabled": tru')
    else:
        unreadable(monkeypatch, path)
    for _ in range(2):
        store = SettingsStore(path)
        assert store.load(repair=False) == good and store.usable
        assert "last good" in store.warnings[0]     # each program finds out by itself
    monkeypatch.undo()
    assert not list(path.parent.glob("*.bak"))


def test_window_repairs_a_damaged_file(path):
    good = Settings(smtp_enabled=True, smtp_host="mail.radio.it")
    SettingsStore(path).save(good)
    path.write_text("{typing err")
    store = SettingsStore(path)
    assert store.load() == good
    [backup] = path.parent.glob("*.bak")
    assert backup.read_text() == "{typing err" and backup.name in store.warnings[0]
    after = SettingsStore(path)
    assert after.load() == good and after.warnings == []


@pytest.mark.parametrize("repair", [True, False])
def test_missing_file_does_not_turn_the_emails_off(path, repair):
    good = Settings(smtp_enabled=True, smtp_host="mail.radio.it", smtp_pass="secret")
    SettingsStore(path).save(good)
    path.unlink()
    store = SettingsStore(path)
    assert store.load(repair=repair) == good and store.usable
    assert "missing" in store.warnings[0] and path.exists() == repair


def test_repair_on_a_full_disk_loses_nothing(path, monkeypatch):
    """The damaged file was moved away and not replaced, and the next start knew nothing."""
    good = Settings(smtp_enabled=True, smtp_host="mail.radio.it")
    SettingsStore(path).save(good)
    path.write_text("{typing err")
    with monkeypatch.context() as full:
        full.setattr(settings, "write_atomic", lambda *a: (_ for _ in ()).throw(OSError(28, "disk full")))
        store = SettingsStore(path)
        assert store.load() == good
        [backup] = path.parent.glob("*.bak")
        assert backup.name in store.warnings[0]
        again = SettingsStore(path)
        assert again.load() == good and again.warnings
    assert SettingsStore(path).load() == good and SettingsStore(path).load() == good and path.exists()


def test_change_by_hand_is_the_last_good_one_too(path):
    SettingsStore(path).save(Settings(smtp_host="old"))
    path.write_text(path.read_text().replace('"old"', '"new"'))
    SettingsStore(path).load(repair=False)
    path.write_text("")
    assert SettingsStore(path).load(repair=False).smtp_host == "new"


def test_file_in_use_for_a_moment_is_no_problem(path, monkeypatch):
    path.write_text('{"smtp_host": "h"}')
    unreadable(monkeypatch, path, times=3)
    store = SettingsStore(path)
    assert store.load().smtp_host == "h" and store.warnings == []


def test_nothing_usable_is_told_and_left_for_the_user(path):
    path.write_text("{typing err")
    store = SettingsStore(path)
    assert store.load(repair=False) == Settings()
    assert not store.usable and path.read_text() == "{typing err"
    path.unlink()
    store = SettingsStore(path)
    assert store.load(repair=False) == Settings() and store.usable      # a new installation


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_copy_is_private(path):
    path.write_text('{"smtp_pass": "x"}')
    SettingsStore(path).load()
    assert {stat.S_IMODE(f.stat().st_mode) for f in path.parent.iterdir() if f != path} == {0o600}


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


@pytest.mark.parametrize("platform, variable, below", [
    ("win32", "LOCALAPPDATA", "AppData/Local"), ("linux", "XDG_CONFIG_HOME", ".config")])
def test_folder_of_the_user(monkeypatch, tmp_path, platform, variable, below):
    """Another folder after an update would look like lost streams and settings."""
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(settings.Path, "home", lambda: tmp_path)
    monkeypatch.delenv("LOUDSTREAM_HOME")
    monkeypatch.setenv(variable, str(tmp_path / "chosen"))
    assert settings.user_data_dir() == tmp_path / "chosen" / "LoudStream"
    monkeypatch.delenv(variable)
    assert settings.user_data_dir() == tmp_path / below / "LoudStream"
    monkeypatch.setenv("LOUDSTREAM_HOME", str(tmp_path / "mine"))
    assert settings.user_data_dir() == tmp_path / "mine"


# ── version of the file ──────────────────────────────────────────────────────
def test_changed_settings_need_a_new_version():
    """If this fails: raise VERSION, unless it was already raised since the last release."""
    assert (VERSION, len(fields(Settings))) == (2, 28)


@pytest.mark.parametrize("version", [None, 1, "2", True, 0])
def test_file_without_a_usable_version_is_read_as_an_old_one(path, version):
    path.write_text(json.dumps({"version": version, "subject": "Mine", "smtp_host": "h"}))
    store = SettingsStore(path)
    s = store.load()
    assert (s.email_subject, s.smtp_host, store.warnings) == ("Mine", "h", [])


def test_current_file_is_not_converted_again(path):
    """A text that equals the old default may be what the user wants now."""
    SettingsStore(path).save(Settings(recovery_body=_V11_RECOVERY_BODY))
    assert SettingsStore(path).load().recovery_body == _V11_RECOVERY_BODY


def test_file_of_a_newer_version_is_used_and_kept(path):
    newer = json.dumps({"version": VERSION + 1, "smtp_host": "h", "new_option": 5})
    path.write_text(newer)
    store = SettingsStore(path)
    s = store.load()
    assert s.smtp_host == "h" and "newer version" in store.warnings[0]
    assert path.read_text() == newer        # reading changes nothing, the watchdog reads it too
    store.save(s)
    store.save(s)
    [backup] = path.parent.glob("*.bak")
    assert backup.read_text() == newer and backup.name in store.warnings[0]
    assert SettingsStore(path).load() == s
    if sys.platform != "win32":
        assert stat.S_IMODE(backup.stat().st_mode) == 0o600


def test_newer_file_is_not_replaced_if_it_cannot_be_kept(path, monkeypatch):
    path.write_text(json.dumps({"version": VERSION + 1, "new_option": 5}))
    store = SettingsStore(path)
    s = store.load()
    monkeypatch.setattr(settings, "write_atomic", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        store.save(s)
    monkeypatch.undo()
    assert "new_option" in path.read_text()
    store.save(s)
    assert len(list(path.parent.glob("*.bak"))) == 1


def test_password_from_the_environment_needs_no_stored_one(path, monkeypatch):
    path.write_text('{"version": 2, "smtp_pass": "keyring:stored"}')
    store = SettingsStore(path)
    store.load()
    assert "password" in store.warnings[0]
    monkeypatch.setenv("LOUDSTREAM_SMTP_PASS", "from outside")
    store = SettingsStore(path)
    assert store.load().password == "from outside" and store.warnings == []
