"""The real window, connected to a real service with a real stream and a real mail server."""

import gc
import os
import subprocess
import sys
import weakref

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from fakes import encode, send_with_titles, wait_for  # noqa: E402
from PyQt6.QtWidgets import QApplication, QMessageBox  # noqa: E402

import LoudStream  # noqa: E402
import LoudStreamHeadless  # noqa: E402
from loudstream_core.alerts import State  # noqa: E402
from loudstream_core.client import ServiceClient  # noqa: E402
from loudstream_core.heartbeat import read_beat  # noqa: E402
from loudstream_core.monitor import Monitor  # noqa: E402
from loudstream_core.notifier import Notifier, smtp_config  # noqa: E402
from loudstream_core.presets import MAX_STREAMS, PresetStream  # noqa: E402
from loudstream_core.service import Service  # noqa: E402
from loudstream_core.settings import Settings, SettingsStore  # noqa: E402
from loudstream_core.store import AlertStore  # noqa: E402
from loudstream_core.usage import read_rows  # noqa: E402
from loudstream_gui.runtime import bundled, collect_garbage_here  # noqa: E402
from loudstream_gui.theme import GREEN, RED  # noqa: E402


@pytest.fixture(scope="session")
def app():
    """One for all tests, as in the program: Qt may crash if a second one follows the first."""
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def make_window(app, tmp_path, monkeypatch):
    shown, windows = [], []
    for kind in ("warning", "information", "critical"):
        monkeypatch.setattr(QMessageBox, kind, lambda parent, title, text, *a: shown.append(text))

    services = []

    def service(settings, preset=None, streams=()):
        store = AlertStore(tmp_path / "alerts.db")
        monitor = Monitor(settings, store, Notifier(store, smtp_config(settings)))
        monitor.start()
        report, name = LoudStreamHeadless.read_streams(tmp_path, preset, or_default=True)
        service = Service(monitor, settings, report.problems)
        service.add(streams or report.streams, name)
        service.open(tmp_path)
        services.append((service, monitor))
        return service

    def make(settings=None, preset=None, streams=(), overview=False):
        """The first window gets a service, like the real one."""
        settings = settings or Settings()
        if not services:
            service(settings, preset, streams)
        client = ServiceClient(tmp_path, lambda again: pytest.fail("there is a service"))
        client.started_service = True
        client.open()
        w = LoudStream.MainWindow(client, settings, SettingsStore(tmp_path / "settings.json"), tmp_path,
                                  preset, overview)
        w.messages, w.service = shown, services[-1][0]
        w.show()
        windows.append(w)
        assert until(app, lambda: client.connected and len(w._streams) == len(w.service.streams))
        return w
    make.service = service
    yield make
    for w in windows:
        w._settings = Settings()        # closes without a question
        w.close()
    for service, monitor in services:
        service.close()
        monitor.stop()


def cards(w):
    return [w._cards[i] for i in w._streams if i in w._cards]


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
    [card] = w._cards.values()
    assert until(app, lambda: card._state is State.UP and card._lufs_label.text().startswith("LUFS"))
    assert "ON" in w._mail_status.text()

    w._record_usage()
    record = tmp_path / "logs" / "usage-window.csv"
    assert until(app, lambda: [(x.streams, x.streams_ok, x.email_ok) for x in read_rows(record)[0]][1:]
                 == [(1, 1, 1)])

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
    assert until(app, lambda: cards(w) and cards(w)[0]._in_error)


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
    assert w._settings.alert_confirm_seconds == 45
    assert until(app, lambda: w.service._monitor._settings == w._settings)


