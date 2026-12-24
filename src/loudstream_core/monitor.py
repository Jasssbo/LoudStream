"""Joins stream workers, alert rules and email. The only module that knows all the others.

A front end adds streams, reads :class:`StreamSnapshot` and shows it. It takes no alert
decisions, so monitoring works the same with a window, without one, or with a frozen one.
"""

import itertools
import logging
import threading
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass

from .alerts import EventKind, Problem, State, StreamAlertState
from .connectivity import ConnectionCheck
from .notifier import MailHealth, Notifier, SmtpConfig, split_recipients
from .privacy import hide_login
from .settings import Settings
from .store import AlertStore, NewMail, stream_key
from .stream_worker import DisplayData, Levels, StreamWorker

log = logging.getLogger(__name__)

TICK_SEC = 0.25
# After this PC was offline: longest wait until every stream has been tried again
_RECONNECT_GRACE_SEC = 40.0
# Loading a preset removes every stream and adds the new list. A stream that is back within this
# time is the same one, and people already know about its outage.
_REMOVED_FOR_GOOD_SEC = 60.0
_NO_AUDIO = (Problem.DISCONNECTED, Problem.STALLED)
_OFFLINE_SUBJECT = "[LoudStream] Monitoring was interrupted: this PC was offline"
_OFFLINE_BODY = ("LoudStream could reach neither the mail server nor any of its {count} stream(s).\n"
                 "The fault was most likely the connection of the monitoring PC, not the stations.\n\n"
                 "From: {start}\nUntil: {end}\n\n"
                 "The streams were not monitored in this time. "
                 "A stream that is still down gets its own alert.\n")
_TOGETHER_NOTE = ("\nNote: all {count} monitored streams, on {hosts} different servers, "
                  "have a problem right now.\nPlease check the connection of the monitoring PC as well.\n")
_KIND_OF_STATE = {State.DOWN: "down", State.UNSTABLE: "unstable"}


@dataclass(frozen=True)
class StreamSnapshot:
    state: State
    problem: Problem | None     # None while audio is good
    problem_for: float          # seconds of the current uninterrupted problem
    ever_connected: bool
    levels: Levels
    error: str


def smtp_config(s: Settings) -> SmtpConfig:
    return SmtpConfig(s.smtp_enabled, s.smtp_host, s.smtp_port, s.smtp_security, s.smtp_user,
                      s.smtp_from, s.password)


def format_duration(seconds: float) -> str:
    total = int(seconds)
    hours, minutes, secs = total // 3600, total // 60 % 60, total % 60
    if hours:
        return f"{hours}h {minutes:02d}m {secs:02d}s"
    return f"{minutes}m {secs:02d}s" if minutes else f"{secs}s"


def _timestamp(wall: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(wall))


def fill_template(template: str, **values: str) -> str:
    """Replace known {placeholders} only; user text with other braces is left alone."""
    for name, value in values.items():
        template = template.replace("{" + name + "}", value)
    return template


class _Stream:
    def __init__(self, url: str, name: str, email: str, worker: StreamWorker, alert: StreamAlertState):
        self.url, self.name, self.email = url, name, email
        self.key = stream_key(url)
        self.worker, self.alert = worker, alert
        self.reported: str | None = None    # problem kind already handed to the store
        self.first_settle = True
        self.snapshot = StreamSnapshot(alert.state, alert.problem, 0.0, False, Levels(), "")


