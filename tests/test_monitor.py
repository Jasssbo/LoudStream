import dataclasses
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fakes import wait_for

from loudstream_core.alerts import Problem, Reading, State
from loudstream_core.connectivity import LOCAL, ConnectionCheck
from loudstream_core.monitor import Monitor, fill_template, format_duration
from loudstream_core.notifier import Delivery, Notifier, smtp_config
from loudstream_core.settings import Settings
from loudstream_core.store import AlertStore, stream_key
from loudstream_core.stream_worker import Levels

SETTINGS = Settings(smtp_enabled=True, smtp_host="h", smtp_from="m@radio.it",
                    global_alert_email="ops@radio.it")


class FakeWorker:
    levels = Levels()
    title = None

    def __init__(self, url, settings):
        self.url, self.settings, self.error = url, settings, ""
        self.connected, self.last_audio, self.loud, self.failed_at = False, None, 0.0, None
        self.failure, self.stopped, self.replaced = "", False, 0
        self.dead, self.dead_sec, self.answered_at = "", 0.0, None

    def start(self, delay=0.0): pass
    def stop(self): self.stopped = True

    def replacement(self):
        new = FakeWorker(self.url, self.settings)
        new.last_audio, new.loud, new.replaced = self.last_audio, self.loud, self.replaced + 1
        return new

    def reading(self):
        return Reading(self.connected, self.last_audio, 0.0, self.loud, self.failed_at,
                       self.dead, self.dead_sec)


class Rig:
    def __init__(self, path, clock, settings=SETTINGS):
        self.clock, self.sent, self.failing, self.online = clock, [], False, True
        self.store = AlertStore(path, clock)
        self.notifier = Notifier(self.store, smtp_config(settings), self._send)
        self.workers = {}
        self.monitor = Monitor(settings, self.store, self.notifier, clock, clock, self._worker,
                               ConnectionCheck(lambda host, port: self.online, run=lambda work: work()))

    def _worker(self, url, settings):
        self.workers[url] = FakeWorker(url, settings)
        return self.workers[url]

    def _send(self, cfg, recipients, subject, body, identity):
        if self.failing:
            raise OSError("network unreachable")
        self.sent.append((recipients, subject, body))
        return Delivery()

    def run(self, seconds, up=True):
        for _ in range(int(seconds * 2)):
            self.clock.now += 0.5
            for w in self.workers.values():
                w.connected = up
                if up:
                    w.last_audio = self.clock.now
                    w.loud += 0.5
                    w.dead_sec = w.dead_sec + 0.5 if w.dead else 0.0
                else:
                    w.failed_at = self.clock.now
            self.monitor.tick()
            while self.notifier.process_once():
                pass
        return self

    @property
    def subjects(self): return [s for _, s, _ in self.sent]


@pytest.fixture
def rig(tmp_path, clock):
    return Rig(tmp_path / "a.db", clock)


def test_outage_and_recovery_mails(rig):
    sid = rig.monitor.add("http://a/1", "Radio A", "tech@a.it")
    rig.run(60)
    rig.workers["http://a/1"].error = "404 Not Found"
    rig.run(35, up=False)
    assert rig.monitor.snapshot(sid).state is State.DOWN
    assert rig.monitor.snapshot(sid).problem is Problem.DISCONNECTED
    rig.run(40)
    assert rig.subjects == ["[LoudStream ALERT] Stream DOWN / SILENT: Radio A",
                            "[LoudStream RECOVERY] Stream RECOVERED: Radio A"]
    recipients, _, body = rig.sent[0]
    assert recipients == ["tech@a.it", "ops@radio.it"]
    assert "404 Not Found" in body and "Down Duration: 30s" in body


def test_mail_server_down_during_whole_outage_loses_nothing(rig):
    rig.monitor.add("http://a/1", "A")
    rig.run(60)
    rig.failing = True
    rig.run(120, up=False)
    assert rig.monitor.health.error == "network unreachable"
    rig.failing = False
    rig.run(310, up=False)
    assert len(rig.sent) == 1


