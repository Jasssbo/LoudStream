"""Decides when a stream is down, unstable or recovered.

Pure logic: the caller supplies the time and the measurements, so every rule can be
tested without audio, network, threads or a GUI.

A stream must be continuously down, or continuously up, for ``confirm_sec`` before that is
reported. Until it settles, repeated drops are reported once as "unstable".
"""

import math
import uuid
from dataclasses import dataclass
from enum import Enum


class State(Enum):
    UP = "up"
    CHECKING = "checking"    # something changed, not yet confirmed; nobody is told
    UNSTABLE = "unstable"
    DOWN = "down"


class Problem(Enum):
    DISCONNECTED = "Stream disconnected"
    STALLED = "Connected, but no audio data arriving"
    SILENCE = "Audio silence"


class EventKind(Enum):
    DOWN = "down"
    UNSTABLE = "unstable"
    REMINDER = "reminder"
    RECOVERED = "recovered"
    SETTLED = "settled"      # confirmed up without anything having been reported


@dataclass(frozen=True)
class AlertPolicy:
    confirm_sec: float = 30.0
    reminder_sec: float = 3600.0
    silence_min_sec: float = 10.0      # shorter quiet passages are normal programme pauses
    stall_sec: float = 10.0
    evidence_sec: float = 60.0         # wait at most this long for a failed connection attempt
    drops_for_unstable: int = 3
    monitor_gap_sec: float = 15.0      # the monitor itself was paused (e.g. PC asleep)
    channel_sec: float = 60.0          # music can use one side only for a while
    channel_back_sec: float = 30.0


@dataclass(frozen=True)
class Reading:
    """What is known about a stream at one instant. Times use the caller's clock.

    Silence is given as playing time, because HLS delivers many seconds of audio at once.
    """

    connected: bool
    last_audio: float | None = None     # until when the received audio lasts
    silent_sec: float = 0.0             # length of the silence at its end
    loud_total: float = 0.0             # all sound heard so far; grows while audio is good
    failed_at: float | None = None      # last failed connection or connection attempt
    dead_channel: str = ""              # "left" or "right" while only the other one has sound
    dead_sec: float = 0.0               # for how long, in playing time


@dataclass(frozen=True)
class AlertEvent:
    kind: EventKind
    problem: Problem | None
    duration_sec: float
    incident_id: str


