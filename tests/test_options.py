"""The options dialog: every control reaches its setting, and nothing is applied by accident."""

import dataclasses
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from fakes import wait_for  # noqa: E402
from PyQt6.QtWidgets import QApplication, QMessageBox, QWidget  # noqa: E402

from loudstream_core.settings import Settings, SettingsStore  # noqa: E402
from loudstream_core.standards import MeteringStandard  # noqa: E402
from loudstream_gui.options import OptionsDialog  # noqa: E402

STANDARDS = {"EBU R128": MeteringStandard("EBU R128", -23, description="Broadcast"),
             "Streaming": MeteringStandard("Streaming", -16, description="Online")}

# Nothing here equals its default
CHANGED = Settings(
    probesize=90_000, analyzeduration=700_000, refresh_ms=150, waveform_smooth=9,
    metering_standard="Streaming", email_subject="S {stream_name}", email_body="B {stream_url}",
    silence_alerts_enabled=False, silence_threshold_lufs=-55.0, alert_confirm_seconds=45,
    alert_cooldown_mins=20, global_alert_email="a@x.it, b@x.it", smtp_enabled=True,
    smtp_host="mail.x.it", smtp_port=2525, smtp_security="starttls", smtp_user="user@x.it",
    smtp_from="from@x.it", smtp_pass="secret", keep_running=True, without_window=True,
    channel_alerts_enabled=False)
NOT_IN_DIALOG = {f"{kind}_{part}"
                 for kind in ("alert", "unstable", "recovery") for part in ("subject", "body")}


@pytest.fixture
def shown(monkeypatch):
    messages = []
    for kind in ("warning", "information", "critical"):
        monkeypatch.setattr(QMessageBox, kind, lambda parent, title, text, *a: messages.append(text))
    return messages


@pytest.fixture
def make_dialog(tmp_path, shown):
    app = QApplication.instance() or QApplication([])
    dialogs = []

    def make(settings=None):
        dialog = OptionsDialog(settings or Settings(), SettingsStore(tmp_path / "settings.json"), STANDARDS)
        dialog.app, dialog.applied = app, []
        dialog.config_changed.connect(dialog.applied.append)
        dialogs.append(dialog)
        return dialog
    return make


def control(dialog, name):
    """A control by attribute name, whichever part of the dialog holds it."""
    [found] = [vars(w)[name] for w in (dialog, *dialog.findChildren(QWidget)) if name in vars(w)]
    return found


CONTROLS = {
    "probesize": ("_probe_slider", lambda c: c.setValue(90)),
    "analyzeduration": ("_analyze_spin", lambda c: c.setValue(700)),
    "refresh_ms": ("_refresh_spin", lambda c: c.setValue(150)),
    "waveform_smooth": ("_smooth_slider", lambda c: c.setValue(9)),
    "metering_standard": ("_metering_combo", lambda c: c.setCurrentText("Streaming")),
    "email_subject": ("_email_subject", lambda c: c.setText("S {stream_name}")),
    "email_body": ("_email_body", lambda c: c.setPlainText("B {stream_url}")),
    "silence_alerts_enabled": ("_alerts_enabled_chk", lambda c: c.setChecked(False)),
    "silence_threshold_lufs": ("_silence_thresh_spin", lambda c: c.setValue(-55)),
    "alert_confirm_seconds": ("_confirm_spin", lambda c: c.setValue(45)),
    "alert_cooldown_mins": ("_cooldown_mins_spin", lambda c: c.setValue(20)),
    "global_alert_email": ("_global_email_edit", lambda c: c.setText(" a@x.it, b@x.it ")),
    "smtp_enabled": ("_smtp_enabled_chk", lambda c: c.setChecked(True)),
    "smtp_host": ("_smtp_host_edit", lambda c: c.setText(" mail.x.it ")),
    "smtp_port": ("_smtp_port_spin", lambda c: c.setValue(2525)),
    "smtp_user": ("_smtp_user_edit", lambda c: c.setText("user@x.it")),
    "smtp_from": ("_smtp_from_edit", lambda c: c.setText("from@x.it")),
    "smtp_pass": ("_smtp_pass_edit", lambda c: c.setText("secret")),
    "channel_alerts_enabled": ("_channel_chk", lambda c: c.setChecked(False)),
    "keep_running": ("_keep_running_chk", lambda c: c.setChecked(True)),
    "without_window": ("_without_window_chk", lambda c: c.setChecked(True)),
}


def test_every_setting_is_covered():
    fields = {f.name for f in dataclasses.fields(Settings)}
    assert fields == set(CONTROLS) | {"smtp_security"} | NOT_IN_DIALOG


@pytest.mark.parametrize("settings", [Settings(), CHANGED])
def test_opening_the_dialog_changes_nothing(make_dialog, settings):
    assert make_dialog(settings)._edited_settings() == settings