def test_flapping_stream_sends_two_mails_in_total(rig):
    """Used to send 16 mails in 10 minutes."""
    rig.monitor.add("http://a/1", "A")
    rig.run(60)
    for _ in range(40):
        rig.run(8, up=False).run(7)
    rig.run(60)
    assert ["UNSTABLE" in s for s in rig.subjects] == [True, False]
    assert "RECOVERED" in rig.subjects[1]


def test_restart_during_outage(rig, tmp_path, clock):
    rig.monitor.add("http://a/1", "A")
    rig.run(60).run(60, up=False)
    after = Rig(tmp_path / "a.db", clock)
    after.monitor.add("http://a/1", "A")
    after.run(120, up=False)
    assert after.sent == []
    after.run(60)
    assert len(after.sent) == 1 and "RECOVERED" in after.subjects[0]


def test_two_instances_send_each_mail_once(rig, tmp_path, clock):
    other = Rig(tmp_path / "a.db", clock)
    for r in (rig, other):
        r.monitor.add("http://a/1", "A")
    for up, seconds in ((True, 60), (False, 60), (True, 60)):
        for _ in range(seconds):
            rig.run(1, up)
            clock.now -= 1
            other.run(1, up)
    assert len(rig.sent) + len(other.sent) == 2


def test_mail_enabled_during_an_outage_reports_it(tmp_path, clock):
    rig = Rig(tmp_path / "b.db", clock, dataclasses.replace(SETTINGS, smtp_enabled=False))
    rig.monitor.add("http://a/1", "A")
    rig.run(60).run(60, up=False)
    assert rig.sent == []
    rig.monitor.configure(SETTINGS)
    rig.run(5, up=False)
    assert len(rig.sent) == 1


def test_reminders(rig):
    rig.monitor.configure(dataclasses.replace(SETTINGS, alert_cooldown_mins=5))
    rig.monitor.add("http://a/1", "A")
    rig.run(60).run(30 + 5 * 60 * 3 + 5, up=False)
    assert len(rig.sent) == 4


def test_missing_recipient_is_visible(tmp_path, clock):
    rig = Rig(tmp_path / "c.db", clock, dataclasses.replace(SETTINGS, global_alert_email=""))
    rig.monitor.add("http://a/1", "A")
    assert "recipient" in rig.monitor.health.error


def test_failure_in_one_stream_does_not_stop_the_others(rig):
    rig.monitor.add("http://a/1", "A")
    rig.monitor.add("http://a/2", "B")
    rig.workers["http://a/1"].reading = lambda: 1 / 0
    rig.run(60, up=False)
    assert len(rig.sent) == 1 and rig.subjects[0].endswith("B")
    assert "division" in rig.monitor.health.error


def sixteen(rig):
    for i in range(16):
        rig.monitor.add(f"http://host{i}/live", f"R{i}", f"tech{i}@radio.it")
    return rig.run(60)


def test_failure_of_this_pc_is_not_blamed_on_the_stations(rig):
    """A 60 s cut of the monitor's own connection used to send 32 emails."""
    sixteen(rig)
    rig.online, rig.failing = False, True
    rig.run(60, up=False)
    assert "offline" in rig.monitor.health.error
    rig.online = rig.failing = False
    rig.run(4, up=False).run(120)
    [(recipients, subject, body)] = rig.sent
    assert recipients == ["ops@radio.it"] and "this PC was offline" in subject
    assert "16 stream" in body and rig.monitor.health.error == ""


def test_stream_still_down_after_this_pc_returns_is_reported(rig):
    sixteen(rig)
    rig.online, rig.failing = False, True
    rig.run(60, up=False)
    rig.online = rig.failing = False
    dead = rig.workers.pop("http://host3/live")
    rig.run(200)
    assert dead.connected is False
    assert sorted("R3" in s for s in rig.subjects) == [False, True]


def test_short_cut_of_this_pc_sends_nothing(rig):
    sixteen(rig)
    rig.online = False
    rig.run(20, up=False)
    rig.online = True
    assert rig.run(200).sent == []


