import dataclasses

import pytest

from loudstream_core.alerts import AlertPolicy, EventKind, Problem, Reading, State, StreamAlertState

TICK = 0.25


class Sim:
    """Drives the state machine with a scripted stream; no real time passes."""

    def __init__(self, healthy=True, **policy):
        self.now = 1000.0
        self.last_audio = None
        self.state = StreamAlertState(self.now, dataclasses.replace(AlertPolicy(), **policy))
        self.events = []
        self.origin = self.now
        if healthy:
            self.audio(60)
            assert self.state.state is State.UP
            self.events.clear()
        self.origin = self.now

    def _step(self, seconds, connected, fresh, lufs):
        for _ in range(round(seconds / TICK)):
            self.now += TICK
            if fresh:
                self.last_audio = self.now
            reading = Reading(connected, self.last_audio, lufs)
            self.events += [(self.now - self.origin, e) for e in self.state.update(reading, self.now)]
        return self

    def audio(self, s): return self._step(s, True, True, -18.0)
    def silence(self, s): return self._step(s, True, True, -70.0)
    def stall(self, s): return self._step(s, True, False, -18.0)
    def offline(self, s): return self._step(s, False, False, -18.0)

    @property
    def kinds(self): return [e.kind for _, e in self.events]


@pytest.mark.parametrize("problem,expected", [
    ("offline", Problem.DISCONNECTED), ("stall", Problem.STALLED), ("silence", Problem.SILENCE)])
def test_down_is_reported_once_after_30_seconds(problem, expected):
    sim = Sim()
    getattr(sim, problem)(300)
    [(at, event)] = sim.events
    assert event.kind is EventKind.DOWN
    assert event.problem is expected
    assert at == pytest.approx(30, abs=1)


@pytest.mark.parametrize("problem", ["offline", "stall", "silence"])
def test_29_seconds_is_not_reported_and_31_is(problem):
    short, long = Sim(), Sim()
    getattr(short, problem)(29)
    getattr(long, problem)(31)
    assert short.audio(120).kinds == [EventKind.SETTLED]
    assert long.kinds == [EventKind.DOWN]


def test_recovery_needs_30_stable_seconds_and_reports_total_duration():
    sim = Sim().offline(100).audio(29)
    assert sim.kinds == [EventKind.DOWN]
    sim.audio(2)
    assert sim.kinds == [EventKind.DOWN, EventKind.RECOVERED]
    assert sim.events[-1][1].duration_sec == pytest.approx(100, abs=1)
    assert sim.state.state is State.UP


def test_flapping_sends_one_unstable_then_one_recovery():
    sim = Sim()
    for _ in range(60):
        sim.offline(5).audio(5)
    assert sim.kinds == [EventKind.UNSTABLE]
    sim.audio(40)
    assert sim.kinds == [EventKind.UNSTABLE, EventKind.RECOVERED]


def test_unstable_then_down_for_good():
    sim = Sim()
    for _ in range(4):
        sim.offline(5).audio(5)
    sim.offline(60)
    assert sim.kinds == [EventKind.UNSTABLE, EventKind.DOWN]


def test_one_or_two_glitches_are_not_reported():
    assert Sim().offline(5).audio(5).offline(5).audio(120).kinds == [EventKind.SETTLED]


def test_drops_separated_by_stable_audio_do_not_add_up():
    sim = Sim()
    for _ in range(10):
        sim.offline(20).audio(100)
    assert set(sim.kinds) == {EventKind.SETTLED}


@pytest.mark.parametrize("beep", [0.25, 0.5, 1.0, 3.0])
def test_beep_does_not_end_a_silence_outage(beep):
    """0.2 s of sound used to count as a full recovery."""
    sim = Sim()
    for _ in range(12):
        sim.silence(50).audio(beep)
    assert sim.kinds == [EventKind.DOWN]


def test_frequent_beeps_in_dead_air_are_still_noticed():
    sim = Sim()
    for _ in range(20):
        sim.silence(20).audio(0.5)
    assert sim.kinds == [EventKind.UNSTABLE]


def test_speech_pauses_are_never_a_problem():
    sim = Sim()
    for _ in range(200):
        sim.silence(4).audio(3)
    assert sim.kinds == []
    assert sim.state.state is State.UP


def test_chunked_delivery_is_not_a_stall():
    """HLS-style sources deliver several seconds at once."""
    sim = Sim()
    for _ in range(60):
        sim.stall(6).audio(0.5)
    assert sim.kinds == []


def test_silence_starting_just_before_confirmation_is_not_a_recovery():
    sim = Sim().offline(60).audio(28).silence(60)
    assert sim.kinds == [EventKind.DOWN]


def test_connected_but_silent_from_the_start_names_silence():
    """Used to be emailed as 'Stream Disconnected'."""
    sim = Sim(healthy=False).offline(4).silence(60)
    [(_, event)] = sim.events
    assert (event.kind, event.problem) == (EventKind.DOWN, Problem.SILENCE)


def test_never_connected_is_reported():
    assert Sim(healthy=False).offline(31).kinds == [EventKind.DOWN]


def test_normal_start_reports_nothing_to_people():
    assert Sim(healthy=False).offline(3).audio(60).kinds == [EventKind.SETTLED]


def test_reminders_follow_the_cooldown_exactly():
    sim = Sim(reminder_sec=300).offline(1000)
    assert sim.kinds == [EventKind.DOWN] + [EventKind.REMINDER] * 3
    assert [round(at) for at, _ in sim.events] == [30, 330, 630, 930]


def test_sleep_of_the_monitoring_pc_is_not_an_outage():
    sim = Sim()
    sim.now += 3600
    sim.audio(60)
    assert sim.kinds == []
    sim.now += 3600
    sim.stall(8).audio(60)
    assert sim.kinds == []


def test_nan_loudness_counts_as_silence():
    sim = Sim()
    sim._step(60, True, True, float("nan"))
    assert sim.kinds == [EventKind.DOWN]


def test_each_incident_has_its_own_id():
    sim = Sim().offline(40).audio(40).offline(40).audio(40)
    ids = [e.incident_id for _, e in sim.events]
    assert ids[0] == ids[1] != ids[2] == ids[3]
