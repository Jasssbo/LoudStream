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
    silence_threshold_lufs: float = -40.0
    silence_min_sec: float = 5.0       # shorter quiet passages are normal programme pauses
    stall_sec: float = 10.0
    late_data_sec: float = 2.0         # audio later than this no longer proves the stream is up
    drops_for_unstable: int = 3
    monitor_gap_sec: float = 15.0      # the monitor itself was paused (e.g. PC asleep)


@dataclass(frozen=True)
class Reading:
    """What is known about a stream at one instant. ``last_audio`` uses the caller's clock."""

    connected: bool
    last_audio: float | None = None
    momentary_lufs: float = -70.0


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
        self._silent_since: float | None = None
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

        problem, onset, good = self._classify(reading, now)
        if problem is not None:
            self.problem = problem
            self._up_since = None
            if self._down_since is None:
                self._start_drop(onset, now)
        elif good and self._down_since is not None:
            self._down_since = None
            self._up_since = now
        elif good and self._up_since is None:
            self._up_since = now
        # Neither bad nor good (short pause, late data): keep the current direction.
        return self._evaluate(now, good)

    def _classify(self, r: Reading, now: float) -> tuple[Problem | None, float, bool]:
        """Return (confirmed problem, when it began, whether audio is positively good)."""
        p = self.policy
        heard = max(r.last_audio if r.last_audio is not None else self._ignore_before, self._ignore_before)
        if not r.connected:
            self._silent_since = None
            return Problem.DISCONNECTED, heard, False
        if now - heard >= p.stall_sec:
            self._silent_since = None
            return Problem.STALLED, heard, False
        if not r.momentary_lufs > p.silence_threshold_lufs:  # also true for NaN
            if self._silent_since is None:
                self._silent_since = now
            if now - self._silent_since >= p.silence_min_sec:
                return Problem.SILENCE, self._silent_since, False
            return None, now, False
        if now - heard > p.late_data_sec:
            return None, now, False
        self._silent_since = None
        return None, now, True

    def _start_drop(self, onset: float, now: float) -> None:
        self._down_since = min(onset, now)
        if self.state is State.UP:
            self.state = State.CHECKING
            self.incident_id = uuid.uuid4().hex
            self._incident_started = self._down_since
            self.drops = 0
        self.drops += 1

    def _evaluate(self, now: float, good: bool) -> list[AlertEvent]:
        p = self.policy
        if self._down_since is not None:
            if self.state is not State.DOWN:
                if now - self._down_since >= p.confirm_sec:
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
        self._silent_since = None
        if self._down_since is not None and self.state is not State.DOWN:
            self._down_since = now
        if self._up_since is not None:
            self._up_since = now