def test_all_stations_down_while_this_pc_is_online_is_reported_with_a_hint(rig):
    sixteen(rig)
    rig.run(40, up=False)
    assert len(rig.sent) == 16
    assert "on 16 different servers" in rig.sent[-1][2]


def test_one_station_down_has_no_hint(rig):
    sixteen(rig)
    rig.workers.pop("http://host3/live").connected = False
    rig.run(120)
    assert rig.sent and "different servers" not in rig.sent[0][2]


def test_removed_stream_sends_nothing(rig):
    sid = rig.monitor.add("http://a/1", "A")
    rig.run(20, up=False)
    rig.monitor.remove(sid)
    rig.run(60, up=False)
    assert rig.sent == [] and rig.monitor.snapshot(sid) is None


def reload(rig, sid):
    """What loading a preset does: remove every stream, then add the new list."""
    rig.monitor.remove(sid)
    return rig.monitor.add("http://a/1", "A")


def test_reloading_the_preset_during_an_outage_does_not_repeat_the_mail(rig):
    sid = rig.monitor.add("http://a/1", "A")
    rig.run(60).run(60, up=False)
    for _ in range(3):
        sid = reload(rig, sid)
        rig.run(100, up=False)
    assert len(rig.sent) == 1
    rig.run(60)
    assert len(rig.sent) == 2 and "RECOVERED" in rig.subjects[1]


def test_stream_that_returns_while_the_preset_is_reloaded_is_reported_as_recovered(rig):
    sid = rig.monitor.add("http://a/1", "A")
    rig.run(60).run(60, up=False)
    reload(rig, sid)
    rig.run(60)
    assert len(rig.sent) == 2 and "RECOVERED" in rig.subjects[1]


@pytest.mark.parametrize("closed", [False, True])
def test_outage_of_a_stream_removed_for_good_is_forgotten(rig, tmp_path, clock, closed):
    """Otherwise a new outage after adding it again would be taken for the old one."""
    sid = rig.monitor.add("http://a/1", "A")
    rig.run(60).run(60, up=False)
    rig.monitor.remove(sid)
    if closed:
        rig.monitor.stop()
        rig = Rig(tmp_path / "a.db", clock)
    else:
        rig.run(70)
        rig.sent.clear()
    rig.monitor.add("http://a/1", "A")
    rig.run(40, up=False)
    assert len(rig.sent) == 1 and "DOWN" in rig.subjects[0]


def test_removed_outage_is_forgotten_once_the_storage_works_again(rig, monkeypatch):
    sid = rig.monitor.add("http://a/1", "A")
    rig.run(60).run(60, up=False)
    key = rig.monitor._streams[sid].key

    def locked(key):
        raise OSError("database is locked")
    with monkeypatch.context() as broken:
        broken.setattr(rig.store, "forget", locked)
        rig.monitor.remove(sid)
        rig.run(70)
    assert rig.store.open_incident_age(key) is not None
    rig.run(70)
    assert rig.store.open_incident_age(key) is None


