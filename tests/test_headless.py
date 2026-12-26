"""The program without a window, as a real process."""

import json
import os
import subprocess
import sys

import pytest
from fakes import wait_for

import LoudStreamHeadless
from loudstream_core import launch
from loudstream_core.client import ServiceClient
from loudstream_core.heartbeat import Heartbeat, login_session, read_beat
from loudstream_core.launch import has_session
from loudstream_core.presets import PresetStream, load_preset, save_preset
from loudstream_core.settings import SESSION_FILE
from loudstream_core.store import AlertStore
from loudstream_core.usage import read_rows


@pytest.fixture
def home(tmp_path, station):
    home = tmp_path / "home"
    (home / "presets").mkdir(parents=True)
    save_preset(home / "presets" / "Default.csv", [PresetStream("Radio", station.url)])
    return home


@pytest.fixture
def start(home):
    running = []

    def start(*arguments):
        running.append(subprocess.Popen([sys.executable, LoudStreamHeadless.__file__, *arguments],
                                        env={**os.environ, "LOUDSTREAM_HOME": str(home)}))
        return running[-1]
    yield start
    for process in running:
        process.kill()
        process.wait(10)


def is_owner(home, process):
    beat = read_beat(home)
    return beat and beat.pid == process.pid and not beat.closed


def test_outage_reaches_the_inbox_and_stop_ends_it(home, start, station, server):
    box, cfg = server
    (home / "settings.json").write_text(json.dumps({
        "smtp_enabled": True, "smtp_host": cfg.host, "smtp_port": cfg.port, "smtp_security": "none",
        "smtp_from": "m@radio.it", "global_alert_email": "tech@radio.it", "alert_confirm_seconds": 10}))
    with open(home / "presets" / "Default.csv", "a") as f:
        f.write("Bad,htp://x,\n")
    program = start()
    assert wait_for(lambda: box.messages, 30)
    assert "htp" not in box.messages[0][1]["Subject"] and "Bad" in box.messages[0][1].get_content()
    assert wait_for(lambda: station.connections == 1 and is_owner(home, program), 30)
    assert load_preset(home / SESSION_FILE).streams == [PresetStream("Radio", station.url)]
    assert wait_for(lambda: (home / "logs" / "usage.csv").exists())
    assert read_rows(home / "logs" / "usage.csv")[0][0].streams == 1

    station.mode = "stall"
    assert wait_for(lambda: len(box.messages) == 2, 40)
    assert "DOWN" in box.messages[1][1]["Subject"]
    assert start("--stop").wait(20) == 0
    assert program.wait(20) == 0
    assert read_beat(home).closed       # the watchdog leaves it closed


def test_window_or_a_newer_process_takes_over(home, start, station):
    first = start()
    assert wait_for(lambda: is_owner(home, first), 30)
    second = start()
    assert first.wait(30) == 0
    assert is_owner(home, second)
    Heartbeat(home, lambda: True, login_session()).beat()       # what the window does when it is opened
    assert second.wait(20) == 0
    assert not read_beat(home).closed and read_beat(home).pid == os.getpid()


def test_foreign_entry_from_before_the_start_is_ignored(tmp_path):
    """With a full disk our own entry may be missing: that is no reason to end."""
    heart = Heartbeat(tmp_path, lambda: True, "login")
    owner = LoudStreamHeadless.Ownership(tmp_path, heart)
    assert owner.lost() == ""
    (tmp_path / "heartbeat.json").write_text('{"pid": 1, "session": "", "closed": false}')
    assert owner.lost() == ""
    heart.beat()
    assert owner.lost() == ""
    (tmp_path / "heartbeat.json").write_text("damaged")
    assert owner.lost() == ""
    (tmp_path / "heartbeat.json").write_text('{"pid": 1, "session": "", "closed": false}')
    assert "taken over" in owner.lost()


def test_nothing_to_monitor_is_an_error(home, start):
    (home / "presets" / "Default.csv").unlink()
    assert start().wait(30) == 2


def test_nothing_to_monitor_is_told_once(home, start, server):
    """The system starts it again every few seconds: that must not send an email each time."""
    box, cfg = server
    (home / "presets" / "Default.csv").unlink()
    (home / "settings.json").write_text(json.dumps({
        "smtp_enabled": True, "smtp_host": cfg.host, "smtp_port": cfg.port, "smtp_security": "none",
        "smtp_from": "m@radio.it", "global_alert_email": "tech@radio.it"}))
    for _ in range(3):
        assert start().wait(30) == 2
        assert len(box.messages) == 1
    assert "'default' was not found" in box.messages[0][1].get_content()
    assert AlertStore(home / "alerts.db").pending() == 0


def test_damaged_settings_do_not_turn_the_emails_off(home, start, server):
    box, cfg = server
    file = home / "settings.json"
    file.write_text(json.dumps({
        "smtp_enabled": True, "smtp_host": cfg.host, "smtp_port": cfg.port, "smtp_security": "none",
        "smtp_from": "m@radio.it", "global_alert_email": "tech@radio.it"}))
    first = start()
    assert wait_for(lambda: is_owner(home, first), 30)
    first.kill()
    first.wait(10)
    file.write_text('{"smtp_enabled": tru')
    second = start()
    assert wait_for(lambda: box.messages, 30)
    assert "last good" in box.messages[0][1].get_content()
    assert wait_for(lambda: is_owner(home, second), 30)


