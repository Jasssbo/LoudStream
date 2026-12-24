"""The real window with a real stream and a real mail server."""

import os
import subprocess
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from fakes import wait_for  # noqa: E402
from PyQt6.QtWidgets import QApplication, QMessageBox  # noqa: E402

import LoudStream  # noqa: E402
from loudstream_core.alerts import State  # noqa: E402
from loudstream_core.monitor import Monitor, smtp_config  # noqa: E402
from loudstream_core.notifier import Notifier  # noqa: E402
from loudstream_core.settings import Settings, SettingsStore  # noqa: E402
from loudstream_core.store import AlertStore  # noqa: E402
from loudstream_core.usage import read_rows  # noqa: E402
from loudstream_gui.theme import RED  # noqa: E402


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def make_window(app, tmp_path, monkeypatch):
    shown, windows = [], []
    for kind in ("warning", "information", "critical"):
        monkeypatch.setattr(QMessageBox, kind, lambda parent, title, text, *a: shown.append(text))

    def make(settings=None, preset=None):
        settings = settings or Settings()
        store = AlertStore(tmp_path / "alerts.db")
        monitor = Monitor(settings, store, Notifier(store, smtp_config(settings)))
        monitor.start()
        w = LoudStream.MainWindow(monitor, settings, SettingsStore(tmp_path / "settings.json"),
                                  tmp_path, preset)
        w.messages = shown
        w.show()
        windows.append(w)
        return w
    yield make
    for w in windows:
        w.close()


def until(app, condition, timeout=30):
    def step():
        app.processEvents()
        return condition()
    return wait_for(step, timeout)


def test_outage_reaches_the_inbox_and_the_screen(app, make_window, station, server, tmp_path):
    box, cfg = server
    (tmp_path / "presets").mkdir()
    (tmp_path / "presets" / "Default.csv").write_text(f"name;url;email\nRadio;{station.url};tech@radio.it\n")
    w = make_window(Settings(smtp_enabled=True, smtp_host=cfg.host, smtp_port=cfg.port, smtp_security="none",
                             smtp_from="m@radio.it", alert_confirm_seconds=10))
    [card] = w._cards
    assert until(app, lambda: card._state is State.UP and card._lufs_label.text().startswith("LUFS"))
    assert "ON" in w._mail_status.text()

    w._record_usage()
    assert until(app, lambda: [(x.streams, x.streams_ok, x.email_ok)
                               for x in read_rows(tmp_path / "logs" / "usage.csv")[0]][1:] == [(1, 1, 1)])

    station.mode = "silence"
    assert until(app, lambda: "SILENCE" in card._lufs_label.text())
    assert box.messages == []
    assert until(app, lambda: len(box.messages) == 1)
    assert card._state is State.DOWN and RED in card.styleSheet()

    station.mode = "tone"
    assert until(app, lambda: len(box.messages) == 2)
    assert card._state is State.UP
    (to, down), (_, up) = box.messages
    assert to == ["tech@radio.it"]
    assert "DOWN" in down["Subject"] and "Audio silence" in down.get_content()
    assert "RECOVERED" in up["Subject"]


def test_failing_mail_server_is_shown(app, make_window):
    w = make_window(Settings(smtp_enabled=True, smtp_host="127.0.0.1", smtp_port=1, smtp_security="none",
                             smtp_from="m@radio.it", global_alert_email="a@x.it", alert_confirm_seconds=10))
    w._url_input.setPlainText("http://127.0.0.1:1/offline")
    w._add_streams()
    assert until(app, lambda: "FAILING" in w._mail_status.text())
    # Windows may take longer to refuse a connection than LoudStream to suspect this PC
    assert until(app, lambda: w._cards[0]._in_error)


def test_preset_problems_are_shown_at_startup(app, make_window, tmp_path):
    (tmp_path / "presets").mkdir()
    (tmp_path / "presets" / "default.csv").write_text("name,url,email\nBad,htp://x,\n")
    w = make_window(preset="missing")
    assert until(app, lambda: w.messages, 3)
    assert "missing" in w.messages[0] and "Bad" in w.messages[0]


def test_unreadable_preset_does_not_prevent_the_start(app, make_window, tmp_path):
    (tmp_path / "presets").mkdir()
    (tmp_path / "presets" / "default.csv").write_text('name,url\n"' + "x" * 200_000)
    w = make_window(Settings())
    assert until(app, lambda: any("could not be read" in m for m in w.messages))


def test_options_round_trip(app, make_window, tmp_path):
    w = make_window()
    dialog = LoudStream.OptionsDialog(w._settings, w._settings_store, w._standards, w)
    dialog.config_changed.connect(w._on_config_changed)
    dialog.email._smtp_enabled_chk.setChecked(True)
    dialog.email._smtp_host_edit.setText("mail.radio.it")
    dialog.email._smtp_user_edit.setText("apikey")
    dialog._apply()
    assert "From" in w.messages[-1] and not (tmp_path / "settings.json").exists()
    dialog.email._smtp_from_edit.setText("m@radio.it")
    dialog.email._smtp_pass_edit.setText("secret")
    dialog.email._smtp_security_combo.setCurrentIndex(1)
    dialog.alerts._confirm_spin.setValue(45)
    dialog._apply()
    saved = SettingsStore(tmp_path / "settings.json").load()
    assert (saved.smtp_port, saved.smtp_security, saved.smtp_pass) == (587, "starttls", "secret")
    assert w._monitor._settings is w._settings and w._settings.alert_confirm_seconds == 45