def test_locked_database_stops_neither_monitoring_nor_the_window(tmp_path):
    """Another process holding the file blocked both for 10 s per stream, and no alert was confirmed."""
    settings = dataclasses.replace(SETTINGS, alert_confirm_seconds=1)
    store = AlertStore(tmp_path / "a.db")
    monitor = Monitor(settings, store, Notifier(store, smtp_config(settings), lambda *a: Delivery()),
                      worker_factory=FakeWorker, connection=ConnectionCheck(lambda host, port: True))
    ids = [monitor.add(f"http://a/{i}", f"R{i}") for i in range(3)]
    for stream in monitor._streams.values():
        stream.worker.reading = lambda: Reading(False, failed_at=time.monotonic())
    other = sqlite3.connect(store.path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    monitor.start()
    try:
        assert wait_for(lambda: monitor.snapshot(ids[0]).state is State.DOWN, 4)
        time.sleep(1)       # the reports are waiting for the database now
        before = monitor.snapshot(ids[1]).problem_for
        time.sleep(1)
        assert monitor.snapshot(ids[1]).problem_for - before > 0.5
        began = time.monotonic()
        monitor.remove(ids[2])
        monitor.configure(settings)
        assert time.monotonic() - began < 0.5
        other.execute("ROLLBACK")
        assert wait_for(lambda: all(
            other.execute("SELECT 1 FROM incidents WHERE stream_key=?", (stream.key,)).fetchone()
            for stream in monitor._streams.values()), 5)
    finally:
        if other.in_transaction:
            other.execute("ROLLBACK")
        monitor.stop()
        other.close()


def test_short_outage_during_a_storage_failure_is_still_reported(rig, monkeypatch, clock):
    """Down and recovered while nothing could be stored: people must hear about both."""
    rig.monitor.add("http://a/1", "A")
    rig.run(60)

    def locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")
    with monkeypatch.context() as broken:
        for name in ("report_problem", "report_recovery", "open_incident_age"):
            broken.setattr(rig.store, name, locked)
        rig.run(60, up=False)
        assert "locked" in rig.monitor.health.error
        rig.run(60)
    assert rig.sent == []
    rig.run(5)
    [(_, subject, body)] = rig.sent         # both are waiting for the same people: one email
    assert "now recovered" in subject and "Down Duration: 30s" in body and "Problem lasted: 1m 00s" in body
    assert rig.monitor.health.error == ""


def test_password_in_the_address_is_not_mailed(rig):
    rig.monitor.add("http://me:hunter2@a.it/live")     # without a name the address is shown
    rig.run(60)
    rig.workers["http://me:hunter2@a.it/live"].error = "404: http://a.it/live"
    rig.run(40, up=False).run(40)
    text = str(rig.sent)
    assert len(rig.sent) == 2 and "http://a.it/live" in text and "hunter2" not in text


def test_templates_and_durations():
    assert fill_template("{stream_name} {x} {", stream_name="A") == "A {x} {"
    assert [format_duration(s) for s in (5, 65, 3661)] == ["5s", "1m 05s", "1h 01m 01s"]


def test_core_never_imports_qt():
    """A terminal-only front end must be able to use the core."""
    code = ("import sys, pkgutil, importlib; sys.modules['PyQt6'] = sys.modules['pyqtgraph'] = None\n"
            "import loudstream_core as c\n"
            "for m in pkgutil.iter_modules(c.__path__): importlib.import_module('loudstream_core.' + m.name)")
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60,
                   cwd=Path(__file__).parents[1] / "src")


def test_stuck_monitoring_is_noticed(rig):
    rig.run(10)
    assert rig.monitor.is_running
    rig.monitor._clock.now += 30        # no round in this time
    assert not rig.monitor.is_running


# ── threads that die or hang ─────────────────────────────────────────────────
def current(rig):
    [stream] = rig.monitor._streams.values()
    rig.workers = {stream.url: stream.worker}
    return stream.worker


def test_dead_receiver_is_replaced_without_an_alert(rig):
    """It stayed dead before: the stream was reported down until LoudStream was restarted."""
    rig.monitor.add("http://a/1", "A")
    rig.run(3600)
    old = current(rig)
    old.failure = "stopped"
    rig.run(1)
    assert old.stopped and current(rig).replaced == 1
    rig.run(120)
    assert rig.sent == [] and current(rig).replaced == 1


def test_hanging_receiver_is_replaced_only_if_it_stays_so(rig):
    """After the PC was asleep every receiver looks late for a moment."""
    rig.monitor.add("http://a/1", "A")
    rig.run(60)
    current(rig).failure = "hangs"
    rig.run(20)
    current(rig).failure = ""
    rig.run(60)
    assert current(rig).replaced == 0
    current(rig).failure = "hangs"
    rig.run(35)
    assert current(rig).replaced == 1


def test_receiver_that_keeps_dying_is_replaced_ever_more_rarely(rig):
    """A thread that hangs cannot be ended, so replacements must not pile up."""
    rig.monitor.add("http://a/1", "A")
    for _ in range(3600 * 2):
        current(rig).failure = "stopped"
        rig.clock.now += 0.5
        rig.monitor.tick()
    assert 4 <= current(rig).replaced <= 9


