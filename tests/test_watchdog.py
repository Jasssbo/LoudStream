"""Time passes only by calling check(): one call is ten seconds."""

import os
import sys

import pytest
from fakes import mail_server, wait_for

import LoudStreamWatchdog
from loudstream_core.heartbeat import Beat, Heartbeat, login_session
from loudstream_core.presets import PresetStream, save_preset
from loudstream_core.settings import SESSION_FILE, Settings, SettingsStore
from loudstream_core.store import AlertStore
from loudstream_core.watchdog import Reporter, Watchdog


class Rig:
    """LoudStream with switches: is it running, does it start, does it hang?"""

    def __init__(self):
        self.running, self.starts, self.frozen = True, True, False
        self.beat = Beat(1000.0, 77, "login1")
        self.started, self.killed, self.mails = 0, [], []
        self.dog = self.new_watchdog("login1")

    def new_watchdog(self, session):
        self.session = session
        self.dog = Watchdog(None, self, lambda *mail: self.mails.append(mail), session, lambda _: self.beat)
        return self.dog

    def start(self):
        self.started += 1
        if self.starts:
            self.running, self.frozen = True, False
            self.beat = Beat(self.beat.changed if self.beat else 0.0, 78, self.session)

    def kill(self, pid):
        self.killed.append(pid)
        was, self.running = self.running, False
        return was

    def run(self, checks):
        for _ in range(checks):
            if self.running and not self.frozen:
                self.beat = Beat(self.beat.changed + 10, self.beat.pid, self.session)
            self.dog.check()
        return self


@pytest.fixture
def rig():
    return Rig()


def test_running_program_is_left_alone(rig):
    rig.run(500)
    assert (rig.started, rig.killed, rig.mails) == (0, [], [])


def test_crashed_program_is_started_and_reported_once(rig):
    rig.run(20)
    rig.running = False
    rig.run(5)
    assert rig.started == 0         # a short pause is no crash
    rig.run(100)
    assert rig.started == 1 and len(rig.mails) == 1
    assert "was not running" in rig.mails[0][0] and "started again" in rig.mails[0][1]


def test_frozen_program_is_ended_and_started(rig):
    rig.run(20)
    rig.frozen = True
    rig.run(20)
    assert rig.killed == [77] and rig.started == 1
    assert "did not respond" in rig.mails[0][0]


def test_closing_by_the_user_is_respected(rig):
    rig.run(20)
    rig.running, rig.beat = False, Beat(2000.0, 77, "login1", closed=True)
    rig.run(500)
    rig.new_watchdog("login1")      # the watchdog itself was started again
    rig.run(500)
    assert (rig.started, rig.mails) == (0, [])


def test_closed_program_returns_after_the_next_login_without_a_mail(rig):
    rig.running, rig.beat = False, Beat(2000.0, 77, "login1", closed=True)
    rig.new_watchdog("login2")
    rig.run(20)
    assert (rig.started, rig.mails) == (1, [])


def test_restart_of_the_pc_is_noticed_at_once_and_reported(rig):
    rig.running = False
    rig.new_watchdog("login2")
    rig.run(2)
    assert rig.started == 1
    rig.run(10)
    assert len(rig.mails) == 1


def test_first_use_starts_the_program_without_a_mail(rig):
    rig.running, rig.beat = False, None
    rig.run(20)
    assert (rig.started, rig.mails) == (1, [])


def test_program_that_does_not_start_is_reported_and_retried_slowly(rig):
    rig.run(20)
    rig.running = rig.starts = False
    rig.run(30)
    assert rig.mails == []          # it may still come back by itself
    rig.run(18)
    assert len(rig.mails) == 1      # after eight minutes at the latest
    rig.run(312)                    # one hour in total
    assert 8 <= rig.started <= 15
    assert [subject for subject, _ in rig.mails] == ["[LoudStream ALERT] Monitoring has stopped"]
    rig.starts = True
    rig.run(100)
    assert len(rig.mails) == 2 and "started again" in rig.mails[1][1]


def test_program_that_keeps_crashing_does_not_flood_the_inbox(rig):
    rig.run(20)
    for _ in range(360):
        if rig.running and rig.dog._good >= 3:
            rig.running = False     # crashes after half a minute
        rig.run(1)
    assert rig.started >= 8 and len(rig.mails) == 3
    assert "keeps stopping" in rig.mails[-1][1] and "keeps stopping" not in rig.mails[0][1]
    rig.run(200)
    rig.running = False
    rig.run(20)
    assert len(rig.mails) == 4      # stable in between: a new incident


def test_crash_right_after_a_start_does_not_wait_for_a_slow_start(rig):
    """It had started, so the two minutes allowed for starting are no reason to wait."""
    rig.running, rig.beat = False, None
    rig.run(3)
    assert rig.started == 1 and rig.dog._good
    rig.running = False
    rig.run(7)
    assert rig.started == 2


def test_slow_start_is_not_interrupted(rig):
    rig.run(20)
    rig.running = rig.starts = False
    rig.run(17)
    assert rig.started == 1         # still has time


# ── email ────────────────────────────────────────────────────────────────────
def test_report_is_sent_while_loudstream_is_down(tmp_path):
    with mail_server() as (box, cfg):
        SettingsStore(tmp_path / "settings.json").save(Settings(
            smtp_enabled=True, smtp_host=cfg.host, smtp_port=cfg.port, smtp_security="none",
            smtp_from="m@radio.it", global_alert_email="tech@radio.it"))
        reporter = Reporter(tmp_path)
        reporter.report("Stopped", "body")
        reporter.process(loudstream_is_down=True)
        assert wait_for(lambda: box.messages)
        assert box.messages[0][0] == ["tech@radio.it"]
        reporter.process(loudstream_is_down=False)
        assert reporter._notifier is None


