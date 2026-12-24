"""The built program, as a user gets it. Runs only if LOUDSTREAM_EXE is the path of the executable."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import av
import pytest
from fakes import CERTIFICATE, mail_server, wait_for

from loudstream_core import secrets
from loudstream_core.tls import ffmpeg_options

EXE = os.environ.get("LOUDSTREAM_EXE", "")
pytestmark = pytest.mark.skipif(not EXE, reason="LOUDSTREAM_EXE is not set")

VALID = "https://github.com/"       # any site with a certificate from a public authority


@pytest.mark.parametrize("security", ["ssl", "starttls"])
def test_outage_reaches_the_inbox(station, tmp_path, monkeypatch, security):
    """With encryption, a login and, on Windows, a password that only this user can decrypt."""
    monkeypatch.setenv("SSL_CERT_FILE", str(CERTIFICATE))
    with mail_server(security) as (box, cfg):
        check_outage(station, box, cfg, tmp_path)


def check_outage(station, box, cfg, tmp_path):
    password = "right"
    if sys.platform == "win32":
        password = secrets.protect(password)
        assert password.startswith("dpapi:")
    home = tmp_path / "home"
    (home / "presets").mkdir(parents=True)
    (home / "presets" / "Default.csv").write_text(f"name;url;email\nRadio;{station.url};tech@radio.it\n")
    (home / "settings.json").write_text(json.dumps({
        "smtp_enabled": True, "smtp_host": cfg.host, "smtp_port": cfg.port,
        "smtp_security": cfg.security, "smtp_user": "monitor", "smtp_pass": password,
        "smtp_from": "m@radio.it", "alert_confirm_seconds": 10}))
    env = dict(os.environ)
    if sys.platform == "win32":
        env.pop("QT_QPA_PLATFORM", None)    # a real window
    program = subprocess.Popen([EXE], env=env)
    log = home / "logs" / "loudstream.log"
    try:
        assert wait_for(lambda: station.connections or program.poll() is not None, 60)
        time.sleep(5)       # long enough to be up
        station.mode = "silence"
        assert wait_for(lambda: len(box.messages) == 1, 40)
        station.mode = "tone"
        assert wait_for(lambda: len(box.messages) == 2, 40)
        assert program.poll() is None
    finally:
        program.kill()
        program.wait(10)
        text = log.read_text(encoding="utf-8") if log.exists() else "no log file"
        print(text)
    assert "DOWN" in box.messages[0][1]["Subject"] and "RECOVERED" in box.messages[1][1]["Subject"]
    assert "Traceback" not in text and "ffplay not found" not in text


def test_no_personal_files_are_shipped():
    shipped = {f.name for f in Path(EXE).parent.rglob("customization/**/*") if f.is_file()}
    assert shipped == {"standards.json", "Default.csv"}


@pytest.mark.skipif(sys.platform != "win32", reason="ffplay is shipped on Windows only")
def test_licences_are_shipped():
    folder = Path(EXE).parent / "licenses"
    assert (folder / "THIRD-PARTY.txt").is_file() and (folder / "ffplay" / "LICENSE.txt").is_file()


def test_monitoring_finds_the_certificates_of_the_system():
    with pytest.raises(av.error.InvalidDataError):      # a web page: connected, but not audio
        av.open(VALID, options=ffmpeg_options(), timeout=20)


def test_preview_verifies_certificates(serve, monkeypatch):
    pytest.importorskip("PyQt6")
    from loudstream_gui import audio_player
    shipped = Path(EXE).with_name("ffplay.exe")
    if sys.platform == "win32":
        assert shipped.is_file()
        monkeypatch.setattr(audio_player, "find_binary", lambda name: str(shipped))
    monkeypatch.setenv("SDL_AUDIODRIVER", "dummy")

    def play(url):
        command = audio_player.AudioPlayer(url, 150000, 1000000)._command()
        done = subprocess.run(command, capture_output=True, timeout=60)
        return done.stderr.decode(errors="replace")

    def answer(request):
        request.send_response(200)
        request.end_headers()
        request.wfile.write(b"not audio" * 1000)
    assert "Invalid data" in play(VALID)
    assert "Invalid data" not in play(serve(answer, https=True))