def test_removed_stream_is_not_replaced(rig):
    sid = rig.monitor.add("http://a/1", "A")
    rig.run(10)
    [stream] = rig.monitor._streams.values()
    stream.worker.failure = "stopped"
    rig.monitor.remove(sid)
    worker = stream.worker
    rig.monitor._keep_receiving(stream)
    assert stream.worker is worker


def test_unexpected_error_does_not_end_the_monitor_thread(rig, monkeypatch):
    rounds = []

    def broken():
        rounds.append(1)
        raise RuntimeError("bug")
    monkeypatch.setattr("loudstream_core.monitor.TICK_SEC", 0.01)
    monkeypatch.setattr(rig.monitor, "_forget_removed", lambda at_once=False: None if at_once else broken())
    rig.monitor.start()
    try:
        assert wait_for(lambda: len(rounds) > 3, 5)
    finally:
        rig.monitor.stop()


def test_storage_that_does_not_answer_is_shown_and_left_to_the_watchdog(rig, monkeypatch):
    rig.run(1)
    assert rig.monitor.is_running and rig.monitor.health.error == ""
    monkeypatch.setattr(type(rig.monitor._queue), "hangs", True)
    assert not rig.monitor.is_running
    assert "storage" in rig.monitor.health.error


# ── one channel is silent ────────────────────────────────────────────────────
def test_silent_channel_is_reported_once_and_when_it_is_back(rig):
    """The other channel keeps the loudness normal, so nobody was told."""
    sid = rig.monitor.add("http://a/1", "Radio A", "tech@a.it")
    rig.run(60)
    current(rig).dead = "left"
    rig.run(50)
    assert rig.sent == [] and rig.monitor.snapshot(sid).dead_channel == ""
    rig.run(600)
    assert rig.subjects == ["[LoudStream WARNING] One channel is silent: Radio A"]
    assert "left channel" in rig.sent[0][2] and rig.sent[0][0] == ["tech@a.it", "ops@radio.it"]
    assert rig.monitor.snapshot(sid).dead_channel == "left"
    assert rig.monitor.snapshot(sid).state is State.UP
    rig.run(3600)
    assert len(rig.sent) == 2                           # the reminder
    current(rig).dead = ""
    rig.run(120)
    assert rig.subjects[2:] == ["[LoudStream RECOVERY] Both channels are back: Radio A"]
    assert rig.monitor.snapshot(sid).dead_channel == ""


def test_silent_channel_and_outage_are_separate_incidents(rig):
    rig.monitor.add("http://a/1", "A")
    rig.run(60)
    current(rig).dead = "left"
    rig.run(90).run(60, up=False).run(60)
    assert [s.split("]")[0].split()[-1] for s in rig.subjects] == ["WARNING", "ALERT", "RECOVERY"]
    current(rig).dead = ""
    rig.run(60)
    assert "Both channels" in rig.subjects[-1] and len(rig.sent) == 4


def test_silent_channel_is_known_after_a_restart(rig, tmp_path, clock):
    rig.monitor.add("http://a/1", "A")
    current(rig).dead = "right"
    rig.run(120)
    after = Rig(tmp_path / "a.db", clock)
    after.monitor.add("http://a/1", "A")
    current(after).dead = "right"
    after.run(120)
    assert after.sent == []
    current(after).dead = ""
    after.run(60)
    assert len(after.sent) == 1 and "Both channels" in after.subjects[0]


def test_channel_check_can_be_turned_off(tmp_path, clock):
    rig = Rig(tmp_path / "b.db", clock, dataclasses.replace(SETTINGS, channel_alerts_enabled=False))
    sid = rig.monitor.add("http://a/1", "A")
    current(rig).dead = "right"
    rig.run(300)
    assert rig.sent == [] and rig.monitor.snapshot(sid).dead_channel == ""
    rig.monitor.configure(SETTINGS)
    rig.run(5)
    assert len(rig.sent) == 1
    rig.monitor.configure(dataclasses.replace(SETTINGS, channel_alerts_enabled=False))
    current(rig).dead = ""
    rig.run(120)
    assert len(rig.sent) == 1 and rig.store.open_incident_age(stream_key("http://a/1") + "/channel") is None


