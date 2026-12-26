"""Email delivery. A message leaves the outbox only after the mail server accepted it."""

import hashlib
import logging
import re
import smtplib
import ssl
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from .settings import Settings
from .store import AlertStore, Mail

log = logging.getLogger(__name__)

_ADDRESS = re.compile(r"^[a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+$")
_RETRY_SEC = (15, 30, 60, 120, 300)
_AUTH_RETRY_SEC = 900       # repeating a wrong password quickly can lock the account
_REJECTED_RETRY_SEC = (900, 1800, 3600)     # a final "no", or an unknown outcome
_EXPIRE_SEC = 86400
_HANGS_SEC = 900.0      # longer than sending to many recipients takes, and than the lease of claim_due
SMTP_TIMEOUT_SEC = 15
# Servers may scan a message before they confirm it. Giving up earlier means sending it again.
# Must stay well below the lease of AlertStore.claim_due.
CONFIRMATION_TIMEOUT_SEC = 150


class OutcomeUnknownError(Exception):
    """The message was handed over, but the server never said whether it took it."""


class _PatientData:
    def data(self, msg):
        self.sock.settimeout(CONFIRMATION_TIMEOUT_SEC)
        try:
            return super().data(msg)
        except (OSError, smtplib.SMTPServerDisconnected) as exc:
            raise OutcomeUnknownError(f"The mail server did not confirm the message ({exc})") from exc
        finally:
            if self.sock:
                self.sock.settimeout(SMTP_TIMEOUT_SEC)


class _Smtp(_PatientData, smtplib.SMTP):
    pass


class _SmtpSsl(_PatientData, smtplib.SMTP_SSL):
    pass


class MailConfigError(Exception):
    """The settings cannot work, whatever the network does."""


@dataclass(frozen=True)
class SmtpConfig:
    enabled: bool = False
    host: str = ""
    port: int = 465
    security: str = "ssl"       # ssl | starttls | none
    user: str = ""
    sender: str = ""
    password: str = field(default="", repr=False)

    @property
    def from_address(self) -> str:
        """Some providers use a login that is not an address (e.g. ``apikey``)."""
        address = one_line(self.sender) or one_line(self.user)
        if not _ADDRESS.match(address):
            raise MailConfigError("Set a valid 'From' address: the username is not an email address")
        return address

    def check(self) -> None:
        if not self.host:
            raise MailConfigError("The SMTP host is missing")
        self.from_address  # noqa: B018 - raises if invalid


@dataclass(frozen=True)
class Delivery:
    """Recipients the server did not take, with its answer. Everyone else was accepted."""

    refused: dict[str, tuple[int, str]] = field(default_factory=dict)

    @property
    def retry(self) -> list[str]:
        return [a for a, (code, _) in self.refused.items() if 400 <= code < 500]

    def describe(self) -> str:
        return "; ".join(f"{a}: {code} {text}" for a, (code, text) in self.refused.items())


@dataclass(frozen=True)
class MailHealth:
    error: str = ""             # empty while delivery works
    pending: int = 0


def smtp_config(s: Settings) -> SmtpConfig:
    return SmtpConfig(s.smtp_enabled, s.smtp_host, s.smtp_port, s.smtp_security, s.smtp_user,
                      s.smtp_from, s.password)


def one_line(text: str) -> str:
    """Header values must not contain line breaks (header injection)."""
    return re.sub(r"\s*[\r\n]+\s*", " ", text or "").strip()


def split_recipients(text: str) -> tuple[list[str], list[str]]:
    """Split "a@x.it; b@y.it" into (valid, invalid) addresses without duplicates."""
    parts = dict.fromkeys(p.strip() for p in re.split(r"[,;\s]+", text or "") if p.strip())
    return [p for p in parts if _ADDRESS.match(p)], [p for p in parts if not _ADDRESS.match(p)]


