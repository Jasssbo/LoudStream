"""The built program, as a user gets it. Runs only if LOUDSTREAM_EXE is the path of the executable."""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import av
import pytest
from fakes import CERTIFICATE, mail_server, wait_for

from loudstream_core import autostart, launch, secrets
from loudstream_core.heartbeat import read_beat
from loudstream_core.tls import ffmpeg_options
from loudstream_core.usage import read_rows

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
    try:
        assert wait_for(lambda: station.connections or program.poll() is not None, 60)
        time.sleep(5)       # long enough to be up
        station.mode = "silence"
        assert wait_for(lambda: len(box.messages) == 1, 40)
        station.mode = "tone"
        assert wait_for(lambda: len(box.messages) == 2, 40)
        assert program.poll() is None
        service = read_beat(home).pid
        assert service != program.pid
        program.kill()                      # monitoring goes on without the window
        program.wait(10)
        station.mode = "silence"
        assert wait_for(lambda: len(box.messages) == 3, 40)
    finally:
        program.kill()
        program.wait(10)
        subprocess.run([Path(EXE).with_name(launch.EXE_NAMES[1]), "--stop"], check=True, timeout=30)
        time.sleep(3)
        text = "".join(f.read_text(encoding="utf-8") for f in (home / "logs").glob("*.log")) or "no log file"
        print(text)
    assert "DOWN" in box.messages[0][1]["Subject"] and "RECOVERED" in box.messages[1][1]["Subject"]
    assert "Traceback" not in text and "ffplay not found" not in text
    assert read_rows(home / "logs" / "usage.csv")[0][0].memory_mb > 20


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


def test_program_without_a_window(station, server, tmp_path):
    """Loads no Qt, receives in a child process and ends on request."""
    box, cfg = server
    home = tmp_path / "home"
    (home / "presets").mkdir(parents=True)
    (home / "presets" / "Default.csv").write_text(f"name,url,email\nRadio,{station.url},tech@radio.it\n")
    (home / "settings.json").write_text(json.dumps({
        "smtp_enabled": True, "smtp_host": cfg.host, "smtp_port": cfg.port, "smtp_security": "none",
        "smtp_from": "m@radio.it", "alert_confirm_seconds": 10}))
    exe = Path(EXE).with_name(launch.EXE_NAMES[1])
    program = subprocess.Popen([exe])
    try:
        assert wait_for(lambda: station.connections == 1, 60)
        time.sleep(5)
        station.mode = "silence"
        assert wait_for(lambda: len(box.messages) == 1, 40)
        subprocess.run([exe, "--stop"], check=True, timeout=30)
        assert program.wait(20) == 0
    finally:
        program.kill()
        program.wait(10)
        print((home / "logs" / "loudstream.log").read_text(encoding="utf-8"))


WATCHDOG = Path(EXE).parent / (autostart.WATCHDOG_EXE if sys.platform == "win32" else "LoudStreamWatchdog")


def end(pid):
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
    else:
        os.kill(pid, signal.SIGKILL)


def test_watchdog_brings_loudstream_back(station, server, tmp_path):
    box, cfg = server
    home = tmp_path / "home"
    home.mkdir()
    (home / "last_session.csv").write_text(f"name,url,email\nRadio,{station.url},\n")
    (home / "settings.json").write_text(json.dumps({
        "smtp_enabled": True, "smtp_host": cfg.host, "smtp_port": cfg.port, "smtp_security": "none",
        "smtp_from": "m@radio.it", "global_alert_email": "tech@radio.it", "without_window": True}))
    env = dict(os.environ)
    if sys.platform == "win32":
        env.pop("QT_QPA_PLATFORM", None)
    watchdog = subprocess.Popen([str(WATCHDOG)], env=env)
    pids = []

    def running():
        beat = read_beat(home)
        if beat and beat.pid and beat.pid not in pids:
            pids.append(beat.pid)
            return True
        return False
    try:
        assert wait_for(running, 60)                            # it was not open yet
        assert wait_for(lambda: station.connections == 1, 30)   # with the streams of the last session
        assert box.messages == []
        end(pids[0])
        assert wait_for(running, 120)
        assert wait_for(lambda: station.connections == 2, 30)
        assert wait_for(lambda: box.messages, 40)
        assert "was not running" in box.messages[0][1]["Subject"]
    finally:
        watchdog.kill()
        watchdog.wait(10)
        for pid in pids[-1:]:
            end(pid)
        for log in (home / "logs").glob("*.log"):
            print(log.read_text(encoding="utf-8"))


@pytest.mark.skipif(sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true",
                    reason="changes the scheduled tasks of the user")
def test_windows_keeps_the_watchdog_running():
    def pids(name):
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH", "/FI", f"IMAGENAME eq {name}"],
                             capture_output=True, text=True).stdout
        return {int(line.split('","')[1]) for line in out.splitlines() if line.startswith('"')}
    name = autostart.WATCHDOG_EXE
    assert not autostart.is_enabled(WATCHDOG)
    try:
        autostart.enable(WATCHDOG)
        assert autostart.is_enabled(WATCHDOG)
        assert wait_for(lambda: pids(name), 90)
        assert wait_for(lambda: pids("LoudStream.exe"), 60)
        first, program = pids(name), pids("LoudStream.exe")
        for pid in first:
            end(pid)
        assert wait_for(lambda: pids(name) - first, 100)
        assert pids("LoudStream.exe") == program        # not affected by the end of the watchdog
    finally:
        autostart.disable()
        for name_ in launch.EXE_NAMES:
            for pid in pids(name_):
                end(pid)
    assert not autostart.is_enabled(WATCHDOG) and wait_for(lambda: not pids(name), 10)
