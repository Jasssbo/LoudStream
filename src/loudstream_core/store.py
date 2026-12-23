"""Alert state that must survive a crash and be shared by several LoudStream instances.

SQLite gives atomic access between processes. Two things are stored:

* ``incidents``: which streams people have already been told about.
* ``outbox``: emails not yet accepted by the mail server.
"""

import hashlib
import logging
import os
import sqlite3
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import wraps
from pathlib import Path

log = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS incidents (
    stream_key TEXT PRIMARY KEY, kind TEXT NOT NULL, opened REAL NOT NULL, last_sent REAL NOT NULL);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT, stream_key TEXT NOT NULL, stream_name TEXT NOT NULL,
    kind TEXT NOT NULL, recipients TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL,
    created REAL NOT NULL, next_try REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
    claimed_by TEXT, claimed_until REAL NOT NULL DEFAULT 0);
"""

# Reminders of two instances never fire at the same instant; within this margin they are the same one.
REMINDER_SLACK_SEC = 60.0
_STALE_INCIDENT_SEC = 7 * 86400.0
_DISK_RETRY_SEC = 60.0


@dataclass(frozen=True)
class Mail:
    id: int
    stream_key: str
    stream_name: str
    kind: str
    recipients: str
    subject: str
    body: str
    created: float
    attempts: int


@dataclass(frozen=True)
class NewMail:
    stream_name: str
    recipients: str
    subject: str
    body: str


def stream_key(url: str) -> str:
    """Stable identity of a stream. Hashed because URLs can contain credentials."""
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:32]


def _survives_disk_failure(method):
    """Run the operation again in memory if the disk is full, read-only or broken."""
    @wraps(method)
    def wrapper(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except sqlite3.DatabaseError as exc:
            if not self._leave_disk(exc):
                raise
            return method(self, *args, **kwargs)
    return wrapper


class AlertStore:
    """Alerts must also work with a full disk: then everything is kept in memory meanwhile."""

    def __init__(self, path: Path, wall_clock=time.time):
        self.path = Path(path)
        self._now = wall_clock
        self._instance = f"{os.getpid()}-{uuid.uuid4().hex}"
        self._lock = threading.Lock()
        self._memory: sqlite3.Connection | None = None
        self._disk_retry_at = 0.0
        self.problem = ""       # shown to the user while the disk cannot be used
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._create()
        except sqlite3.OperationalError:
            raise  # locked or unreadable is not the same as corrupt: never discard the file for it
        except sqlite3.DatabaseError as exc:
            backup = self.path.with_name(f"{self.path.name}.{int(time.time())}.bak")
            log.error("Alert database is damaged (%s); kept as %s and recreated", exc, backup)
            os.replace(self.path, backup)
            self._create()

    def _create(self) -> None:
        with self._tx() as db:
            for statement in _SCHEMA.split(";"):
                db.execute(statement)
        if os.name == "posix":
            os.chmod(self.path, 0o600)

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._return_to_disk()
            db = self._memory or sqlite3.connect(self.path, timeout=10, isolation_level=None)
            try:
                db.execute("BEGIN IMMEDIATE")
                yield db
                db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise
            finally:
                if db is not self._memory:
                    db.close()

    def _leave_disk(self, exc: sqlite3.DatabaseError) -> bool:
        """Continue in memory with what can still be read. False if another process is just busy."""
        with self._lock:
            code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
            if self._memory is not None or code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                return False
            log.error("Alert storage not usable (%s); alerts are kept in memory", exc)
            memory = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
            try:
                disk = sqlite3.connect(self.path, timeout=1)
                try:
                    disk.backup(memory)
                finally:
                    disk.close()
            except sqlite3.Error:
                log.warning("Earlier alerts could not be read")
            for statement in _SCHEMA.split(";"):
                memory.execute(statement)
            self._memory = memory
            self._disk_retry_at = time.monotonic() + _DISK_RETRY_SEC
            self.problem = f"Alert storage not usable ({exc}); unsent emails are lost if LoudStream closes"
            return True

    def _return_to_disk(self) -> None:
        if self._memory is None or time.monotonic() < self._disk_retry_at:
            return
        self._disk_retry_at = time.monotonic() + _DISK_RETRY_SEC
        try:
            disk = sqlite3.connect(self.path, timeout=1)
            try:
                self._memory.backup(disk)
            finally:
                disk.close()
        except sqlite3.Error:
            return
        self._memory.close()
        self._memory, self.problem = None, ""
        log.info("Alert storage is usable again")

    # ── incidents ────────────────────────────────────────────────────────────
    @_survives_disk_failure
    def report_problem(self, key: str, kind: str, reminder_sec: float, mail: NewMail,
                       down_for: float = 0.0) -> bool:
        """Queue a problem email unless people already know. Returns True if queued."""
        with self._tx() as db:
            now = self._now()  # read after the lock is held, or another instance may be "in the future"
            row = db.execute("SELECT kind, last_sent, opened FROM incidents WHERE stream_key=?",
                             (key,)).fetchone()
            opened = now - down_for
            if row:
                known, last_sent, first_opened = row
                worse = known == "unstable" and kind == "down"
                # A last_sent well in the future means the clock was set back: do not trust it.
                recent = -REMINDER_SLACK_SEC <= now - last_sent < max(0.0, reminder_sec - REMINDER_SLACK_SEC)
                if recent and not worse:
                    return False
                opened = min(opened, first_opened)
            db.execute("INSERT OR REPLACE INTO incidents VALUES (?,?,?,?)", (key, kind, opened, now))
            self._queue(db, key, kind, mail, now)
        return True

    @_survives_disk_failure
    def open_incident_age(self, key: str) -> float | None:
        with self._tx() as db:
            row = db.execute("SELECT opened FROM incidents WHERE stream_key=?", (key,)).fetchone()
        return max(0.0, self._now() - row[0]) if row else None

    @_survives_disk_failure
    def report_recovery(self, key: str, mail: NewMail) -> bool:
        """Close the incident and queue the recovery email, if a problem was ever reported."""
        with self._tx() as db:
            now = self._now()  # read after the lock is held, or another instance may be "in the future"
            row = db.execute("SELECT last_sent FROM incidents WHERE stream_key=?", (key,)).fetchone()
            if not row:
                return False
            db.execute("DELETE FROM incidents WHERE stream_key=?", (key,))
            if now - row[0] > _STALE_INCIDENT_SEC:
                return False
            self._queue(db, key, "recovered", mail, now)
        return True

    @_survives_disk_failure
    def notify(self, key: str, mail: NewMail) -> None:
        """Queue a message that is not about one stream."""
        with self._tx() as db:
            self._queue(db, key, "info", mail, self._now())

    @_survives_disk_failure
    def forget(self, key: str) -> None:
        with self._tx() as db:
            db.execute("DELETE FROM incidents WHERE stream_key=?", (key,))

    # ── outbox ───────────────────────────────────────────────────────────────
    @staticmethod
    def _queue(db: sqlite3.Connection, key: str, kind: str, m: NewMail, now: float) -> None:
        # Join the retry schedule of older mail to the same people, so order is preserved.
        waiting = db.execute("SELECT MAX(next_try) FROM outbox WHERE recipients=?",
                             (m.recipients,)).fetchone()[0]
        db.execute(
            "INSERT INTO outbox (stream_key, stream_name, kind, recipients, subject, body, created, next_try)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (key, m.stream_name, kind, m.recipients, m.subject, m.body, now, max(now, waiting or 0.0)))

    @_survives_disk_failure
    def claim_due(self, settle_sec: float = 2.0, lease_sec: float = 300.0) -> list[Mail]:
        """Reserve all mail for one set of recipients. No other instance can take it meanwhile.

        ``settle_sec`` waits briefly so that streams failing together share one email.
        """
        with self._tx() as db:
            now = self._now()  # read after the lock is held, or another instance may be "in the future"
            # If the PC clock was set back, stored times lie in the future and would block delivery.
            db.execute(
                "UPDATE outbox SET created=?, next_try=?, claimed_until=MIN(claimed_until, ?)"
                " WHERE created > ?",
                (now, now, now + lease_sec, now + 1))
            row = db.execute(
                "SELECT recipients FROM outbox GROUP BY recipients"
                " HAVING MAX(claimed_until) <= ? AND MIN(next_try) <= ? AND MAX(created) <= ?"
                " ORDER BY MIN(id) LIMIT 1", (now, now, now - settle_sec)).fetchone()
            if not row:
                return []
            db.execute("UPDATE outbox SET claimed_by=?, claimed_until=? WHERE recipients=?",
                       (self._instance, now + lease_sec, row[0]))
            rows = db.execute(
                "SELECT id, stream_key, stream_name, kind, recipients, subject, body, created, attempts"
                " FROM outbox WHERE recipients=? ORDER BY id", (row[0],)).fetchall()
        return [Mail(*r) for r in rows]

    @_survives_disk_failure
    def delivered(self, mails: list[Mail]) -> None:
        with self._tx() as db:
            db.executemany("DELETE FROM outbox WHERE id=?", [(m.id,) for m in mails])

    @_survives_disk_failure
    def postpone(self, mails: list[Mail], delay_sec: float, recipients: str | None = None) -> None:
        """Retry later, optionally only for the recipients that are still missing."""
        with self._tx() as db:
            db.executemany(
                "UPDATE outbox SET next_try=?, attempts=attempts+1, claimed_until=0,"
                " recipients=COALESCE(?, recipients) WHERE id=?",
                [(self._now() + delay_sec, recipients, m.id) for m in mails])

    @_survives_disk_failure
    def retry_now(self) -> None:
        with self._tx() as db:
            db.execute("UPDATE outbox SET next_try=0 WHERE claimed_until <= ?", (self._now(),))

    @_survives_disk_failure
    def drop_older_than(self, age_sec: float) -> int:
        with self._tx() as db:
            return db.execute("DELETE FROM outbox WHERE created < ? AND claimed_until <= ?",
                              (self._now() - age_sec, self._now())).rowcount

    @_survives_disk_failure
    def pending(self) -> int:
        with self._tx() as db:
            return db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]