class StreamAlertState:
    def __init__(self, started_at: float, policy: AlertPolicy | None = None):
        self.policy = policy or AlertPolicy()
        self.state = State.CHECKING
        self.problem: Problem | None = Problem.DISCONNECTED
        self.drops = 0
        self.incident_id = uuid.uuid4().hex
        self._incident_started = started_at
        self._down_since: float | None = started_at
        self._up_since: float | None = None
        self._loud_total = 0.0
        self._loud_at = started_at          # when sound was last received
        self._ignore_before = started_at
        self._last_update = started_at
        self._last_report = started_at

    def down_for(self, now: float) -> float:
        """Seconds of the current uninterrupted problem; 0 while audio is good."""
        return max(0.0, now - self._down_since) if self._down_since is not None else 0.0

    def incident_for(self, now: float) -> float:
        return max(0.0, now - self._incident_started) if self.state is not State.UP else 0.0

    def update(self, reading: Reading, now: float) -> list[AlertEvent]:
        if now - self._last_update > self.policy.monitor_gap_sec:
            self._forgive_gap(now)
        self._last_update = now

        good = reading.connected and reading.loud_total > self._loud_total
        self._loud_total = reading.loud_total
        if good:
            self._loud_at = now
            if self._down_since is not None:
                self._down_since = None
                self._up_since = now
            elif self._up_since is None:
                self._up_since = now

        # Neither sound nor a problem (short pause, late data) keeps the current direction.
        problem, onset = self._classify(reading, now)
        if problem is not None:
            self.problem = problem
            self._up_since = None
            if self._down_since is None:
                self._start_drop(onset, now)
        return self._evaluate(reading, now, good)

    def _classify(self, r: Reading, now: float) -> tuple[Problem | None, float]:
        """Return the problem, if any, and when it began."""
        p = self.policy
        heard = max(r.last_audio if r.last_audio is not None else self._ignore_before, self._ignore_before)
        if not r.connected:
            return Problem.DISCONNECTED, heard
        if now - heard >= p.stall_sec:
            return Problem.STALLED, heard
        if r.silent_sec >= p.silence_min_sec:
            return Problem.SILENCE, max(heard - r.silent_sec, self._loud_at, self._ignore_before)
        return None, now

    def _confirmed(self, r: Reading, now: float) -> bool:
        """Whether the problem lasted long enough, as far as anyone can know.

        While disconnected, only a failed attempt proves that the stream is still down. Without
        this, an outage that ended while waiting for the next attempt would be reported.
        """
        lasted = now - self._down_since
        p = self.policy
        if self.problem is Problem.DISCONNECTED and lasted < p.confirm_sec + p.evidence_sec:
            lasted = (r.failed_at if r.failed_at is not None else self._down_since) - self._down_since
        return lasted >= p.confirm_sec

    def _start_drop(self, onset: float, now: float) -> None:
        self._down_since = min(onset, now)
        if self.state is State.UP:
            self.state = State.CHECKING
            self.incident_id = uuid.uuid4().hex
            self._incident_started = self._down_since
            self.drops = 0
        self.drops += 1

    def _evaluate(self, r: Reading, now: float, good: bool) -> list[AlertEvent]:
        p = self.policy
        if self._down_since is not None:
            if self.state is not State.DOWN:
                if self._confirmed(r, now):
                    self.state = State.DOWN
                    self._last_report = now
                    return [self._event(EventKind.DOWN, now - self._down_since)]
            elif now - self._last_report >= p.reminder_sec:
                self._last_report = now
                return [self._event(EventKind.REMINDER, now - self._incident_started)]
            if self.state is State.CHECKING and self.drops >= p.drops_for_unstable:
                self.state = State.UNSTABLE
                self._last_report = now
                return [self._event(EventKind.UNSTABLE, now - self._incident_started)]
        elif good and self._up_since is not None and now - self._up_since >= p.confirm_sec:
            if self.state is not State.UP:
                kind = EventKind.SETTLED if self.state is State.CHECKING else EventKind.RECOVERED
                event = self._event(kind, self._up_since - self._incident_started)
                self.state = State.UP
                self.problem = None
                self.drops = 0
                return [event]
        return []

    def _event(self, kind: EventKind, duration: float) -> AlertEvent:
        return AlertEvent(kind, self.problem, max(0.0, math.floor(duration)), self.incident_id)

    def _forgive_gap(self, now: float) -> None:
        """Nothing was observed during the gap, so no confirmation time may be earned in it."""
        self._ignore_before = now
        if self._down_since is not None and self.state is not State.DOWN:
            self._down_since = now
        if self._up_since is not None:
            self._up_since = now


class ChannelAlert:
    """Whether one side of a stereo stream is silent. Independent of :class:`StreamAlertState`:
    there is still audio, so the stream is not down."""

    def __init__(self, policy: AlertPolicy):
        self.policy = policy
        self.dead: str | None = None        # None: not known yet, "": both channels have sound
        self._loud_total = 0.0
        self._good_sec = 0.0

    def update(self, r: Reading) -> str | None:
        heard, self._loud_total = max(0.0, r.loud_total - self._loud_total), r.loud_total
        if not heard:
            return self.dead        # an outage or a pause proves nothing about the channels
        if r.dead_sec:
            self._good_sec = 0.0
            if r.dead_sec >= self.policy.channel_sec:
                self.dead = r.dead_channel
        else:
            self._good_sec += heard
            if self._good_sec >= self.policy.channel_back_sec:
                self.dead = ""
        return self.dead