def test_applied_options_reach_open_cards(app, make_window):
    """Without a global, a part that is not told would silently keep the old settings."""
    w = make_window()
    w._url_input.setPlainText("http://127.0.0.1:1/a http://127.0.0.1:1/b")
    w._add_streams()
    dialog = LoudStream.OptionsDialog(w._settings, w._settings_store, w._standards, w)
    dialog.config_changed.connect(w._on_config_changed)
    dialog.display._refresh_slider.setValue(150)
    dialog.display._probe_slider.setValue(90)
    dialog.display._metering_combo.setCurrentText("EBU R128 s2 (Streaming)")
    dialog._apply()
    assert w._settings.probesize == 90_000 and w._timer.interval() == 150
    assert "s2" in w._metering_std_label.text()
    for card in w._cards:
        assert card._settings is w._settings and card._standard.lufs_target == -18
    # A second dialog starts from the new values
    again = LoudStream.OptionsDialog(w._settings, w._settings_store, w._standards, w)
    assert again._edited_settings() == w._settings


def test_test_email_button(app, make_window, server):
    box, cfg = server
    w = make_window(Settings(smtp_host=cfg.host, smtp_port=cfg.port, smtp_security="none",
                             smtp_from="m@radio.it", global_alert_email="a@x.it, b@x.it"))
    dialog = LoudStream.OptionsDialog(w._settings, w._settings_store, w._standards, w)
    dialog.email._test_smtp_connection()
    assert until(app, lambda: w.messages, 10)
    assert "successfully" in w.messages[0] and box.messages[0][0] == ["a@x.it", "b@x.it"]


def test_cards_can_be_added_listened_removed(app, make_window, station):
    w = make_window()
    w._url_input.setPlainText(f"{station.url} {station.url} {station.url}?2 ftp://no")
    w._add_streams()
    assert len(w._cards) == 2 and "already present" in w.messages[0]
    w._cards[0].set_listening(True)
    w._cards[0]._name_edit.setText("New name")
    w._cards[0]._on_name_changed()
    w._save_preset_to(w._preset_dir / "mine.csv")
    w._remove_card(w._cards[0])
    w._load_preset_file(w._preset_dir / "mine.csv", replace=True)
    assert [c._custom_name for c in w._cards] == ["New name", ""]


def test_error_in_a_slot_does_not_end_the_program(tmp_path):
    """PyQt6 aborts the process unless an excepthook is installed."""
    code = ("import LoudStream, pathlib, sys\n"
            "from PyQt6.QtCore import QCoreApplication, QTimer\n"
            f"LoudStream._setup_logging(pathlib.Path({str(tmp_path)!r}))\n"
            "app = QCoreApplication([])\n"
            "QTimer.singleShot(0, lambda: 1 / 0)\n"
            "QTimer.singleShot(200, lambda: app.exit(7))\n"
            "sys.exit(app.exec())")
    done = subprocess.run([sys.executable, "-c", code], cwd=os.path.dirname(LoudStream.__file__),
                          capture_output=True, timeout=60)
    assert done.returncode == 7
    assert "ZeroDivisionError" in (tmp_path / "logs" / "loudstream.log").read_text()


def test_open_streams_are_remembered_for_the_watchdog(app, make_window, tmp_path):
    w = make_window()
    w._url_input.setPlainText("http://127.0.0.1:1/a http://127.0.0.1:1/b")
    w._add_streams()
    file = tmp_path / "last_session.csv"
    assert until(app, lambda: file.exists() and "/b" in file.read_text())
    w._close_all_streams()
    w._remember_session()       # an empty window is not worth restoring
    again = make_window(preset=str(file))
    assert [c.url for c in again._cards] == ["http://127.0.0.1:1/a", "http://127.0.0.1:1/b"]
    assert again._selected_preset_path() is None        # "Save" asks for a name


@pytest.mark.parametrize("answer, shutdown, closes, recorded", [
    (QMessageBox.StandardButton.No, False, False, []),
    (QMessageBox.StandardButton.Yes, False, True, [True]),
    (None, True, True, [False]),        # Windows is shutting down: nobody is asked
])
def test_closing_a_watched_program(app, make_window, monkeypatch, answer, shutdown, closes, recorded):
    calls = []

    class Heart:
        def stop(self, closed_by_user): calls.append(closed_by_user)
    monkeypatch.setattr(QMessageBox, "question", lambda *a: answer)
    w = make_window(Settings(keep_running=True))
    w._heartbeat = Heart()
    if shutdown:
        w._on_session_ending()
    assert w.close() == closes and calls == recorded
    w._settings = Settings()
