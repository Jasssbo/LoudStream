import contextlib
import socket
import types

import pytest

from loudstream_core.connectivity import LOCAL, ConnectionCheck, are_independent, probe

WITNESS = ("mail.x.it", 465)


class Rig:
    def __init__(self, online=True):
        self.online, self.now, self.probes, self.ended = online, 0.0, [], []
        self.check = ConnectionCheck(self._probe, run=lambda work: work())

    def _probe(self, host, port):
        self.probes.append(self.now)
        return self.online

    def run(self, seconds, missing=True, witness=WITNESS, answered=None, independent=False):
        for _ in range(int(seconds * 4)):
            self.now += 0.25
            if (since := self.check.update(
                    missing, witness, self.now, answered, independent)) is not None:
                self.ended.append((since, self.now))
        return self


def test_nothing_reachable_means_offline_until_the_witness_answers():
    rig = Rig(online=False).run(20)
    assert rig.check.offline_since is not None and rig.check.offline_since < 1
    assert rig.check.blames_this_pc(rig.now, 30)
    rig.online = True
    rig.run(10)
    [(since, end)] = rig.ended
    assert since < 1 and 20 < end < 27
    assert rig.check.blames_this_pc(end + 29, 30) and not rig.check.blames_this_pc(end + 31, 30)


def test_returning_audio_also_ends_it():
    rig = Rig(online=False).run(20)
    assert len(rig.run(1, missing=False).ended) == 1


def test_stations_are_blamed_while_the_witness_answers():
    rig = Rig().run(60)
    assert rig.check.offline_since is None and not rig.check.blames_this_pc(rig.now, 30)


def test_a_long_outage_does_not_flood_the_mail_server():
    assert len(Rig().run(86400).probes) < 300


def test_no_probe_without_a_reason():
    assert Rig().run(100, missing=False).run(4).probes == []
    assert Rig().run(100, witness=None).probes == []


def test_failing_or_hanging_probe_never_blames_this_pc():
    def broken(host, port):
        raise RuntimeError
    for run in (lambda work: work(), lambda work: None):
        check = ConnectionCheck(broken, run)
        for i in range(400):
            check.update(True, WITNESS, i / 4)
        assert check.offline_since is None


def test_real_probe():
    with socket.create_server(("127.0.0.1", 0)) as listening:
        port = listening.getsockname()[1]
        assert probe("127.0.0.1", port) == LOCAL
    assert probe("127.0.0.1", port) is False


@pytest.mark.parametrize("address, answer", [("93.184.216.34", True), ("192.168.1.5", LOCAL)])
def test_probe_tells_a_server_outside_from_a_local_one(monkeypatch, address, answer):
    """If a server outside did not count, this PC would look offline and real alerts would be held back."""
    connection = contextlib.nullcontext(types.SimpleNamespace(getpeername=lambda: (address, 465)))
    monkeypatch.setattr(socket, "create_connection", lambda *args, **options: connection)
    assert probe("mail.x.it", 465) == answer


def test_local_mail_server_does_not_prove_that_the_internet_works():
    rig = Rig(online=LOCAL).run(20, independent=True)
    assert rig.check.offline_since is not None and rig.check.mail_works
    rig.run(600, independent=True)
    assert rig.ended == []              # only a stream can show that the connection is back
    rig.run(1, missing=False)
    assert len(rig.ended) == 1


def test_local_mail_server_and_streams_of_one_server_blame_the_station():
    assert Rig(online=LOCAL).run(60, independent=False).check.offline_since is None


@pytest.mark.parametrize("online", [False, LOCAL])
def test_an_answer_of_a_station_proves_that_this_pc_is_online(online):
    rig = Rig(online=online).run(60, independent=True, answered=3.0)     # e.g. "404 Not Found"
    assert rig.check.offline_since is None
    rig = Rig(online=online).run(1, missing=False).run(60, independent=True, answered=0.5)
    assert rig.check.offline_since is not None      # that answer came before the outage


@pytest.mark.parametrize("urls, expected", [
    (["http://a.it/1", "http://b.it/1"], True),
    (["http://a.it/1", "http://a.it/2"], False),            # one server
    (["http://a.it/1", "http://192.168.1.5/1"], False),     # the local one would still work
    (["http://a.it/1", "http://encoder/1"], False), (["http://a.it/1", "http://studio.local/1"], False),
    (["http://1.2.3.4/1", "http://[2a00::1]/1"], True), ([], False)])
def test_independent_streams(urls, expected):
    assert are_independent(urls) == expected
