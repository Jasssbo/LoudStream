import dataclasses

import pytest

from loudstream_core.alerts import (
    AlertPolicy,
    ChannelAlert,
    EventKind,
    Problem,
    Reading,
    State,
    StreamAlertState,
)

TICK = 0.25


class Sim:
    """Drives the state machine with a scripted stream; no real time passes."""

    def __init__(self, healthy=True, **policy):
        self.now = 1000.0
        self.last_audio = self.failed_at = None
        self.silent_sec = self.loud_total = 0.0
        self.state = StreamAlertState(self.now, dataclasses.replace(AlertPolicy(), **policy))
        self.events = []
        self.origin = self.now
        if healthy:
            self.audio(60)
            assert self.state.state is State.UP
            self.events.clear()
        self.origin = self.now

    def _step(self, seconds, connected, fresh, loud=True):
        for _ in range(round(seconds / TICK)):
            self.now += TICK
            if fresh:
                self.last_audio = self.now
                self.silent_sec = 0.0 if loud else self.silent_sec + TICK
                self.loud_total += TICK if loud else 0.0
            if not connected:
                self.failed_at = self.now
            reading = Reading(connected, self.last_audio, self.silent_sec, self.loud_total, self.failed_at)
            self.events += [(self.now - self.origin, e) for e in self.state.update(reading, self.now)]
        return self

    def audio(self, s): return self._step(s, True, True)
    def silence(self, s): return self._step(s, True, True, loud=False)
    def stall(self, s): return self._step(s, True, False)
    def offline(self, s): return self._step(s, False, False)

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


def test_quiet_programme_with_long_pauses_is_not_unstable():
    """6 s pauses after 20 s of sound used to send an "unstable" email."""
    sim = Sim()
    for _ in range(60):
        sim.audio(20).silence(6)
    assert sim.kinds == [] and sim.state.state is State.UP


def test_quiet_programme_can_recover_from_an_outage():
    sim = Sim().offline(60)
    for _ in range(4):
        sim.audio(20).silence(6)
    assert sim.kinds == [EventKind.DOWN, EventKind.RECOVERED]


def test_waiting_for_the_next_attempt_is_not_evidence_of_an_outage():
    sim = Sim().offline(20)
    failed = sim.failed_at
    for _ in range(round(15 / TICK)):       # nobody has tried again yet
        sim.now += TICK
        sim.events += [(0, e) for e in sim.state.update(
            Reading(False, sim.last_audio, 0, sim.loud_total, failed), sim.now)]
    assert sim.audio(60).kinds == [EventKind.SETTLED]


def test_a_hanging_attempt_does_not_hide_an_outage_for_ever():
    sim = Sim().offline(1)
    failed = sim.failed_at
    for _ in range(round(95 / TICK)):
        sim.now += TICK
        sim.events += [(0, e) for e in sim.state.update(
            Reading(False, sim.last_audio, 0, sim.loud_total, failed), sim.now)]
    assert sim.kinds == [EventKind.DOWN]


def test_each_incident_has_its_own_id():
    sim = Sim().offline(40).audio(40).offline(40).audio(40)
    ids = [e.incident_id for _, e in sim.events]
    assert ids[0] == ids[1] != ids[2] == ids[3]


# ── one channel is silent ────────────────────────────────────────────────────
class Stereo:
    def __init__(self):
        self.alert, self.sec, self.loud, self.seen = ChannelAlert(AlertPolicy()), 0.0, 0.0, []

    def play(self, seconds, dead="", sound=True):
        for _ in range(round(seconds / TICK)):
            if sound:
                self.loud += TICK
                self.sec = self.sec + TICK if dead else 0.0
            side = self.alert.update(Reading(True, 0.0, 0.0, self.loud, None, dead, self.sec))
            if not self.seen or side != self.seen[-1]:
                self.seen.append(side)
        return self


def test_silent_channel_is_confirmed_after_a_minute():
    assert Stereo().play(40).play(59, "left").seen == [None, ""]
    assert Stereo().play(40).play(61, "left").seen == [None, "", "left"]


def test_channel_must_stay_back_before_it_counts_as_repaired():
    s = Stereo().play(61, "right").play(20).play(5, "right").play(20)
    assert s.seen == [None, "right"]
    assert s.play(11).seen == [None, "right", ""]


def test_silence_on_both_sides_says_nothing_about_the_channels():
    assert Stereo().play(61, "right").play(300, sound=False).seen == [None, "right"]
