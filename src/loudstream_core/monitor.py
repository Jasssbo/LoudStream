"""Joins stream workers, alert rules and email. The only place that acts on alert decisions.

A front end adds streams, reads :class:`StreamSnapshot` and shows it. It takes no alert
decisions, so monitoring works the same with a window, without one, or with a frozen one.
"""

import functools
import itertools
import logging
import threading
import time
import urllib.parse
from collections.abc import Callable, Collection
from dataclasses import dataclass

from .alerts import ChannelAlert, EventKind, Problem, State, StreamAlertState
from .connectivity import ConnectionCheck, are_independent
from .notifier import MailHealth, Notifier, smtp_config, split_recipients
from .privacy import hide_secrets
from .settings import Settings
from .store import AlertStore, NewMail, stream_key
from .store_queue import StoreQueue
from .stream_worker import DisplayData, Levels, StreamWorker

log = logging.getLogger(__name__)

TICK_SEC = 0.25
_STUCK_SEC = 20.0
# A thread that hangs cannot be ended, so replacing it again waits longer each time
_REPLACE_AFTER_SEC = 30.0
_REPLACE_SLOWEST_SEC = 3600.0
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
_NO_STREAM_SUBJECT = "[LoudStream ALERT] No stream can be received: check the internet connection"
_NO_STREAM_BODY = ("None of the {count} stream(s) can be reached, and no server gives any answer.\n"
                   "The internet connection of the monitoring PC is the most likely cause.\n\n"
                   "Since: {start}\n\n"
                   "The contacts of the stations are not told for now. When a stream is back, "
                   "every station that is still down gets its own alert.\n")
_TOGETHER_NOTE = ("\nNote: all {count} monitored streams, on {hosts} different servers, "
                  "have a problem right now.\nPlease check the connection of the monitoring PC as well.\n")
_CHANNEL_SUBJECT = "[LoudStream WARNING] One channel is silent: {stream_name}"
_CHANNEL_BODY = ("The {channel} channel of this stream carries no signal. The other one is still on air.\n\n"
                 "Stream Name: {stream_name}\nStream URL: {stream_url}\n"
                 "Silent for: {down_duration}\nTime: {time}\n")
_CHANNEL_BACK_SUBJECT = "[LoudStream RECOVERY] Both channels are back: {stream_name}"
_CHANNEL_BACK_BODY = ("Both channels of this stream carry a signal again.\n\n"
                      "Stream Name: {stream_name}\nStream URL: {stream_url}\n"
                      "Problem lasted: {down_duration}\nTime: {time}\n")
_KIND_OF_STATE = {State.DOWN: "down", State.UNSTABLE: "unstable"}


@dataclass(frozen=True)
class StreamSnapshot:
    state: State
    problem: Problem | None     # None while audio is good
    problem_for: float          # seconds of the current uninterrupted problem
    ever_connected: bool
    levels: Levels
    error: str
    dead_channel: str = ""      # "left" or "right" once it is confirmed
    title: str | None = None    # of the song; empty if the station sends none, None while it is not known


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
        self.channel_key = self.key + "/channel"
        self.channel = ChannelAlert(alert.policy)
        self.channel_known: str | None = None   # what the store was told
        self.channel_mail_at = 0.0
        self.worker, self.alert = worker, alert
        self.reported: str | None = None    # problem kind already handed to the store
        self.first_settle = True
        self.hangs_since: float | None = None
        self.replaced = 0
        self.may_replace_at = float("-inf")
        self.snapshot = StreamSnapshot(alert.state, alert.problem, 0.0, False, Levels(), "")

    @property
    def label(self) -> str:
        """For people: the name, or the address if it has none."""
        return self.name or hide_secrets(self.url)


