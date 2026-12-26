"""Service and windows over the real connection, with a stand-in for the monitor."""

import json
import threading
import time
from multiprocessing.connection import Client, Pipe

import pytest
from fakes import wait_for

from loudstream_core import client as client_module
from loudstream_core.alerts import State
from loudstream_core.client import ServiceClient
from loudstream_core.heartbeat import Heartbeat, login_session
from loudstream_core.monitor import StreamSnapshot
from loudstream_core.notifier import MailHealth
from loudstream_core.presets import MAX_STREAMS, PresetStream
from loudstream_core.service import FILE_NAME, HOST, Request, Service, admit, introduce
from loudstream_core.settings import Settings
from loudstream_core.stream_worker import DisplayData, Levels


class FakeMonitor:
    health = MailHealth("", 0)

    def __init__(self):
        self.streams, self.shown, self.settings, self.count = {}, frozenset(), None, 0

    def add(self, url, name, email, delay):
        self.count += 1
        self.streams[self.count] = [url, name]
        return self.count

    def remove(self, number): del self.streams[number]
    def rename(self, number, name): self.streams[number][1] = name
    def configure(self, settings): self.settings = settings
    def show(self, ids): self.shown = ids

    def snapshot(self, number):
        return StreamSnapshot(State.UP, None, 0.0, True, Levels(-20.0, 0.5), "")

    def copy_display(self, number, into):
        into.waveform[0, 0] += number
        into.version += 1
        return True


A, B = PresetStream("A", "http://x/a"), PresetStream("B", "http://x/b")


@pytest.fixture
def service(tmp_path):
    service = Service(FakeMonitor(), Settings(), ["a bad row"])
    service.open(tmp_path)
    yield service
    service.close()


@pytest.fixture
def connect(tmp_path):
    clients = []

    def connect(start=lambda again: pytest.fail("there is a service")):
        clients.append(ServiceClient(tmp_path, start))
        clients[-1].open()
        return clients[-1]
    yield connect
    for client in clients:
        client.close(stop_service=False)


def names(client):
    return [s.name for s in client.streams.values()]


def test_what_one_window_does_reaches_the_other(service, connect):
    one, two = connect(), connect()
    one.add([A, B, A, PresetStream("bad", "ftp://x")], "mine")
    assert wait_for(lambda: names(two) == ["A", "B"] and two.preset == "mine")
    two.rename(1, "New")
    assert wait_for(lambda: names(one) == ["New", "B"] and service._monitor.streams[1][1] == "New")
    one.remove(1)
    assert wait_for(lambda: names(two) == ["B"])
    two.replace([A], "")
    assert wait_for(lambda: names(one) == ["A"] and one.preset == "" and one.snapshot(3))
    one.configure(Settings(refresh_ms=50))
    assert wait_for(lambda: two.settings.refresh_ms == 50 == service._monitor.settings.refresh_ms)
    assert one.windows == 2
    assert (one.problems + two.problems) == ["a bad row"]       # told once


def test_limit(service):
    service.add([PresetStream(str(i), f"http://x/{i}") for i in range(MAX_STREAMS + 5)])
    assert len(service.streams) == MAX_STREAMS


def test_curves_are_sent_only_where_they_are_shown(service, connect):
    one, two, into = connect(), connect(), DisplayData.empty()
    service.add([A, B])
    one.show({1})
    two.show({2})
    assert wait_for(lambda: service._monitor.shown == {1, 2})
    assert wait_for(lambda: one.copy_display(1, into) and into.waveform[0, 0] > 0)
    assert not one.copy_display(2, into)
    two.close(stop_service=False)
    assert wait_for(lambda: service._monitor.shown == {1} and one.windows == 1)
    assert not service.stopped_by_user.is_set()
    one.close(stop_service=True)
    assert service.stopped_by_user.is_set()


def test_nobody_gets_in_without_the_key(service, tmp_path):
    entry = json.loads((tmp_path / FILE_NAME).read_text())
    assert (tmp_path / FILE_NAME).stat().st_mode & 0o077 == 0 or __import__("os").name == "nt"
    service.add([A])
    with Client((HOST, entry["port"])) as stranger:
        stranger.recv_bytes()
        stranger.send_bytes(b"x" * 64)
        with pytest.raises((EOFError, OSError)):
            stranger.recv_bytes()
    with Client((HOST, entry["port"])) as stranger, pytest.raises((EOFError, OSError)):
        stranger.send(Request([("stop",)]))     # not even unpickled
        while True:
            stranger.recv_bytes()
    assert not service.stopped_by_user.is_set() and service.windows == 0


