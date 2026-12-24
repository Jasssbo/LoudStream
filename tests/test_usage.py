import os
import threading

import pytest

from loudstream_core import usage
from loudstream_core.usage import Row, UsageLog, main, measure, read_rows, summarise


def rows(hours, memory=lambda h: 200, threads=lambda h: 30, pid=1, start=0.0, streams=16):
    return [Row("2027-01-01 00:00:00", pid, start * 60 + m, memory(m / 60), threads(m / 60), 400, 9, streams,
                streams, 0, 1) for m in range(0, int(hours * 60) + 1, 10)]


def test_measures_this_process():
    before = measure()
    assert 5 < before.memory_mb < 5000 and before.handles > 0
    block = bytearray(os.urandom(1_000_000) * 60)
    stop = threading.Event()
    thread = threading.Thread(target=stop.wait)
    thread.start()
    after = measure()
    stop.set()
    thread.join()
    assert after.memory_mb - before.memory_mb > 40 and after.threads == before.threads + 1
    del block


def test_rows_are_written_and_read_again(tmp_path):
    now = [100.0]
    log = UsageLog(tmp_path / "logs" / "usage.csv", clock=lambda: now[0], wall=lambda: 0.0)
    log.write(16, 15, 2, False)
    now[0] += 600
    log.write(16, 16, 0, True)
    first, second = read_rows(log.path)[0]
    assert (first.pid, first.uptime_min, first.streams, first.streams_ok) == (os.getpid(), 0, 16, 15)
    assert (first.mails_waiting, first.email_ok, second.uptime_min, second.email_ok) == (2, 0, 10, 1)
    assert log.path.read_text().splitlines()[0] == "sep=;"      # Excel then opens it in any language


def test_damaged_rows_are_counted(tmp_path):
    log = UsageLog(tmp_path / "usage.csv")
    log.write(1, 1, 0, True)
    with open(log.path, "a") as f:
        f.write("2027-01-01 00:00:00;12;3\n")       # the PC was switched off meanwhile
    log.write(1, 1, 0, True)
    good, damaged = read_rows(log.path)
    assert len(good) == 2 and damaged == 1


def test_file_does_not_grow_for_ever(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "_MAX_BYTES", 2000)
    log = UsageLog(tmp_path / "usage.csv")
    for _ in range(200):
        log.write(1, 1, 0, True)
    assert sum(f.stat().st_size for f in tmp_path.iterdir()) < 4500
    assert read_rows(log.path)[1] == 0


def test_full_disk_is_harmless(tmp_path):
    (tmp_path / "file").write_text("")
    UsageLog(tmp_path / "file" / "usage.csv").write(1, 1, 0, True)


def test_a_steady_week_is_fine():
    text, ok = summarise(rows(168, memory=lambda h: 200 + 40 * min(h, 1) + (h % 5)))
    assert ok and "168 h" in text


@pytest.mark.parametrize("data, word", [
    (rows(168, memory=lambda h: 200 + h / 2), "memory"),
    (rows(168, threads=lambda h: 30 + int(h / 10)), "threads"),
    (rows(80) + rows(80, start=90), "no rows"),             # the window hung, or the PC slept
    (rows(80) + rows(88, pid=2), "restart"),
    (rows(10), "too short"), ([], "too short")])
def test_problems_are_named(data, word):
    text, ok = summarise(data)
    assert not ok and word in text


def test_streams_added_by_the_user_are_not_a_leak():
    assert summarise(rows(40, memory=lambda h: 90, streams=2) +
                     rows(120, memory=lambda h: 220, start=40.2))[1]


def test_command(tmp_path, capsys):
    log = UsageLog(tmp_path / "usage.csv")
    log.write(1, 1, 0, True)
    assert main([str(log.path)]) == 1 and "too short" in capsys.readouterr().out