class Monitor:
    def __init__(self, settings: Settings, store: AlertStore, notifier: Notifier,
                 clock: Callable[[], float] = time.monotonic, wall_clock: Callable[[], float] = time.time,
                 worker_factory: Callable[..., StreamWorker] = StreamWorker,
                 connection: ConnectionCheck | None = None):
        self._settings = settings
        self._store, self._notifier = store, notifier
        self._clock, self._wall, self._new_worker = clock, wall_clock, worker_factory
        self._streams: dict[int, _Stream] = {}
        self._removed: dict[str, float] = {}    # stream key -> when; its incident is still stored
        self._ids = itertools.count(1)
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._problem = ""
        self._connection = connection or ConnectionCheck()
        self._held_back = False     # an alert was withheld because this PC is offline

    # ── commands ─────────────────────────────────────────────────────────────
    def start(self) -> None:
        self._notifier.start()
        self._thread = threading.Thread(target=self._run, name="monitor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop monitoring. Open incidents stay stored, so a restart does not repeat them."""
        self._stop.set()
        if self._thread:
            self._thread.join(3)
        self._forget_removed(at_once=True)
        with self._lock:
            for stream in self._streams.values():
                stream.worker.stop()
        self._notifier.stop()

    def add(self, url: str, name: str = "", email: str = "", delay: float = 0.0) -> int:
        worker = self._new_worker(url, self._settings)
        alert = StreamAlertState(self._clock() + delay, self._settings.alert_policy())
        with self._lock:
            stream_id = next(self._ids)
            self._streams[stream_id] = _Stream(url, name, email, worker, alert)
        worker.start(delay)
        return stream_id

    def remove(self, stream_id: int) -> None:
        with self._lock:
            stream = self._streams.pop(stream_id, None)
            if stream:
                self._removed[stream.key] = self._clock()
        if stream:
            stream.worker.stop()

    def _forget_removed(self, at_once: bool = False) -> None:
        """Close the incidents of streams that were removed and did not come back."""
        now = self._clock()
        with self._lock:
            due = [k for k, at in self._removed.items() if at_once or now - at >= _REMOVED_FOR_GOOD_SEC]
            used = {x.key for x in self._streams.values()}
            for key in due:
                del self._removed[key]
        for key in due:
            if key in used:
                continue
            try:
                self._store.forget(key)
            except Exception:
                log.exception("Could not clear the alert state of a removed stream")
                with self._lock:
                    self._removed.setdefault(key, now)      # try again later

    def rename(self, stream_id: int, name: str) -> None:
        with self._lock:
            if stream := self._streams.get(stream_id):
                stream.name = name

    def configure(self, settings: Settings) -> None:
        with self._lock:
            self._settings = settings
            for stream in self._streams.values():
                stream.worker.settings = settings
                stream.alert.policy = settings.alert_policy()
        self._notifier.configure(smtp_config(settings))

    # ── results ──────────────────────────────────────────────────────────────
    def snapshot(self, stream_id: int) -> StreamSnapshot | None:
        stream = self._streams.get(stream_id)
        return stream.snapshot if stream else None

    def copy_display(self, stream_id: int, into: DisplayData) -> bool:
        stream = self._streams.get(stream_id)
        return stream.worker.copy_display(into) if stream else False

    @property
    def health(self) -> MailHealth:
        """What prevents alert emails from arriving, if anything."""
        mail = self._notifier.health
        s = self._settings
        if self._connection.offline_since is not None:
            return MailHealth("This PC seems to be offline: no stream and no mail server can be reached",
                              mail.pending)
        if self._store.problem:
            return MailHealth(self._store.problem, mail.pending)
        if self._problem or mail.error or not (s.silence_alerts_enabled and s.smtp_enabled):
            return MailHealth(self._problem or mail.error, mail.pending)
        with self._lock:
            lost = [x.name or x.url for x in self._streams.values() if not self._recipients(x)]
        if lost:
            return MailHealth(f"No valid recipient address for {len(lost)} stream(s)", mail.pending)
        return mail

    # ── loop ─────────────────────────────────────────────────────────────────
    def _run(self) -> None:
        while not self._stop.wait(TICK_SEC):
            self.tick()

    def tick(self) -> None:
        """Check every stream once. A failure in one never stops the others."""
        with self._lock:
            streams = list(self._streams.values())
        problem = ""
        for stream in streams:
            try:
                self._check(stream)
            except Exception as exc:
                if not self._problem:
                    log.exception("Could not check stream '%s'", stream.name)
                problem = f"Alert problem: {exc}"
        try:
            self._check_connection(streams)
        except Exception as exc:
            log.exception("Could not check the connection of this PC")
            problem = problem or f"Alert problem: {exc}"
        self._problem = problem
        self._forget_removed()

    def _check_connection(self, streams: list[_Stream]) -> None:
        s, now = self._settings, self._clock()
        witness = (s.smtp_host, s.smtp_port) if s.smtp_enabled and s.smtp_host else None
        all_missing = bool(streams) and all(x.snapshot.problem in _NO_AUDIO for x in streams)
        since = self._connection.update(all_missing, witness, now)
        if since is None:
            return
        held, self._held_back = self._held_back, False
        recipients = ", ".join(split_recipients(s.global_alert_email)[0])
        if held and recipients and s.silence_alerts_enabled:
            end = self._wall()
            self._store.notify("this-pc", NewMail("This PC", recipients, _OFFLINE_SUBJECT, fill_template(
                _OFFLINE_BODY, count=str(len(streams)), start=_timestamp(end - (now - since)),
                end=_timestamp(end))))

    def _failed_together(self) -> str:
        """A hint for the reader when every stream has a problem at the same time."""
        with self._lock:
            streams = list(self._streams.values())
        hosts = {urllib.parse.urlsplit(x.url).hostname for x in streams}
        if len(hosts) < 2 or any(x.alert.state is State.UP for x in streams):
            return ""
        return fill_template(_TOGETHER_NOTE, count=str(len(streams)), hosts=str(len(hosts)))

    def _check(self, stream: _Stream) -> None:
        now = self._clock()
        reading, alert = stream.worker.reading(), stream.alert
        events = alert.update(reading, now)
        down_for = alert.down_for(now)
        stream.snapshot = StreamSnapshot(
            alert.state, alert.problem if down_for else None, down_for,
            reading.last_audio is not None, stream.worker.levels, stream.worker.error)

        for event in events:
            log.info("Stream '%s': %s (%s, %s)", stream.name, event.kind.value,
                     event.problem.value if event.problem else "-", format_duration(event.duration_sec))
        kinds = {e.kind: e for e in events}

        s = self._settings
        recipients = self._recipients(stream)
        can_mail = s.silence_alerts_enabled and s.smtp_enabled and bool(recipients)

        # Compare states instead of relying on events: a problem that began while email was off,
        # or while the store was failing, is still reported as soon as it can be.
        kind = _KIND_OF_STATE.get(alert.state)
        news = kind and can_mail and (stream.reported != kind or EventKind.REMINDER in kinds)
        if news and self._connection.blames_this_pc(now, alert.policy.confirm_sec + _RECONNECT_GRACE_SEC):
            self._held_back = True      # reported later if the stream is still down then
        elif news:
            first_notice = kind == "down" and stream.reported != "down"
            lasted = (down_for if first_notice else 0.0) or alert.incident_for(now)
            subject, body = ((s.alert_subject, s.alert_body) if kind == "down"
                             else (s.unstable_subject, s.unstable_body))
            self._store.report_problem(stream.key, kind, s.alert_cooldown_mins * 60.0,
                                       self._mail(stream, recipients, subject, body + self._failed_together(),
                                                  alert.problem, lasted),
                                       alert.incident_for(now))
            stream.reported = kind

        if alert.state is State.UP and (stream.reported or stream.first_settle):
            # first_settle: a problem reported before a restart is closed by the new process.
            age = self._store.open_incident_age(stream.key)
            if age is not None and can_mail:
                recovered = kinds.get(EventKind.RECOVERED)
                lasted = recovered.duration_sec if recovered else age
                self._store.report_recovery(stream.key, self._mail(
                    stream, recipients, s.recovery_subject, s.recovery_body, None, lasted))
            elif age is not None:
                self._store.forget(stream.key)
            stream.reported = None
            stream.first_settle = False

    def _recipients(self, stream: _Stream) -> str:
        return ", ".join(split_recipients(f"{stream.email},{self._settings.global_alert_email}")[0])

    def _mail(self, stream: _Stream, recipients: str, subject: str, body: str,
              problem: Problem | None, lasted: float) -> NewMail:
        address = hide_login(stream.url)
        name = stream.name or address
        reason = problem.value if problem else ""
        if problem is Problem.DISCONNECTED and stream.worker.error:
            reason += f" ({stream.worker.error})"
        values = {
            "stream_name": name, "stream_url": address, "down_duration": format_duration(lasted),
            "reason": reason, "time": _timestamp(self._wall()),
        }
        return NewMail(name, recipients, fill_template(subject, **values), fill_template(body, **values))
