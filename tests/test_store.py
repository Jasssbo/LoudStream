import multiprocessing
import sqlite3
import stat
import sys

import pytest

from loudstream_core.store import AlertStore, NewMail

MAIL = NewMail("Radio", "a@x.it", "subject", "body")


@pytest.fixture
def path(tmp_path):
    return tmp_path / "alerts.db"


def test_same_problem_is_reported_once_across_instances(path, clock):
    a, b = AlertStore(path, clock), AlertStore(path, clock)
    assert a.report_problem("k", "down", 3600, MAIL)
    assert not b.report_problem("k", "down", 3600, MAIL)
    assert a.report_recovery("k", MAIL)
    assert not b.report_recovery("k", MAIL)


def test_reminder_is_never_suppressed_by_timing_jitter(path, clock):
    """~28% of reminders used to suppress themselves."""
    a, b = AlertStore(path, clock), AlertStore(path, clock)
    a.report_problem("k", "down", 300, MAIL)
    for _ in range(20):
        clock.now += 299.9
        assert a.report_problem("k", "down", 300, MAIL)
        clock.now += 0.1
        assert not b.report_problem("k", "down", 300, MAIL)


def test_restart_during_outage_does_not_repeat_but_still_recovers(path, clock):
    AlertStore(path, clock).report_problem("k", "down", 3600, MAIL, down_for=30)
    clock.now += 120
    after = AlertStore(path, clock)
    assert not after.report_problem("k", "down", 3600, MAIL)
    assert after.open_incident_age("k") == pytest.approx(150)
    assert after.report_recovery("k", MAIL)
    assert after.pending() == 2


def test_down_after_unstable_is_news(path, clock):
    s = AlertStore(path, clock)
    assert s.report_problem("k", "unstable", 3600, MAIL)
    assert s.report_problem("k", "down", 3600, MAIL)


def test_claimed_mail_is_invisible_to_others_until_the_lease_ends(path, clock):
    a, b = AlertStore(path, clock), AlertStore(path, clock)
    a.report_problem("k", "down", 3600, MAIL)
    clock.now += 3
    assert len(a.claim_due()) == 1
    assert b.claim_due() == []
    clock.now += 301  # instance a crashed while sending
    assert len(b.claim_due()) == 1


def test_clock_set_back_does_not_block_mail(path, clock):
    s = AlertStore(path, clock)
    s.report_problem("k", "down", 3600, MAIL)
    clock.now -= 86400
    s.claim_due()
    clock.now += 3
    assert len(s.claim_due()) == 1


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_file_is_private(path):
    """It holds recipients and the text of the emails."""
    AlertStore(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_damaged_database_is_kept_and_replaced(path):
    path.write_bytes(b"this is not a database at all" * 100)
    assert AlertStore(path).pending() == 0
    assert len(list(path.parent.glob("*.bak"))) == 1


def test_locked_database_is_not_mistaken_for_a_damaged_one(path, monkeypatch):
    AlertStore(path).report_problem("k", "down", 3600, MAIL)
    real, holder = sqlite3.connect, sqlite3.connect(path, isolation_level=None)
    holder.execute("BEGIN EXCLUSIVE")
    monkeypatch.setattr(sqlite3, "connect", lambda p, **k: real(p, **{**k, "timeout": 0.05}))
    with pytest.raises(sqlite3.OperationalError):
        AlertStore(path)
    holder.close()
    assert AlertStore(path).pending() == 1


def _report(path, start, results):
    store = AlertStore(path)
    start.wait()
    results.put(sum(store.report_problem(f"k{i}", "down", 3600, MAIL) for i in range(20)))


def test_real_processes_racing_queue_each_alert_once(path):
    ctx = multiprocessing.get_context("spawn")
    start, results = ctx.Event(), ctx.Queue()
    workers = [ctx.Process(target=_report, args=(path, start, results)) for _ in range(3)]
    for w in workers:
        w.start()
    start.set()
    counts = [results.get(timeout=30) for _ in workers]
    for w in workers:
        w.join(10)
    assert sum(counts) == 20
    assert AlertStore(path).pending() == 20


class FullDisk:
    """Lets sqlite fail like a full disk for every write to the file."""

    def __init__(self, monkeypatch):
        self.full, real = True, sqlite3.connect

        def connect(target, *args, **kwargs):
            db = real(target, *args, **kwargs)
            if self.full and target != ":memory:":
                db.execute("PRAGMA query_only = ON")    # fails with the same error class
            return db
        monkeypatch.setattr(sqlite3, "connect", connect)


def test_full_disk_does_not_stop_alerts(path, clock, monkeypatch):
    """No email at all was sent when the database could not be written."""
    store = AlertStore(path, clock)
    store.report_problem("old", "down", 3600, MAIL)
    disk = FullDisk(monkeypatch)
    assert store.report_problem("new", "down", 3600, MAIL)
    assert "not usable" in store.problem
    clock.now += 5
    claimed = store.claim_due()
    assert {m.stream_key for m in claimed} == {"old", "new"}
    store.delivered(claimed)
    assert store.pending() == 0

    disk.full = False
    store._disk_retry_at = 0
    assert store.report_problem("later", "down", 3600, MAIL) and store.problem == ""
    after = AlertStore(path, clock)     # a restart knows what happened meanwhile
    assert after.pending() == 1 and not after.report_problem("new", "down", 3600, MAIL)