def test_applied_options_reach_open_cards(app, make_window):
    """Without a global, a part that is not told would silently keep the old settings."""
    w = make_window()
    other = make_window()
    w._url_input.setPlainText("http://127.0.0.1:1/a http://127.0.0.1:1/b")
    w._add_streams()
    assert until(app, lambda: len(w._cards) == len(other._cards) == 2)
    dialog = LoudStream.OptionsDialog(w._settings, w._settings_store, w._standards, w)
    dialog.config_changed.connect(w._on_config_changed)
    dialog.display._refresh_slider.setValue(150)
    dialog.display._probe_slider.setValue(90)
    dialog.display._metering_combo.setCurrentText("EBU R128 s2 (Streaming)")
    dialog._apply()
    assert w._settings.probesize == 90_000 and w._timer.interval() == 150
    assert "s2" in w._metering_std_label.text()
    assert until(app, lambda: other._settings == w._settings)      # the other window follows
    for window in (w, other):
        for card in cards(window):
            assert card._settings == w._settings and card._standard.lufs_target == -18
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
    assert until(app, lambda: len(cards(w)) == 2) and "already present" in w.messages[0]
    cards(w)[0].set_listening(True)
    cards(w)[0]._name_edit.setText("New name")
    cards(w)[0]._on_name_changed()
    assert until(app, lambda: [s.name for s in w._streams.values()] == ["New name", ""])
    w._save_preset_to(w._preset_dir / "mine.csv")
    cards(w)[0].remove_requested.emit(cards(w)[0])
    assert until(app, lambda: len(cards(w)) == 1 == len(w.service.streams))
    w._load_preset_file(w._preset_dir / "mine.csv", replace=True)
    assert until(app, lambda: [c._custom_name for c in cards(w)] == ["New name", ""])
    assert w._selected_preset_path().stem == "mine"


def test_error_in_a_slot_does_not_end_the_program(tmp_path):
    """PyQt6 aborts the process unless an excepthook is installed."""
    code = ("import LoudStream, pathlib, sys\n"
            "from PyQt6.QtCore import QCoreApplication, QTimer\n"
            f"LoudStream.setup_logging(pathlib.Path({str(tmp_path)!r}))\n"
            "app = QCoreApplication([])\n"
            "QTimer.singleShot(0, lambda: 1 / 0)\n"
            "QTimer.singleShot(200, lambda: app.exit(7))\n"
            "sys.exit(app.exec())")
    done = subprocess.run([sys.executable, "-c", code], cwd=os.path.dirname(LoudStream.__file__),
                          capture_output=True, timeout=60)
    assert done.returncode == 7
    assert "ZeroDivisionError" in (tmp_path / "logs" / "loudstream.log").read_text()


@pytest.mark.parametrize("settings, answer, shutdown, closes, stops", [
    ({}, None, False, True, True),
    ({"keep_running": True}, "No", False, False, False),
    ({"keep_running": True}, "Yes", False, True, True),
    ({"keep_running": True}, None, True, True, False),      # Windows is shutting down: nobody is asked
    ({"without_window": True}, "Yes", False, True, False),
    ({"without_window": True}, "No", False, True, True),
    ({"without_window": True}, "Cancel", False, False, False),
])
def test_closing_the_last_window(app, make_window, monkeypatch, settings, answer, shutdown, closes, stops):
    asked = []

    def question(*_):
        asked.append(True)
        return QMessageBox.StandardButton[answer]
    monkeypatch.setattr(QMessageBox, "question", question)
    w = make_window(Settings(**settings), streams=[PresetStream("A", "http://127.0.0.1:1/a")])
    if shutdown:
        w._on_session_ending()
    assert w.close() == closes and w.service.stopped_by_user.is_set() == stops
    assert bool(asked) == bool(answer)


def test_closing_one_of_two_windows_stops_nothing(app, make_window, monkeypatch):
    monkeypatch.setattr(QMessageBox, "question", lambda *a: pytest.fail("no reason to ask"))
    w, other = make_window(Settings(keep_running=True)), make_window(Settings(keep_running=True))
    assert until(app, lambda: w._client.windows == 2)
    assert w.close() and not w.service.stopped_by_user.is_set()
    assert until(app, lambda: other._client.windows == 1 and other._client.connected)


@pytest.fixture
def unconnected(app, tmp_path, monkeypatch):
    """A window that has not reached the service yet, or not any more."""
    windows = []

    def make(settings, answer=None, **state):
        client = ServiceClient(tmp_path, lambda again: None)
        for name, value in state.items():
            setattr(client, name, value)
        w = LoudStream.MainWindow(client, settings, SettingsStore(tmp_path / "settings.json"), tmp_path)
        w.asked, w.stops = [], []
        monkeypatch.setattr(QMessageBox, "question", lambda *a: w.asked.append(a[1])
                            or QMessageBox.StandardButton[answer or pytest.fail("no reason to ask")])
        monkeypatch.setattr(client, "close", lambda stop_service: w.stops.append(stop_service))
        windows.append(w)
        return w
    yield make
    for w in windows:
        w.deleteLater()


@pytest.mark.parametrize("settings", [{}, {"keep_running": True}, {"without_window": True}])
def test_closing_before_the_service_was_reached_leaves_it_alone(unconnected, settings):
    """It may be starting, busy or of a newer version. It used to be ended without a question."""
    w = unconnected(Settings(**settings))
    assert w.close() and w.stops == [False]


