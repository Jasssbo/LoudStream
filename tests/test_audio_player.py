"""The preview process, with a harmless stand-in for ffplay."""

import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from fakes import wait_for  # noqa: E402
from PyQt6.QtCore import Qt  # noqa: E402

from loudstream_gui import audio_player  # noqa: E402
from loudstream_gui.audio_player import AudioPlayer, kill_all_ffplay  # noqa: E402


@pytest.fixture
def make_player(monkeypatch):
    def make(code):
        monkeypatch.setattr(AudioPlayer, "_command", lambda self: [sys.executable, "-c", code])
        player = AudioPlayer("http://x.test/", 1, 2)
        player.ended = []
        player.stopped.connect(lambda: player.ended.append(1), Qt.ConnectionType.DirectConnection)
        return player
    yield make
    kill_all_ffplay()


def test_stop_ends_the_process(make_player):
    player = make_player("import time; time.sleep(60)")
    player.start()
    assert wait_for(lambda: player._proc, 10)
    proc = player._proc
    player.stop()
    assert wait_for(lambda: player.ended, 10)
    assert proc.poll() is not None and audio_player._running == []


def test_stop_right_after_start(make_player):
    player = make_player("import time; time.sleep(60)")
    player.start()
    player.stop()
    assert wait_for(lambda: player.ended, 10) and audio_player._running == []


def test_process_that_ends_by_itself_is_reported(make_player):
    player = make_player("")
    player.start()
    assert wait_for(lambda: player.ended, 10) and audio_player._running == []


def test_missing_ffplay_is_reported_not_fatal(monkeypatch, make_player, caplog):
    player = make_player("")
    monkeypatch.setattr(AudioPlayer, "_command", lambda self: ["/does/not/exist"])
    player.start()
    assert wait_for(lambda: player.ended, 10)
    assert "ffplay" in caplog.text


def test_closing_the_program_ends_every_preview(make_player):
    player = make_player("import time; time.sleep(60)")
    player.start()
    assert wait_for(lambda: player._proc, 10)
    proc = player._proc
    kill_all_ffplay()
    assert proc.poll() is not None


def test_command_uses_the_probing_settings():
    command = AudioPlayer("http://x.test/a", 90_000, 700_000)._command()
    assert command[command.index("-probesize") + 1] == "90000"
    assert command[command.index("-analyzeduration") + 1] == "700000"
    assert command[-1] == "http://x.test/a"
    assert "LoudStream/" in command[command.index("-user_agent") + 1]


def test_certificates_are_verified_for_https_only():
    """ffplay refuses to start if an address does not use one of its options."""
    def command(url): return AudioPlayer(url, 1, 2)._command()
    secure = command("https://x.test/a")
    assert secure[secure.index("-tls_verify") + 1] == "1"
    assert "-tls_verify" not in command("http://x.test/a")