def test_without_usable_settings_it_does_not_pretend_to_monitor(home, start):
    """Emails would be off, and nobody would know. The system tries again and shows the failure."""
    (home / "settings.json").write_text('{"smtp_enabled": tru')
    for _ in range(2):
        assert start().wait(30) == 1
    assert "settings" in (home / "logs" / "loudstream.log").read_text().lower()
    assert read_beat(home) is None


def test_started_by_a_window_it_waits_for_the_first_stream(home, station):
    """The whole way: the window starts it, configures it, survives its crash and ends it."""
    (home / "presets" / "Default.csv").unlink()
    commands = []

    def launch_service(again):
        commands.append(launch.service_for_window(home, None, again))
        return subprocess.Popen(commands[-1], env={**os.environ, "LOUDSTREAM_HOME": str(home)})
    client = ServiceClient(home, launch_service)
    client.open()
    try:
        assert wait_for(lambda: client.connected, 30) and client.streams == {} and not client.problems
        client.add([PresetStream("Radio", station.url)])
        assert wait_for(lambda: client.streams and has_session(home), 10)
        assert wait_for(lambda: (s := client.snapshot(1)) and s.problem is None, 20)

        first = client._process
        first.kill()
        assert wait_for(lambda: not client.connected and client.snapshot(1) is None, 10)
        assert wait_for(lambda: client.connected and client._process is not first, 30)
        assert [s.name for s in client.streams.values()] == ["Radio"] and "--preset" in commands[-1]
    finally:
        client.close(stop_service=True)
    assert client._process.wait(20) == 0
    assert read_beat(home).closed and len(commands) == 2


def test_window_that_closes_at_once_leaves_nothing_behind(home):
    client = ServiceClient(home, lambda again: subprocess.Popen(
        launch.service_for_window(home, None, again), env={**os.environ, "LOUDSTREAM_HOME": str(home)}))
    client.open()
    assert wait_for(lambda: client._process)
    process = client._process
    client.close(stop_service=True)
    assert process.wait(20) is not None and read_beat(home).closed


def test_problems_and_the_default_for_a_window(home):
    report, name = LoudStreamHeadless.read_streams(home, "missing", or_default=True)
    assert "missing" in report.problems[0] and len(report.streams) == 1 and name == "Default"
    report, name = LoudStreamHeadless.read_streams(home, "missing")
    assert report.problems and not report.streams
    save_preset(home / SESSION_FILE, report.streams)
    assert LoudStreamHeadless.read_streams(home, str(home / SESSION_FILE))[1] == ""     # is no preset


def test_program_without_a_window_needs_no_qt():
    code = "import sys; sys.modules['PyQt6'] = sys.modules['pyqtgraph'] = None; import LoudStreamHeadless"
    subprocess.run([sys.executable, "-c", code], check=True, cwd=os.path.dirname(LoudStreamHeadless.__file__))


def test_removed_streams_stay_removed(tmp_path):
    session = LoudStreamHeadless.Session(tmp_path / SESSION_FILE)
    session.save([])        # nothing could be loaded: that is no decision of the user
    assert not (tmp_path / SESSION_FILE).exists()
    session.save([PresetStream("A", "http://a/1")])
    session.save([])
    for command in (launch.command(tmp_path, headless=True), launch.service_for_window(tmp_path, None, True)):
        assert command[command.index("--preset") + 1] == str(tmp_path / SESSION_FILE)
    assert LoudStreamHeadless.read_streams(tmp_path, str(tmp_path / SESSION_FILE))[0].streams == []
    (tmp_path / SESSION_FILE).write_text("")        # damaged, not emptied
    assert "--preset" not in launch.command(tmp_path, headless=True)


def test_emptied_list_is_no_reason_to_end(home, start, station):
    """The watchdog would start it again and again, and report that monitoring has stopped."""
    save_preset(home / SESSION_FILE, [])
    process = start("--preset", str(home / SESSION_FILE))
    assert wait_for(lambda: is_owner(home, process), 30)
    client = ServiceClient(home, lambda again: pytest.fail("there is a service"))
    client.open()
    try:
        assert wait_for(lambda: client.connected, 10) and client.streams == {}
        client.add([PresetStream("Radio", station.url)])
        assert wait_for(lambda: load_preset(home / SESSION_FILE).streams, 10)
    finally:
        client.close(stop_service=True)
    assert process.wait(20) == 0


def test_command_opens_the_last_streams(tmp_path):
    assert "--preset" not in launch.command(tmp_path, headless=True)
    save_preset(tmp_path / SESSION_FILE, [PresetStream("A", "http://a/1")])
    command = launch.command(tmp_path, headless=True)
    assert command[-2:] == ["--preset", str(tmp_path / SESSION_FILE)] and "LoudStreamHeadless" in command[-3]
    assert "LoudStreamHeadless" not in launch.command(tmp_path, headless=False)[-3]