@pytest.mark.parametrize("same", [True, False])
def test_both_sides_prove_the_key(same):
    ours, theirs = Pipe()
    result = []
    key = b"k" * 32
    thread = threading.Thread(target=lambda: result.append(admit(ours, key)) or ours.close())
    thread.start()
    if same:
        assert introduce(theirs, key)
    else:
        with pytest.raises(EOFError):
            introduce(theirs, b"other")
    thread.join(5)
    assert result == [same]


def test_a_failing_command_does_not_end_the_connection(service, connect):
    one = connect()
    one._send("configure")
    one._send("_accept")
    one.add([A])
    assert wait_for(lambda: names(one) == ["A"]) and one.windows == 1


def test_service_that_was_replaced_is_found_again(service, connect, tmp_path):
    (tmp_path / FILE_NAME).write_text("damaged")
    service.keep_running()
    one = connect()
    assert wait_for(lambda: one.connected)
    service._thread = threading.Thread()        # died
    service.keep_running()
    assert service._thread.is_alive()


# ── starting the service ─────────────────────────────────────────────────────
class Process:
    returncode = None
    killed = False

    def poll(self): return self.returncode

    def kill(self): self.killed, self.returncode = True, -9

    def wait(self, timeout): pass


@pytest.fixture
def starter(tmp_path, clock):
    started = []

    def start(again):
        started.append(again)
        return Process()
    client = ServiceClient(tmp_path, start, clock)
    return client, started


def test_a_crashing_service_is_started_less_and_less_often(starter, clock):
    client, started = starter
    for _ in range(600):
        client._provide_service()
        client._process.returncode = 1
        clock.now += 1
    assert 10 <= len(started) <= 16 and "could not be started" in client.health.error


def test_a_service_that_hangs_is_replaced(starter, clock):
    client, started = starter
    client._provide_service()
    first = client._process
    clock.now += 50
    client._provide_service()
    assert not first.killed
    clock.now += 15
    client._provide_service()
    assert first.killed and len(started) == 2


def test_service_started_by_the_watchdog_is_waited_for(starter, clock, tmp_path):
    client, started = starter
    Heartbeat(tmp_path, lambda: True, login_session()).beat()
    client._provide_service()
    assert started == []
    clock.now += 61
    client._provide_service()
    assert started == [True]        # with its streams


def test_monitoring_that_was_stopped_is_not_started_by_an_open_window(starter, tmp_path):
    client, started = starter
    client.was_connected = True
    Heartbeat(tmp_path, lambda: True, login_session()).stop(closed_by_user=True)
    client._provide_service()
    assert started == [] and "stopped" in client.health.error


def test_window_knows_whether_it_began_the_monitoring(starter, clock, tmp_path):
    client, started = starter
    client._provide_service()
    assert started == [False] and client.began_monitoring


def test_taking_over_is_not_beginning(starter, clock, tmp_path):
    client, started = starter
    Heartbeat(tmp_path, lambda: True, login_session()).beat()
    clock.now += 61
    client._provide_service()
    assert started == [True] and not client.began_monitoring


def test_first_start_ignores_that_loudstream_was_closed_before(starter, tmp_path):
    client, started = starter
    Heartbeat(tmp_path, lambda: True, login_session()).stop(closed_by_user=True)
    client._provide_service()
    assert started == [False]


@pytest.mark.parametrize("version, replaced", [("1.0.0", True), ("99.0.0", False)])
def test_service_of_another_version(service, starter, monkeypatch, version, replaced):
    """After an update the old one may still run; a newer one is never replaced."""
    monkeypatch.setattr("loudstream_core.service.__version__", version)
    client, started = starter
    client.open()
    assert wait_for(lambda: started == [True] if replaced else version in client.health.error)
    time.sleep(0.6)
    assert bool(started) == replaced
    client.close(stop_service=False)
    assert client_module.__version__ != version
