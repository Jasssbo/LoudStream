import os
import time

from fakes import wait_for

from loudstream_core.heartbeat import FILE_NAME, Heartbeat, login_session, read_beat


def test_beats_while_monitoring_runs(tmp_path):
    alive = [True]
    heart = Heartbeat(tmp_path, lambda: alive[0], "s1", every_sec=0.02)
    heart.start()
    assert wait_for(lambda: read_beat(tmp_path))
    first = read_beat(tmp_path)
    assert (first.pid, first.session, first.closed) == (os.getpid(), "s1", False)
    assert wait_for(lambda: read_beat(tmp_path).changed > first.changed)
    alive[0] = False        # the window is open, but nothing is monitored
    time.sleep(0.1)
    stuck = read_beat(tmp_path)
    time.sleep(0.2)
    assert read_beat(tmp_path) == stuck
    heart.stop(closed_by_user=False)
    assert not read_beat(tmp_path).closed


def test_closing_is_recorded(tmp_path):
    heart = Heartbeat(tmp_path, lambda: True, "s1")
    heart.beat()
    heart.stop(closed_by_user=True)
    assert read_beat(tmp_path).closed
    Heartbeat(tmp_path, lambda: True, "s1").beat()
    assert not read_beat(tmp_path).closed


def test_full_disk_does_not_look_like_a_stopped_program(tmp_path, monkeypatch):
    Heartbeat(tmp_path, lambda: True, "s1").beat()
    os.utime(tmp_path / FILE_NAME, (1, 1))
    monkeypatch.setattr("loudstream_core.heartbeat.write_atomic",
                        lambda *a: (_ for _ in ()).throw(OSError("No space left on device")))
    Heartbeat(tmp_path, lambda: True, "s2").beat()
    assert read_beat(tmp_path).changed > 1


def test_deleted_file_is_written_again(tmp_path):
    """Otherwise the watchdog would start a second LoudStream."""
    heart = Heartbeat(tmp_path, lambda: True, "s1")
    heart.beat()
    (tmp_path / FILE_NAME).unlink()
    heart.beat()
    heart.beat()
    assert read_beat(tmp_path).pid == os.getpid()


def test_damaged_or_missing_file(tmp_path):
    assert read_beat(tmp_path) is None
    (tmp_path / FILE_NAME).write_text("[")
    assert read_beat(tmp_path).pid == 0


def test_login_session_is_stable():
    assert login_session() and login_session() == login_session()
