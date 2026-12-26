"""What a card shows for each snapshot, with a stand-in for the service."""

import os
from dataclasses import replace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from loudstream_core.alerts import Problem, State  # noqa: E402
from loudstream_core.monitor import StreamSnapshot  # noqa: E402
from loudstream_core.presets import PresetStream  # noqa: E402
from loudstream_core.settings import Settings  # noqa: E402
from loudstream_core.standards import MeteringStandard  # noqa: E402
from loudstream_core.stream_worker import Levels  # noqa: E402
from loudstream_gui.stream_card import StreamCard  # noqa: E402
from loudstream_gui.theme import GRAY, GREEN, RED, TEXT_DIM, YELLOW  # noqa: E402


class FakeClient:
    shown = None
    renamed = None

    def snapshot(self, stream_id):
        return self.shown

    def copy_display(self, stream_id, into):
        return True

    def rename(self, stream_id, name):
        self.renamed = name


@pytest.fixture
def card():
    app = QApplication.instance() or QApplication([])
    card = StreamCard(FakeClient(), 1, PresetStream("", "http://x.test/radio", ""), 0, Settings(),
                      MeteringStandard("R128", -23))
    card.app = app  # keep the application alive as long as the card
    return card


def show(card, state, problem=None, seconds=0, connected=True, lufs=-23.0, corr=0.9, error=""):
    card._client.shown = StreamSnapshot(state, problem, seconds, connected, Levels(lufs, corr), error)
    card.refresh_display()
    return card._lufs_label.text(), card._lufs_label.property("shown_color"), card._last_border[0]


@pytest.mark.parametrize("args, expected", [
    ((State.UP,), ("LUFS -23.0", GREEN, GRAY)),
    ((State.CHECKING, Problem.DISCONNECTED, 3, False), ("CONN… 00:03", YELLOW, YELLOW)),
    ((State.CHECKING, Problem.DISCONNECTED, 3, True), ("DOWN 00:03", YELLOW, YELLOW)),
    ((State.CHECKING, Problem.SILENCE, 8), ("SILENCE 00:08", YELLOW, YELLOW)),
    ((State.DOWN, Problem.SILENCE, 61), ("SILENCE 01:01", RED, RED)),
    ((State.DOWN, Problem.DISCONNECTED, 3700, False), ("DOWN 61:40", RED, RED)),
    ((State.UNSTABLE, Problem.STALLED, 12), ("STALL 00:12", RED, RED)),
    ((State.UNSTABLE,), ("LUFS -23.0", GREEN, RED))])
def test_states(card, args, expected):
    assert show(card, *args) == expected


def test_colours_follow_the_applied_standard(card):
    assert show(card, State.UP, lufs=-16)[1] == RED
    card.apply_settings(Settings(), MeteringStandard("Streaming", -16))
    assert show(card, State.UP, lufs=-16)[1] == GREEN
    assert show(card, State.UP, lufs=-70)[1] == TEXT_DIM


@pytest.mark.parametrize("problem, title, expected", [
    (None, "ARISA - <b>La notte</b>", "Song: ARISA - <b>La notte</b>"),
    (Problem.SILENCE, "ARISA - La notte", "Song: ARISA - La notte"),
    (None, "", "Song: the station sends no title"), (None, None, "Song: –"),
    (Problem.DISCONNECTED, "old", "Song: –"), (Problem.STALLED, "old", "Song: –")])
def test_song_title(card, problem, title, expected):
    card._client.shown = StreamSnapshot(State.UP, problem, 5, True, Levels(), "", title=title)
    card.refresh_display()
    assert card.song_line.text() == expected
    assert card.song_line.isHidden()        # only the overview has room for it
    card._client.shown = None
    card.refresh_display()
    assert card.song_line.text() == "Song: –"


def test_tooltip_follows_the_applied_settings(card):
    card.apply_settings(Settings(alert_confirm_seconds=45), card._standard)
    show(card, State.DOWN, Problem.SILENCE, 50)
    assert "after 45 s" in card._lufs_label.toolTip()


def test_connection_error_marks_the_name_and_clears_again(card):
    show(card, State.DOWN, Problem.DISCONNECTED, 40, error="refused")
    assert card._name_edit.text().startswith("⚠") and "refused" in card._name_edit.toolTip()
    show(card, State.UP)
    assert card._name_edit.text() == "http://x.test/radio"


def test_warning_sign_never_becomes_part_of_the_name(card):
    card._name_edit.setText("⚠ Radio One")
    card._on_name_changed()
    assert card._custom_name == card._client.renamed == "Radio One"


def test_password_in_the_address_is_not_shown():
    app = QApplication.instance() or QApplication([])
    url = "http://me:hunter2@x.test/radio"
    card = StreamCard(FakeClient(), 1, PresetStream("", url, ""), 0, Settings(),
                      MeteringStandard("R128", -23))
    show(card, State.DOWN, Problem.DISCONNECTED, 40, error="refused")
    assert "x.test/radio" in card._name_edit.text()
    assert "hunter2" not in card._name_edit.text() + card._name_edit.toolTip()
    card._on_name_changed()
    assert card._client.renamed is None and card.url == url      # the address is no name, and still in use
    assert app


def test_without_data_nothing_looks_good(card):
    show(card, State.UP)
    card._client.shown = None
    card.refresh_display()
    assert card._lufs_label.text() == "NO DATA" and card._status_dot.property("shown_color") != GREEN
    assert not card._curves_shown


def test_name_from_another_window(card):
    card.set_name("Radio Two")
    assert card._name_edit.text() == "Radio Two" and card._client.renamed is None
    card._on_name_changed()
    assert card._client.renamed is None        # nothing was edited here


def test_silent_channel_is_marked(card):
    show(card, State.UP)
    card._client.shown = replace(card._client.shown, dead_channel="left")
    card.refresh_display()
    assert (card._corr_label.text(), card._last_border[0]) == ("⚠ NO LEFT", YELLOW)
    assert card._lufs_label.text() == "LUFS -23.0"
    show(card, State.UP)
    assert card._corr_label.text().startswith("Φ") and card._last_border[0] == GRAY