def test_incident_of_a_channel_ends_with_the_stream(rig):
    sid = rig.monitor.add("http://a/1", "A")
    current(rig).dead = "right"
    rig.run(120)
    rig.monitor.remove(sid)
    rig.workers = {}
    rig.run(120)
    assert rig.store.open_incident_age(stream_key("http://a/1") + "/channel") is None


# ── mail server in the local network ─────────────────────────────────────────
def test_internet_outage_with_a_local_mail_server_blames_no_station(rig):
    """Every station used to get its own alert, because the mail server could be reached."""
    for host in "abc":
        rig.monitor.add(f"http://{host}.it/1", host, f"tech@{host}.it")
    rig.run(60)
    rig.online = LOCAL
    rig.run(300, up=False)
    [(recipients, subject, body)] = rig.sent
    assert recipients == ["ops@radio.it"] and "No stream can be received" in subject
    assert "internet connection" in rig.monitor.health.error and "3 stream" in body
    rig.run(120)
    assert len(rig.sent) == 2 and "this PC was offline" in rig.subjects[1]
    assert rig.monitor.health.error == ""


def test_station_that_stays_down_after_the_outage_is_reported(rig):
    for host in "ab":
        rig.monitor.add(f"http://{host}.it/1", host, f"tech@{host}.it")
    rig.run(60)
    rig.online = LOCAL
    rig.run(120, up=False)
    dead = rig.workers.pop("http://b.it/1")
    for _ in range(300):
        dead.failed_at = rig.clock.now
        rig.run(1)
    assert [s.split(": ")[-1] for s in rig.subjects if "ALERT" in s and "DOWN" in s] == ["b"]


def test_without_global_recipients_the_stations_are_told(tmp_path, clock):
    """Holding alerts back is only safe if somebody else hears about the outage."""
    rig = Rig(tmp_path / "c.db", clock, dataclasses.replace(SETTINGS, global_alert_email=""))
    for host in "ab":
        rig.monitor.add(f"http://{host}.it/1", host, f"tech@{host}.it")
    rig.run(60)
    rig.online = LOCAL
    rig.run(60, up=False)
    assert len(rig.sent) == 2


def test_long_internet_outage_is_repeated_like_any_other(rig, tmp_path, clock):
    for host in "ab":
        rig.monitor.add(f"http://{host}.it/1", host)
    rig.run(60)
    rig.online = LOCAL
    rig.run(3000, up=False)
    assert len(rig.sent) == 1
    rig.run(900, up=False)
    assert len(rig.sent) == 2
    after = Rig(tmp_path / "a.db", clock)       # LoudStream is restarted meanwhile
    after.online = LOCAL
    for host in "ab":
        after.monitor.add(f"http://{host}.it/1", host)
    after.run(120, up=False)
    assert after.sent == []


def test_stations_that_answer_are_blamed_although_all_are_down(rig):
    for host in "ab":
        rig.monitor.add(f"http://{host}.it/1", host)
    rig.run(60)
    rig.online = LOCAL
    for _ in range(120):
        for w in rig.workers.values():
            w.answered_at = rig.clock.now       # "503 Service Unavailable"
        rig.run(1, up=False)
    assert rig.subjects == ["[LoudStream] 2 streams, 2 with problems: a, b"]     # same recipient, one email


def test_log_tells_which_stream_without_a_name_has_a_problem(rig, caplog):
    rig.monitor.add("http://user:pass@a/1?token=abc")
    with caplog.at_level("INFO", "loudstream_core.monitor"):
        rig.run(60)
        current(rig).dead = "left"
        rig.run(90).run(60, up=False)
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Stream ")]
    assert len(lines) == 3          # settled, silent channel, down
    assert all(line.startswith("Stream 'http://a/1?token=***': ") for line in lines)