@pytest.mark.parametrize("field", CONTROLS)
def test_each_control_changes_only_its_setting(make_dialog, field):
    dialog = make_dialog()
    name, change = CONTROLS[field]
    change(control(dialog, name))
    assert dialog._edited_settings() == dataclasses.replace(Settings(), **{field: getattr(CHANGED, field)})


def test_port_follows_security_unless_chosen_by_the_user(make_dialog):
    dialog = make_dialog()
    security, port = control(dialog, "_smtp_security_combo"), control(dialog, "_smtp_port_spin")
    seen = []
    for index in (1, 2, 0):
        security.setCurrentIndex(index)
        seen.append((dialog._edited_settings().smtp_security, port.value()))
    assert seen == [("starttls", 587), ("none", 25), ("ssl", 465)]
    port.setValue(2525)
    security.setCurrentIndex(1)
    assert port.value() == 2525


def test_standard_description_follows_the_selection(make_dialog):
    dialog = make_dialog()
    control(dialog, "_metering_combo").setCurrentText("Streaming")
    assert control(dialog, "_std_desc").text() == "Online"
    assert "-16 LUFS" in control(dialog, "_std_values").text()


@pytest.mark.parametrize("smooth, expected", [(1, "Max detail"), (4, "×"), (16, "Max smooth")])
def test_slider_unit_labels_are_initialized(make_dialog, smooth, expected):
    dialog = make_dialog(dataclasses.replace(Settings(), waveform_smooth=smooth))
    assert "FPS" in control(dialog, "_refresh_val").text()
    assert control(dialog, "_smooth_val").text() == expected


def test_reset_keeps_mail_server_and_recipients(make_dialog):
    dialog = make_dialog(CHANGED)
    dialog._reset_defaults()
    kept = {f: v for f, v in vars(CHANGED).items() if f.startswith("smtp_") or f == "global_alert_email"}
    assert dialog._edited_settings() == dataclasses.replace(Settings(), **kept)
    assert dialog.applied == []


def test_apply_saves_and_announces(make_dialog, tmp_path):
    dialog = make_dialog(CHANGED)
    control(dialog, "_confirm_spin").setValue(60)
    dialog._apply()
    expected = dataclasses.replace(CHANGED, alert_confirm_seconds=60)
    assert dialog.applied == [expected]
    assert SettingsStore(tmp_path / "settings.json").load() == expected


def test_cancel_changes_nothing(make_dialog, tmp_path):
    dialog = make_dialog()
    control(dialog, "_confirm_spin").setValue(60)
    dialog.reject()
    assert dialog.applied == [] and not (tmp_path / "settings.json").exists()


@pytest.mark.parametrize("change, message", [
    ({"global_alert_email": "a@x.it, nonsense"}, "nonsense"), ({"smtp_host": ""}, "host")])
def test_unusable_email_settings_are_refused(make_dialog, shown, tmp_path, change, message):
    dialog = make_dialog(dataclasses.replace(CHANGED, **change))
    dialog._apply()
    assert message in shown[0].lower()
    assert dialog.applied == [] and not (tmp_path / "settings.json").exists()


@pytest.mark.parametrize("answer, applied", [("No", 0), ("Yes", 1)])
def test_plaintext_password_needs_consent(make_dialog, monkeypatch, answer, applied):
    dialog = make_dialog(CHANGED)
    monkeypatch.setattr(SettingsStore, "needs_plaintext", lambda self, s: True)
    monkeypatch.setattr(QMessageBox, "question", lambda *a: getattr(QMessageBox.StandardButton, answer))
    dialog._apply()
    assert len(dialog.applied) == applied


def test_unwritable_disk_still_applies_for_this_session(make_dialog, shown, monkeypatch):
    def fail(self, settings):
        raise OSError("disk full")
    dialog = make_dialog(CHANGED)
    monkeypatch.setattr(SettingsStore, "save", fail)
    dialog._apply()
    assert "disk full" in shown[0] and dialog.applied == [CHANGED]


@pytest.mark.parametrize("recipients, message", [("", "enter a global recipient"), ("nonsense", "nonsense")])
def test_test_email_needs_recipients(make_dialog, shown, recipients, message):
    dialog = make_dialog(dataclasses.replace(CHANGED, global_alert_email=recipients))
    control(dialog, "_test_smtp_btn").click()
    assert message in shown[0]


def test_failed_test_email_is_reported(make_dialog, shown):
    dialog = make_dialog(dataclasses.replace(
        CHANGED, smtp_host="127.0.0.1", smtp_port=1, smtp_security="none"))
    button = control(dialog, "_test_smtp_btn")
    button.click()
    assert not button.isEnabled()

    def reported():
        dialog.app.processEvents()
        return shown
    assert wait_for(reported, 10)
    assert "Could not send" in shown[0] and button.isEnabled()
