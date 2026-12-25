"""Decides when LoudStream must be started again, and who is told. Runs in a process of its own.

It counts its own checks instead of comparing clocks: neither a changed clock nor a PC that was
asleep looks like a program that has stopped.
"""

import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from .heartbeat import Beat, read_beat
from .notifier import Notifier, smtp_config, split_recipients
from .settings import SettingsStore
from .store import AlertStore, NewMail

log = logging.getLogger(__name__)

CHECK_SEC = 10.0
_LOST_CHECKS = 6                    # one minute without a sign of life
_START_CHECKS = (12, 12, 30)        # before the next try; the first also covers a slow start
_STABLE_CHECKS = 90                 # after 15 good minutes the next failure is a new one
_GIVE_NOTICE_CHECKS = 36            # not back after 6 minutes: do not wait any longer to tell
_LAST_REPORTED_TRY = 3              # then no more mail until it has been stable

_RESTARTED = "[LoudStream] Monitoring was interrupted: LoudStream {reason}"
_RESTARTED_BODY = ("LoudStream {reason} and has been started again.\n\n"
                   "Last sign of life: {since}\nMonitoring again since: {now}\n\n"
                   "The streams were not monitored in this time. "
                   "A stream that is down now gets its own alert.\n")
_AGAIN_NOTE = ("\nLoudStream keeps stopping. It is started again every time, but you are not told again "
               "until it has run for 15 minutes. Please check the logs on the monitoring PC.\n")
_STOPPED = "[LoudStream ALERT] Monitoring has stopped"
_STOPPED_BODY = ("LoudStream {reason} and could not be started again so far.\n"
                 "No stream is being monitored. Please check the monitoring PC.\n\n"
                 "Last sign of life: {since}\n\n"
                 "LoudStream keeps trying, and you are told when it works again.\n")


class Program(Protocol):
    def start(self) -> None: ...
    def kill(self, pid: int) -> bool:
        """End it if it still runs. Returns True if it did."""


class Watchdog:
    def __init__(self, folder: Path, program: Program, report: Callable[[str, str], None], session: str,
                 read: Callable[[Path], Beat | None] = read_beat):
        self._folder, self._program, self._report = folder, program, report
        self._session, self._read = session, read
        self._last: Beat | None = None
        self._first = True
        self._quiet = self._good = 0    # checks without and with a sign of life
        self._hold = self._tries = 0
        self._down_since: float | None = None
        self._down_checks = 0
        self._reason = ""
        self._told = False

    @property
    def is_down(self) -> bool:
        return self._down_since is not None

    def check(self) -> None:
        """Call this every ``CHECK_SEC``."""
        beat, last, first = self._read(self._folder), self._last, self._first
        self._last, self._first = beat, False
        self._hold = max(0, self._hold - 1)
        if first and beat:
            return      # one look cannot tell whether it is still changing
        if beat and beat.closed and beat.session == self._session:
            self._quiet, self._down_since = 0, None
            return
        if beat and not beat.closed and (last is None or beat.changed != last.changed):
            self._sign_of_life()
            return
        self._quiet, self._good = self._quiet + 1, 0
        # A file from an earlier login proves that it is not running
        old = beat is None or beat.closed or (bool(beat.session) and beat.session != self._session)
        if self.is_down or old or self._quiet >= _LOST_CHECKS:
            self._missing(beat)

    def _sign_of_life(self) -> None:
        self._quiet, self._good = 0, self._good + 1
        if self._good >= _STABLE_CHECKS:
            self._tries = 0
        if self._tries < _LAST_REPORTED_TRY:
            self._hold = 0      # it has started; only one that keeps crashing has to wait
        if self._down_since is not None:
            log.info("LoudStream is running again")
            if self._down_since and (self._told or self._tries <= _LAST_REPORTED_TRY):
                self._tell(_RESTARTED, _RESTARTED_BODY + (
                    _AGAIN_NOTE if self._tries == _LAST_REPORTED_TRY else ""))
            self._down_since = None

    def _missing(self, beat: Beat | None) -> None:
        if self._down_since is None:
            # 0: it was not meant to run, so nobody needs to hear about it
            self._down_since = beat.changed if beat and not beat.closed else 0.0
            self._down_checks, self._told = 0, False
            self._reason = "was not running"
        self._down_checks += 1
        if not self._hold:
            if self._program.kill(beat.pid if beat and not beat.closed else 0):
                self._reason = "did not respond"
            log.warning("LoudStream %s; starting it", self._reason)
            self._hold = _START_CHECKS[min(self._tries, len(_START_CHECKS) - 1)]
            self._tries += 1
            try:
                self._program.start()
            except OSError as exc:
                log.error("LoudStream could not be started: %s", exc)
        if self._down_checks >= _GIVE_NOTICE_CHECKS and not self._told:
            self._told = True
            self._down_since = self._down_since or time.time()
            self._tell(_STOPPED, _STOPPED_BODY)

    def _tell(self, subject: str, body: str) -> None:
        def stamp(at): return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(at))
        values = {"reason": self._reason, "since": stamp(self._down_since), "now": stamp(time.time())}
        self._report(subject.format(**values), body.format(**values))


class Reporter:
    """Puts the email in the outbox shared with LoudStream, and sends it while LoudStream cannot."""

    def __init__(self, folder: Path):
        self._folder = folder
        self._waiting: list[tuple[str, str]] = []
        self._store: AlertStore | None = None
        self._notifier: Notifier | None = None

    def report(self, subject: str, body: str) -> None:
        self._waiting.append((subject, body))

    def process(self, loudstream_is_down: bool) -> None:
        if self._waiting:
            settings = SettingsStore(self._folder / "settings.json").load(repair=False)
            recipients = ", ".join(split_recipients(settings.global_alert_email)[0])
            if not (settings.smtp_enabled and settings.silence_alerts_enabled and recipients):
                log.warning("Not reported, because no global recipient is set or email is off")
                self._waiting.clear()
                return
            self._store = self._store or AlertStore(self._folder / "alerts.db")
            while self._waiting:
                self._store.notify("watchdog", NewMail("LoudStream", recipients, *self._waiting[0]))
                del self._waiting[0]
            if not self._notifier:
                self._notifier = Notifier(self._store, smtp_config(settings))
                self._notifier.start()
        elif self._notifier and not loudstream_is_down and not self._store.problem:
            self._notifier.stop()       # LoudStream sends what is left
            self._notifier = None