class Monitor:
    def __init__(self, settings: Settings, store: AlertStore, notifier: Notifier,
                 clock: Callable[[], float] = time.monotonic, wall_clock: Callable[[], float] = time.time,
                 worker_factory: Callable[..., StreamWorker] = StreamWorker,
                 connection: ConnectionCheck | None = None):
        self._settings = settings
        self._store, self._notifier = store, notifier
        self._queue = StoreQueue()      # the only way to the store: it may block
        self._clock, self._wall, self._new_worker = clock, wall_clock, worker_factory
        self._streams: dict[int, _Stream] = {}
        self._removed: dict[str, float] = {}    # stream key -> when; its incident is still stored
        self._ids = itertools.count(1)
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._problem = ""
        self._last_tick = clock()
        self._connection = connection or ConnectionCheck()
        self._held_back = False     # an alert was withheld because this PC is offline
        self._offline_mail_at: float | None = None

    # ── commands ─────────────────────────────────────────────────────────────
    def start(self) -> None:
        self._notifier.start()
        self._queue.start()
        self._thread = threading.Thread(target=self._run, name="monitor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop monitoring. Open incidents stay stored, so a restart does not repeat them."""
        self._stop.set()
        if self._thread:
            self._thread.join(3)
        self._forget_removed(at_once=True)
        self._queue.stop()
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
            if key not in used:
                self._queue.put(key, lambda key=key: self._store.forget(key))
                self._queue.put(key, lambda key=key: self._store.forget(key + "/channel"))

    def rename(self, stream_id: int, name: str) -> None:
        with self._lock:
            if stream := self._streams.get(stream_id):
                stream.name = name

    def show(self, stream_ids: Collection[int]) -> None:
        """Waveform and spectrum are calculated only for these streams."""
        with self._lock:
            for stream_id, stream in self._streams.items():
                stream.worker.shown = stream_id in stream_ids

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
        if self._queue.hangs:
            return MailHealth("The alert storage does not answer. Restart LoudStream", mail.pending)
        if self._thread and not self.is_running:
            return MailHealth("Monitoring has stopped. Restart LoudStream", mail.pending)
        if self._connection.offline_since is not None and self._connection.mail_works:
            return MailHealth("No stream can be reached: the internet connection seems to be down",
                              mail.pending)
        if self._connection.offline_since is not None:
            return MailHealth("This PC seems to be offline: no stream and no mail server can be reached",
                              mail.pending)
        if self._store.problem:
            return MailHealth(self._store.problem, mail.pending)
        error = self._problem or self._queue.problem or mail.error
        if error or not (s.silence_alerts_enabled and s.smtp_enabled):
            return MailHealth(error, mail.pending)
        with self._lock:
            lost = [x.name or x.url for x in self._streams.values() if not self._recipients(x)]
        if lost:
            return MailHealth(f"No valid recipient address for {len(lost)} stream(s)", mail.pending)
        return mail

    @property
    def is_running(self) -> bool:
        """False if only a restart can help: the watchdog then restarts LoudStream."""
        return self._clock() - self._last_tick < _STUCK_SEC and not self._queue.hangs

    # ── loop ─────────────────────────────────────────────────────────────────
    def _run(self) -> None:
        while not self._stop.wait(TICK_SEC):
            try:
                self.tick()
            except Exception:       # nothing may end this thread
                log.exception("Monitoring round failed")

    def tick(self) -> None:
        """Check every stream once. A failure in one never stops the others."""
        with self._lock:
            streams = list(self._streams.values())
        problem = ""
        for stream in streams:
            try:
                self._keep_receiving(stream)
                self._check(stream)
            except Exception as exc:
                if not self._problem:
                    log.exception("Could not check stream '%s'", stream.label)
                problem = f"Alert problem: {exc}"
        try:
            self._check_connection(streams)
        except Exception as exc:
            log.exception("Could not check the connection of this PC")
            problem = problem or f"Alert problem: {exc}"
        self._problem = problem
        self._queue.keep_running()
        self._notifier.keep_running()
        self._forget_removed()
        self._last_tick = self._clock()
        if not self._queue.started:     # without start(), e.g. in tests, there is no other thread
            self._queue.process()

    def _keep_receiving(self, stream: _Stream) -> None:
        """Replace the thread of a stream that died or hangs; the alert state goes on unchanged."""
        failure, now = stream.worker.failure, self._clock()
        if stream.alert.state is State.UP and not failure:
            stream.replaced = 0
        if failure != "hangs":
            stream.hangs_since = None
        elif stream.hangs_since is None:
            stream.hangs_since = now
        # After the PC was asleep a thread looks late until it has noticed that time has passed
        waits = stream.hangs_since is not None and now - stream.hangs_since < _REPLACE_AFTER_SEC
        if not failure or waits or now < stream.may_replace_at:
            return
        with self._lock:
            if stream not in self._streams.values():
                return
            old, stream.worker = stream.worker, stream.worker.replacement()
            stream.worker.settings = self._settings
        stream.replaced += 1
        stream.hangs_since = None
        stream.may_replace_at = now + min(_REPLACE_AFTER_SEC * 2 ** stream.replaced, _REPLACE_SLOWEST_SEC)
        log.error("The receiver of '%s' %s; starting another", stream.label,
                  "had stopped" if failure == "stopped" else failure)
        old.stop()
        stream.worker.start()

    def _check_connection(self, streams: list[_Stream]) -> None:
        s, now = self._settings, self._clock()
        witness = (s.smtp_host, s.smtp_port) if s.smtp_enabled and s.smtp_host else None
        all_missing = bool(streams) and all(x.snapshot.problem in _NO_AUDIO for x in streams)
        recipients = ", ".join(split_recipients(s.global_alert_email)[0])
        answers = [x.worker.answered_at for x in streams if x.worker.answered_at is not None]
        # Without global recipients nobody would hear of alerts that are held back
        independent = bool(recipients) and are_independent(x.url for x in streams)
        since = self._connection.update(all_missing, witness, now, max(answers, default=None), independent)
        if since is None:
            self._report_no_stream(len(streams), recipients, now)
            return
        held, self._held_back = self._held_back, False
        told, self._offline_mail_at = self._offline_mail_at is not None, None
        if held and recipients and s.silence_alerts_enabled:
            end = self._wall()
            mail = NewMail("This PC", recipients, _OFFLINE_SUBJECT, fill_template(
                _OFFLINE_BODY, count=str(len(streams)), start=_timestamp(end - (now - since)),
                end=_timestamp(end)))
            self._queue.put("this-pc", lambda: self._store.report_recovery("this-pc", mail) if told
                            else self._store.notify("this-pc", mail))

    def _report_no_stream(self, count: int, recipients: str, now: float) -> None:
        """Offline, but the mail server is in the local network and can pass on the news."""
        s, connection = self._settings, self._connection
        repeat = s.alert_cooldown_mins * 60.0
        if not (self._held_back and connection.offline_since is not None and connection.mail_works
                and recipients and s.silence_alerts_enabled
                and (self._offline_mail_at is None or now - self._offline_mail_at >= repeat)):
            return
        self._offline_mail_at, began = now, connection.offline_since
        mail = NewMail("This PC", recipients, _NO_STREAM_SUBJECT, fill_template(
            _NO_STREAM_BODY, count=str(count), start=_timestamp(self._wall() - (now - began))))
        self._queue.put("this-pc", lambda: self._store.report_problem(
            "this-pc", "offline", repeat, mail, self._clock() - began))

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
        s = self._settings
        dead_channel = stream.channel.update(reading)
        if not s.channel_alerts_enabled:
            dead_channel = ""
        down_for = alert.down_for(now)
        stream.snapshot = StreamSnapshot(
            alert.state, alert.problem if down_for else None, down_for,
            reading.last_audio is not None, stream.worker.levels, stream.worker.error,
            dead_channel or "", stream.worker.title)

        for event in events:
            log.info("Stream '%s': %s (%s, %s)", stream.label, event.kind.value,
                     event.problem.value if event.problem else "-", format_duration(event.duration_sec))
        kinds = {e.kind: e for e in events}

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
            mail = self._mail(stream, recipients, subject, body + self._failed_together(),
                              alert.problem, lasted)
            began = now - alert.incident_for(now)
            self._queue.put(stream.key, lambda: self._store.report_problem(
                stream.key, kind, s.alert_cooldown_mins * 60.0, mail, self._clock() - began))
            stream.reported = kind

        if alert.state is State.UP and (stream.reported or stream.first_settle):
            # first_settle: a problem reported before a restart is closed by the new process.
            recovered = kinds.get(EventKind.RECOVERED)
            # The mail states the time of the recovery, even if storing it is delayed.
            mail_for = functools.partial(self._mail, stream, recipients, s.recovery_subject, s.recovery_body,
                                         None, at=self._wall()) if can_mail else None
            self._queue.put(stream.key, functools.partial(
                self._close_incident, stream.key, mail_for, recovered.duration_sec if recovered else None))
            stream.reported = None
            stream.first_settle = False
        if dead_channel is not None:
            self._check_channel(stream, dead_channel, reading.dead_sec, recipients, can_mail)

    def _check_channel(self, stream: _Stream, dead: str, dead_sec: float, recipients: str,
                       can_mail: bool) -> None:
        """A silent channel is an incident of its own: the stream itself is not down."""
        s, now, key = self._settings, self._clock(), stream.channel_key
        if dead:
            repeat = s.alert_cooldown_mins * 60.0
            if can_mail and (not stream.channel_known or now - stream.channel_mail_at >= repeat):
                log.warning("Stream '%s': the %s channel is silent", stream.label, dead)
                mail = self._mail(stream, recipients, _CHANNEL_SUBJECT,
                                  _CHANNEL_BODY.replace("{channel}", dead), None, dead_sec)
                began = now - dead_sec
                self._queue.put(key, lambda: self._store.report_problem(
                    key, "one-sided", repeat, mail, self._clock() - began))
                stream.channel_known, stream.channel_mail_at = dead, now
        elif stream.channel_known != "":
            # Also once after the start: a report from before a restart is closed by the new process
            mail_for = functools.partial(
                self._mail, stream, recipients, _CHANNEL_BACK_SUBJECT, _CHANNEL_BACK_BODY, None,
                at=self._wall()) if can_mail and s.channel_alerts_enabled else None
            self._queue.put(key, functools.partial(self._close_incident, key, mail_for, None))
            stream.channel_known = ""

    def _close_incident(self, key: str, mail_for: Callable[[float], NewMail] | None,
                        lasted: float | None) -> None:
        age = self._store.open_incident_age(key)
        if age is None:
            return
        if mail_for:
            self._store.report_recovery(key, mail_for(age if lasted is None else lasted))
        else:
            self._store.forget(key)

    def _recipients(self, stream: _Stream) -> str:
        return ", ".join(split_recipients(f"{stream.email},{self._settings.global_alert_email}")[0])

    def _mail(self, stream: _Stream, recipients: str, subject: str, body: str,
              problem: Problem | None, lasted: float, at: float | None = None) -> NewMail:
        reason = problem.value if problem else ""
        if problem is Problem.DISCONNECTED and stream.worker.error:
            reason += f" ({stream.worker.error})"
        values = {
            "stream_name": stream.label, "stream_url": hide_secrets(stream.url),
            "down_duration": format_duration(lasted), "reason": reason,
            "time": _timestamp(self._wall() if at is None else at),
        }
        return NewMail(stream.label, recipients, fill_template(subject, **values),
                       fill_template(body, **values))