@pytest.mark.parametrize("settings, answer, stops", [
    ({}, None, True),
    ({"keep_running": True}, "Yes", True),
    ({"without_window": True}, "Yes", False),
    ({"without_window": True}, "No", True)])
def test_closing_while_the_own_service_starts(unconnected, settings, answer, stops):
    w = unconnected(Settings(**settings), answer, began_monitoring=True)
    assert w.close() and w.stops == [stops] and bool(w.asked) == bool(answer)


def test_closing_during_an_interruption_remembers_the_others(app, make_window, monkeypatch):
    w, _other = make_window(), make_window()
    assert until(app, lambda: w._client.windows == 2)
    monkeypatch.setattr(w._client, "_connect", lambda: (_ for _ in ()).throw(OSError("busy")))
    monkeypatch.setattr(w._client, "_receive", lambda _: (_ for _ in ()).throw(OSError("busy")))
    assert until(app, lambda: not w._client.connected)
    assert w.close() and not w.service.stopped_by_user.is_set() and read_beat(w._preset_dir.parent) is None


def test_pages_show_sixteen_streams_and_warn_about_the_others(app, make_window, station):
    streams = [PresetStream(str(i), f"{station.url}?{i}") for i in range(17)]
    w = make_window(Settings(alert_confirm_seconds=10),
                    streams=[*streams, PresetStream("gone", "http://127.0.0.1:1/x")])
    bar, ids = w._pages, list(w._streams)
    assert [c.isVisible() for c in cards(w)] == [True] * 16      # the others are not even made
    assert w._drawn == set(ids[:16])
    assert until(app, lambda: "⚠ 1" in bar._buttons[1].text() and RED in bar._buttons[1].styleSheet())
    assert "⚠" not in bar._buttons[0].text()

    bar.choose(1)
    assert [c.isVisible() for c in cards(w)] == [False] * 16 + [True] * 2
    assert w._drawn == set(ids[16:])
    assert until(app, lambda: w._cards[ids[16]]._lufs_label.text().startswith("LUFS"))
    w.showMinimized()
    assert until(app, lambda: w._drawn == set())
    w.showNormal()
    w._client.remove(*ids[16:])
    assert until(app, lambda: len(w._streams) == 16)
    assert bar.page == 0 and bar.isHidden() and all(c.isVisible() for c in cards(w))


def test_overview_shows_every_stream_and_the_details_of_one(app, make_window, station):
    w = make_window(Settings(alert_confirm_seconds=10), overview=True, streams=[
        *(PresetStream(f"Radio {i}", f"{station.url}?{i}") for i in range(20)),
        PresetStream("Rock & Roll", "http://127.0.0.1:1/x")])
    tiles, ids = w._overview.tiles, list(w._streams)
    assert w._cards == {} and until(app, lambda: all(tiles[i].isVisible() for i in ids))
    assert until(app, lambda: tiles[ids[0]].color == GREEN and tiles[ids[20]].color == RED)
    assert until(app, lambda: tiles[ids[0]].value.startswith("-") and tiles[ids[0]].level > 0)
    assert tiles[ids[20]].value == "DOWN" and tiles[ids[20]].level == 0
    assert tiles[ids[0]].text() == "Radio 0" and tiles[ids[20]].text() == "⚠ Rock && Roll"
    assert w._drawn == set()        # no curves, no computing time

    tiles[ids[3]].click()
    card = w._overview.card
    assert until(app, lambda: card._lufs_label.text().startswith("LUFS") and card._curves_shown)
    assert w._drawn == {ids[3]}
    card.remove_btn.click()         # closes the details, and never ends the monitoring
    assert w._overview.card is None
    tiles[ids[4]].click()
    w._client.remove(ids[4])        # e.g. by another window
    removed = tiles[ids[4]]
    assert until(app, lambda: ids[4] not in w._overview.tiles)
    assert removed.isHidden()
    assert w._overview.card is None and ids[3] in w.service.streams and len(w._overview.tiles) == 20

    w._switch_view(False)
    assert len(w._cards) == 16 and not w._overview.isVisible()