def build_message(sender: str, recipients: list[str], subject: str, body: str,
                  identity: str = "") -> EmailMessage:
    """``identity`` stays the same when a message is repeated, so that mail systems can drop the copy."""
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = ", ".join(recipients)
    msg["Subject"] = one_line(subject)
    msg["Date"] = formatdate(localtime=True)
    domain = sender.rpartition("@")[2]
    msg["Message-ID"] = f"<{identity}@{domain}>" if identity else make_msgid(domain=domain)
    msg["Auto-Submitted"] = "auto-generated"  # stops out-of-office replies
    msg.set_content(body)
    return msg


def deliver(cfg: SmtpConfig, recipients: list[str], subject: str, body: str, identity: str = "") -> Delivery:
    """Send once. Raises OSError/SMTPException if nobody received it."""
    cfg.check()
    sender = cfg.from_address
    msg = build_message(sender, recipients, subject, body, identity)
    context = ssl.create_default_context()
    if cfg.security == "ssl":
        server = _SmtpSsl(cfg.host, cfg.port, timeout=SMTP_TIMEOUT_SEC, context=context)
    else:
        server = _Smtp(cfg.host, cfg.port, timeout=SMTP_TIMEOUT_SEC)
    try:
        if cfg.security == "starttls":
            server.starttls(context=context)
        if cfg.user and cfg.password:
            server.login(cfg.user, cfg.password)
        try:
            refused = server.sendmail(sender, recipients, msg.as_bytes())
        except smtplib.SMTPRecipientsRefused as exc:
            refused = exc.recipients
        # Accepted from here on: an error while saying goodbye must not cause a second email.
        try:
            server.quit()
        except (OSError, smtplib.SMTPException):
            pass
    finally:
        server.close()
    return Delivery({a: (code, text.decode("utf-8", "replace") if isinstance(text, bytes) else str(text))
                     for a, (code, text) in refused.items()})


def describe_error(exc: Exception) -> str:
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return "The mail server rejected the username or password"
    if isinstance(exc, ssl.SSLError):
        return f"Secure connection failed; check port and security setting ({exc})"
    return str(exc) or type(exc).__name__


def _step(schedule: tuple[int, ...], attempts: int) -> int:
    return schedule[min(attempts, len(schedule) - 1)]


def retry_delay(exc: Exception, attempts: int) -> int:
    """Quick for a network fault. Slow where repeating cannot help or could do harm."""
    code = getattr(exc, "smtp_code", 0)
    if isinstance(exc, (MailConfigError, smtplib.SMTPNotSupportedError)):
        return _AUTH_RETRY_SEC
    if isinstance(exc, smtplib.SMTPAuthenticationError) and code >= 500:
        return _AUTH_RETRY_SEC
    if isinstance(exc, OutcomeUnknownError) or code >= 500:
        return _step(_REJECTED_RETRY_SEC, attempts)
    return _step(_RETRY_SEC, attempts)


def identity_of(mails: list[Mail]) -> str:
    text = ";".join(f"{m.stream_key}/{m.kind}/{m.id}/{m.created}" for m in mails)
    return hashlib.sha256(text.encode()).hexdigest()[:40]


def combine(mails: list[Mail]) -> tuple[str, str]:
    """One subject and body for everything waiting for the same people, oldest first."""
    if len(mails) == 1:
        return mails[0].subject, mails[0].body
    names = list(dict.fromkeys(m.stream_name for m in mails if m.kind != "info"))
    last = {m.stream_key: m.kind for m in mails if m.kind != "info"}
    if not last:
        return mails[-1].subject, "\n\n".join(m.body for m in mails)
    if len(last) == 1:
        [kind] = last.values()
        state = "recovered" if kind == "recovered" else f"still {kind}"
        subject = f"[LoudStream] {names[0]}: {len(mails)} notifications, now {state}"
    else:
        shown = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
        bad = sum(kind != "recovered" for kind in last.values())
        subject = f"[LoudStream] {len(last)} streams, {bad} with problems: {shown}"
    parts = [f"{m.subject}\n\n{m.body}" for m in mails]  # each body states its own time
    return subject, ("\n" + "-" * 60 + "\n\n").join(parts)