def test_without_recipients_nothing_is_stored(tmp_path):
    reporter = Reporter(tmp_path)
    reporter.report("Stopped", "body")
    reporter.process(True)
    assert not (tmp_path / "alerts.db").exists() and not reporter._waiting


def test_report_waits_for_a_busy_database(tmp_path, monkeypatch):
    SettingsStore(tmp_path / "settings.json").save(Settings(
        smtp_enabled=True, smtp_host="127.0.0.1", smtp_port=1, smtp_security="none", smtp_from="m@radio.it",
        global_alert_email="tech@radio.it"))
    real = AlertStore.notify
    monkeypatch.setattr(AlertStore, "notify", lambda *a: (_ for _ in ()).throw(OSError("locked")))
    reporter = Reporter(tmp_path)
    reporter.report("Stopped", "body")
    with pytest.raises(OSError):
        reporter.process(True)
    monkeypatch.setattr(AlertStore, "notify", real)
    reporter.process(True)
    assert reporter._store.pending() == 1
    reporter.process(False)


# ── the program ──────────────────────────────────────────────────────────────
def test_same_streams_are_opened_again(tmp_path):
    program = LoudStreamWatchdog.Program(tmp_path)
    assert "--preset" not in program.command()
    (tmp_path / SESSION_FILE).write_text("damaged")
    assert "--preset" not in program.command()
    save_preset(tmp_path / SESSION_FILE, [PresetStream("A", "http://a/1")])
    assert program.command()[-2:] == ["--preset", str(tmp_path / SESSION_FILE)]


def test_program_is_really_ended(tmp_path, monkeypatch):
    program = LoudStreamWatchdog.Program(tmp_path)
    monkeypatch.setattr(program, "command", lambda: [sys.executable, "-c", "import time; time.sleep(60)"])
    program.start()
    process = program._process
    assert program.kill(0) and process.poll() is not None
    assert not program.kill(0)


@pytest.fixture
def pair(tmp_path, monkeypatch):
    """The watchdog has opened a window, and the window has started the monitoring."""
    import subprocess
    sleeping = [sys.executable, "-c", "import time; time.sleep(60)"]
    program = LoudStreamWatchdog.Program(tmp_path)
    monkeypatch.setattr(program, "command", lambda: sleeping)
    program.start()
    window, service = program._process, subprocess.Popen(sleeping)

    def kill_other(pid):
        if pid != service.pid or service.poll() is not None:
            return False
        service.kill()
        service.wait()
        return True
    monkeypatch.setattr(LoudStreamWatchdog, "IS_WINDOWS", True)
    monkeypatch.setattr(program, "_kill_other", kill_other)
    yield program, window, service
    for process in (window, service):
        process.kill()
        process.wait()


def test_monitoring_that_hangs_is_ended_and_not_its_window(pair):
    program, window, service = pair
    assert program.kill(service.pid)
    assert service.poll() is not None and window.poll() is None


def test_window_goes_on_if_its_monitoring_has_just_ended(pair):
    program, window, service = pair
    service.kill()
    service.wait()
    assert not program.kill(service.pid) and window.poll() is None


def test_program_that_never_began_to_monitor_is_ended(pair):
    """Or every try would open one more window."""
    program, window, _ = pair
    assert program.kill(0) and window.poll() is not None


def test_another_program_with_the_same_number_is_not_ended(tmp_path):
    import subprocess
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        assert not LoudStreamWatchdog.Program(tmp_path).kill(other.pid)
        assert other.poll() is None
    finally:
        other.kill()
        other.wait()


def test_only_one_watchdog_runs(tmp_path):
    first = LoudStreamWatchdog.lock(tmp_path / "l")
    assert first and LoudStreamWatchdog.lock(tmp_path / "l") is None
    first.close()
    again = LoudStreamWatchdog.lock(tmp_path / "l")
    assert again
    again.close()


def test_watchdog_closes_together_with_the_window(tmp_path):
    """The task of Windows starts it every minute: it must also end at once if LoudStream was closed."""
    import subprocess
    heart = Heartbeat(tmp_path, lambda: True, login_session())
    heart.beat()

    def watch():
        return subprocess.Popen([sys.executable, LoudStreamWatchdog.__file__],
                                env={**os.environ, "LOUDSTREAM_HOME": str(tmp_path)})
    process = watch()
    try:
        assert wait_for(lambda: (tmp_path / "logs" / "watchdog.log").exists(), 20)
        assert process.poll() is None
        heart.stop(closed_by_user=True)
        assert process.wait(20) == 0
        process = watch()
        assert process.wait(8) == 0
    finally:
        process.kill()
        process.wait()


def test_watchdog_starts_the_program_without_a_window_if_wanted(tmp_path):
    program = LoudStreamWatchdog.Program(tmp_path)
    assert "LoudStreamHeadless" not in " ".join(program.command())
    SettingsStore(tmp_path / "settings.json").save(Settings(without_window=True))
    assert "LoudStreamHeadless" in " ".join(program.command())


@pytest.mark.parametrize("session, closed, headless", [
    (login_session(), False, True),     # the window may still be open: no second one
    ("an earlier login", False, False),
    (login_session(), True, False)])
def test_after_a_crash_only_the_monitoring_is_started(tmp_path, session, closed, headless):
    heart = Heartbeat(tmp_path, lambda: True, session)
    heart.stop(closed_by_user=True) if closed else heart.beat()
    command = " ".join(LoudStreamWatchdog.Program(tmp_path).command())
    assert ("LoudStreamHeadless" in command) == headless