def test_details_show_the_current_song(app, make_window, serve):
    audio, song = encode("libmp3lame", "mp3", 3), [b"FIRST"]
    url = serve(lambda request: send_with_titles(request, audio, lambda: song[0]))
    w = make_window(overview=True, streams=[PresetStream("Radio", url)])
    [stream_id] = w._streams
    assert until(app, lambda: w._overview.tiles[stream_id].color == GREEN)
    w._overview.tiles[stream_id].click()
    line = w._overview.card.song_line
    assert line.isVisible() and until(app, lambda: line.text() == "Song: FIRST")
    song[0] = b"SECOND"
    assert until(app, lambda: line.text() == "Song: SECOND")


def test_details_show_waveform_and_spectrum_side_by_side(app, make_window, station):
    w = make_window(overview=True, streams=[PresetStream("Radio", station.url)])
    [stream_id] = w._streams
    w._overview.tiles[stream_id].click()
    wave, spectrum = w._overview.card._plot, w._overview.card._spectrum_plot
    for size in (w.minimumSize(), w.minimumSize() * 1.5):
        w.resize(size)
        assert until(app, lambda: abs(wave.width() - spectrum.width()) <= 1 < wave.width() - 400)
        assert wave.geometry().right() < spectrum.x()
        assert wave.y() == spectrum.y() and wave.height() == spectrum.height() > 100


def test_overview_of_all_streams_fits_the_smallest_window(app, make_window):
    w = make_window(overview=True, streams=[
        PresetStream(f"Radio {i}", f"http://127.0.0.1:1/{i}") for i in range(MAX_STREAMS)])
    w.resize(w.minimumSize())
    bar = w._overview._scroll.verticalScrollBar()
    assert until(app, lambda: w._overview.tiles[1].isVisible() and w._overview.tiles[1].width() >= 110)
    assert len(w._overview.tiles) == 124 and until(app, lambda: bar.maximum() == 0)


def test_two_windows_show_the_same_streams(app, make_window, station):
    w = make_window(streams=[PresetStream("A", station.url)])
    other = make_window(overview=True)
    [card], [tile] = cards(w), other._overview.tiles.values()
    card._name_edit.setText("B")
    card._on_name_changed()
    assert until(app, lambda: tile.text() == "B")
    w._client.add([PresetStream("C", station.url + "?2")])
    assert until(app, lambda: len(w._cards) == len(other._overview.tiles) == 2)
    assert until(app, lambda: station.connections == 2)     # received once, not once for each window


def test_window_opened_with_another_preset_asks_first(app, make_window, monkeypatch, tmp_path):
    (tmp_path / "presets").mkdir()
    (tmp_path / "presets" / "new.csv").write_text("name,url\nNew,http://127.0.0.1:1/new\n")
    w = make_window(streams=[PresetStream("A", "http://127.0.0.1:1/a")])
    answers = [QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes]
    monkeypatch.setattr(QMessageBox, "question", lambda *a: answers.pop(0))
    w._offer_preset("new")
    assert [s.name for s in w._streams.values()] == ["A"]
    w._offer_preset("new")
    assert until(app, lambda: [s.name for s in w._streams.values()] == ["New"])
    w._offer_preset("new")      # nothing to change: no question


def test_lost_service_does_not_look_good(app, make_window, station, monkeypatch, tmp_path):
    w = make_window(overview=True, streams=[PresetStream("A", station.url)])
    [tile] = w._overview.tiles.values()
    assert until(app, lambda: tile.color == GREEN)
    monkeypatch.setattr(w._client, "_start", lambda again: (_ for _ in ()).throw(OSError("no file")))
    service, monitor = w.service, w.service._monitor
    service.close()
    monkeypatch.setattr(service, "_answer", lambda *a: (_ for _ in ()).throw(OSError("crashed")))
    assert until(app, lambda: tile.color != GREEN and not tile.value and "⚠" in w._mail_status.text())
    monitor.stop()

    make_window.service(Settings(), streams=[PresetStream("A", station.url)])
    assert until(app, lambda: w._client.connected and w._overview.tiles[1].color == GREEN)


def test_garbage_is_collected_by_the_thread_of_the_window(app):
    """Another thread must not destroy parts of Qt."""
    timer = collect_garbage_here(app, every_ms=20)
    try:
        assert not gc.isenabled()

        class Loop:
            pass
        loop = Loop()
        loop.itself, gone = loop, weakref.ref(loop)
        del loop
        assert until(app, lambda: gone() is None)
    finally:
        timer.stop()
        gc.enable()


def test_icon_is_found_in_the_source_tree():
    assert bundled("icons", "LoudStream.ico").is_file()
