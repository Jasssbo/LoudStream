"""Real child processes with a real stream."""

import dataclasses
import os
import signal
import sys

import pytest
from fakes import wait_for

from loudstream_core import receivers
from loudstream_core.alerts import Reading, State
from loudstream_core.monitor import Monitor, smtp_config
from loudstream_core.notifier import Notifier
from loudstream_core.receivers import ReceiverPool, RemoteWorker, Status, _Host
from loudstream_core.settings import Settings
from loudstream_core.store import AlertStore
from loudstream_core.stream_worker import DisplayData

SETTINGS = Settings(alert_confirm_seconds=10, smtp_pass="secret")


@pytest.fixture
def make_monitor(tmp_path):
    made = []

    def make(pool):
        store = AlertStore(tmp_path / "alerts.db")
        monitor = Monitor(SETTINGS, store, Notifier(store, smtp_config(SETTINGS)), worker_factory=pool.worker)
        monitor.start()
        made.append(monitor)
        return monitor
    yield make
    for monitor in made:
        monitor.stop()


def kill(pid):
    os.kill(pid, signal.SIGTERM if sys.platform == "win32" else signal.SIGKILL)


def is_up(monitor, number):
    snapshot = monitor.snapshot(number)
    return snapshot.ever_connected and snapshot.problem is None and snapshot.state is not State.DOWN


def test_streams_are_shared_out_and_only_shown_ones_are_drawn(make_monitor, station):
    pool = ReceiverPool(per_process=2)
    monitor = make_monitor(pool)
    ids = [monitor.add(f"{station.url}?{i}", str(i)) for i in range(3)]
    monitor.show({ids[0]})
    assert len(pool.processes) == 2
    assert wait_for(lambda: all(is_up(monitor, i) for i in ids), 30)
    assert monitor.snapshot(ids[2]).levels.short_term_lufs > -30

    shown, hidden = DisplayData.empty(), DisplayData.empty()
    assert wait_for(lambda: monitor.copy_display(ids[0], shown) and shown.waveform.any())
    assert not monitor.copy_display(ids[1], hidden)
    monitor.show({ids[1]})
    assert wait_for(lambda: monitor.copy_display(ids[1], hidden) and hidden.waveform.any())
    assert pool.used()[0].memory_mb > 20

    monitor.remove(ids[2])
    assert wait_for(lambda: len(pool.processes) == 1)
    station.mode = "silence"
    assert wait_for(lambda: monitor.snapshot(ids[0]).state is State.DOWN, 30)


def test_removed_stream_is_no_longer_received(make_monitor, station):
    """Its process goes on with the other streams."""
    monitor = make_monitor(ReceiverPool())
    ids = [monitor.add(f"{station.url}?{i}") for i in range(2)]
    assert wait_for(lambda: station.listeners == 2, 30)
    monitor.remove(ids[0])
    assert wait_for(lambda: station.listeners == 1)
    assert wait_for(lambda: is_up(monitor, ids[1]))


def test_process_that_cannot_be_started_is_tried_again(make_monitor, station, monkeypatch):
    """E.g. without free memory. The streams used to be given up, and the rest of the list with them."""
    def fail(*args):
        raise OSError("not enough memory")
    monitor = make_monitor(ReceiverPool())
    with monkeypatch.context() as m:
        m.setattr(receivers, "_Host", fail)
        number = monitor.add(station.url)
        worker = monitor._streams[number].worker
        assert worker.failure and "not enough memory" in worker.error
    assert wait_for(lambda: is_up(monitor, number), 30)


def test_crashed_process_is_replaced_without_an_outage(make_monitor, station):
    pool = ReceiverPool(per_process=8)
    monitor = make_monitor(pool)
    ids = [monitor.add(f"{station.url}?{i}", str(i)) for i in range(4)]
    assert wait_for(lambda: all(is_up(monitor, i) for i in ids), 30)
    [old] = pool.processes
    heard = station.connections
    kill(old)
    assert wait_for(lambda: station.connections == heard + 4, 20)
    assert wait_for(lambda: all(is_up(monitor, i) for i in ids), 10)
    assert old not in pool.processes
    assert len(pool.processes) == 2     # limit 2: a stream that crashes them is separated from the others


@pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot stop a process without ending it")
def test_frozen_process_is_ended(make_monitor, station, monkeypatch):
    monkeypatch.setattr("loudstream_core.receivers._SILENT_SEC", 1.0)
    pool = ReceiverPool()
    monitor = make_monitor(pool)
    number = monitor.add(station.url)
    assert wait_for(lambda: is_up(monitor, number), 30)
    [old] = pool.processes
    os.kill(old, signal.SIGSTOP)
    assert wait_for(lambda: pool.processes and old not in pool.processes, 20)
    assert wait_for(lambda: station.connections == 2, 20)


def test_pause_of_the_pc_is_no_failure(clock, monkeypatch):
    class Thread:
        def is_alive(self): return True
    host = object.__new__(_Host)
    host._thread, host._clock, host._late_since = Thread(), clock, None
    host._began = host._heard_at = clock()
    host.process = type("P", (), {"kill": lambda self: None})()
    clock.now += 3600
    assert not host.failed      # the first look after waking up
    host._heard_at = clock()
    clock.now += 5
    assert not host.failed and host._late_since is None
    clock.now += 10
    assert not host.failed
    clock.now += 10
    assert host.failed


def test_children_end_with_their_parent(station, tmp_path):
    import subprocess
    code = ("import sys, time\n"
            "from loudstream_core.receivers import ReceiverPool\n"
            "from loudstream_core.settings import Settings\n"
            "if __name__ == '__main__':\n"
            "    pool = ReceiverPool(); w = pool.worker(sys.argv[1], Settings()); w.start()\n"
            "    while not w.reading().connected: time.sleep(.1)\n"
            "    print(pool.processes[0], flush=True); time.sleep(60)\n")
    script = tmp_path / "parent.py"
    script.write_text(code)
    src = os.path.join(os.path.dirname(__file__), "..", "src")
    parent = subprocess.Popen([sys.executable, str(script), station.url], stdout=subprocess.PIPE, text=True,
                              env={**os.environ, "PYTHONPATH": src})
    child = int(parent.stdout.readline())
    parent.kill()
    parent.wait(10)

    def gone():
        if sys.platform == "win32":
            command = ["tasklist", "/FI", f"PID eq {child}"]
            return str(child) not in subprocess.run(command, capture_output=True, text=True).stdout
        try:
            return open(f"/proc/{child}/stat").read().rsplit(")", 1)[1].split()[0] == "Z"
        except OSError:
            return True
    assert wait_for(gone, 10)


def test_child_never_gets_the_password():
    worker = RemoteWorker(ReceiverPool(), "http://x.test/", SETTINGS)
    assert worker.settings.smtp_pass == ""
    worker.settings = dataclasses.replace(SETTINGS, silence_threshold_lufs=-50.0)
    assert worker.settings.smtp_pass == "" and worker.settings.silence_threshold_lufs == -50.0


def test_replacement_knows_what_was_received():
    worker = RemoteWorker(ReceiverPool(), "http://x.test/", SETTINGS)
    worker._status = Status(Reading(True, 5.0, 3.0, 40.0, 2.0, "left", 9.0))
    assert worker.replacement().reading() == Reading(False, 5.0, 0.0, 40.0, 2.0, "left", 9.0)
