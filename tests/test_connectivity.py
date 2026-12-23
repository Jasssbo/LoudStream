import socket

from loudstream_core.connectivity import ConnectionCheck, can_connect

WITNESS = ("mail.x.it", 465)


class Rig:
    def __init__(self, online=True):
        self.online, self.now, self.probes, self.ended = online, 0.0, [], []
        self.check = ConnectionCheck(self._probe, run=lambda work: work())

    def _probe(self, host, port):
        self.probes.append(self.now)
        return self.online

    def run(self, seconds, missing=True, witness=WITNESS):
        for _ in range(int(seconds * 4)):
            self.now += 0.25
            if (since := self.check.update(missing, witness, self.now)) is not None:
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
        assert can_connect("127.0.0.1", port)
    assert not can_connect("127.0.0.1", port)