class Notifier:
    """Sends the outbox from its own thread, so a slow server never delays monitoring."""

    def __init__(self, store: AlertStore, config: SmtpConfig, send: Callable[..., Delivery] = deliver,
                 poll_sec: float = 1.0, settle_sec: float = 2.0,
                 clock: Callable[[], float] = time.monotonic):
        self._store, self._send = store, send
        self._config = config
        self._poll_sec, self._settle_sec = poll_sec, settle_sec
        self._clock, self._round_began = clock, clock()
        self._error = ""
        self._pending = 0
        self._retry_now = False
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def health(self) -> MailHealth:
        return MailHealth(self._error, self._pending)

    def configure(self, config: SmtpConfig) -> None:
        """Use new settings, and try waiting mail again straight away."""
        self._config = config
        self._error = ""
        self._retry_now = True      # by the sending thread: the store may block, the window must not
        self._wake.set()

    def start(self) -> None:
        self._stop = threading.Event()      # one per thread, so that a replaced one ends
        self._round_began = self._clock()
        self._thread = threading.Thread(target=self._run, args=(self._stop,), name="mail-sender", daemon=True)
        self._thread.start()

    def keep_running(self) -> None:
        """Start the thread again if an error ended it or a mail server never lets it go."""
        if self._thread is None or self._stop.is_set():
            return
        dead = not self._thread.is_alive()
        if dead or self._clock() - self._round_began > _HANGS_SEC:
            log.error("The thread that sends email %s; starting another", "had stopped" if dead else "hangs")
            self._stop.set()
            self.start()

    def stop(self, timeout: float = 3.0) -> None:
        """Unsent mail stays on disk and is sent at the next start."""
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout)

    def _is_replaced(self) -> bool:
        """The calling thread was given up; another one has the mail now."""
        thread = threading.current_thread()
        return thread.name == "mail-sender" and thread is not self._thread

    def _run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            self._round_began = self._clock()
            try:
                busy = self.process_once()
            except Exception as exc:
                log.exception("Mail sender failed")
                self._error = f"Alert storage problem: {exc}"
                busy = False
            if not busy:
                self._wake.wait(self._poll_sec)
                self._wake.clear()

    def process_once(self) -> bool:
        """Try one email. Returns True if one was due."""
        if self._retry_now:
            self._retry_now = False     # first: settings may change again meanwhile
            try:
                self._store.retry_now()
            except Exception:
                self._retry_now = True
                raise
        if expired := self._store.drop_older_than(_EXPIRE_SEC):
            log.error("%d alert email(s) could not be delivered for 24 hours and were discarded", expired)
        self._pending = self._store.pending()
        cfg = self._config
        if not cfg.enabled:
            return False
        mails = self._store.claim_due(self._settle_sec)
        if not mails:
            return False
        recipients = mails[0].recipients.split(", ")
        subject, body = combine(mails)
        try:
            result = self._send(cfg, recipients, subject, body, identity_of(mails))
        except Exception as exc:
            delay = retry_delay(exc, mails[0].attempts)
            if self._is_replaced():
                log.warning("A replaced mail thread ended: %s", describe_error(exc))
                return False
            self._error = describe_error(exc)
            log.error("Email not sent, next try in %ds: %s", delay, self._error)
            self._store.postpone(mails, delay)
        else:
            if result.retry:
                self._store.postpone(mails, _step(_RETRY_SEC, mails[0].attempts), ", ".join(result.retry))
            elif result.refused.keys() >= set(recipients):      # nobody has it, so it must not get lost
                self._store.postpone(mails, _step(_REJECTED_RETRY_SEC, mails[0].attempts))
            else:
                self._store.delivered(mails)
            self._error = f"Refused by the mail server: {result.describe()}" if result.refused else ""
            if result.refused:
                log.error(self._error)
            if len(result.refused) < len(recipients):
                log.info("Email accepted by server: %s", subject)
        self._pending = self._store.pending()
        return True
