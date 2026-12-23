"""Tells a failure of this PC's own connection from a failure of the stations.

The mail server is the independent witness: if no stream can be received *and* the mail server
cannot be reached, the fault is almost certainly here, and no station should be blamed for it.
"""

import logging
import socket
import threading
from collections.abc import Callable

log = logging.getLogger(__name__)

_SUSPECT_SEC = 5.0      # all streams missing for this long: ask the witness
_PROBE_EVERY_SEC = 5.0
_PROBE_SLOWEST_SEC = 300.0     # do not bother a mail server that answers
_PROBE_TIMEOUT_SEC = 5.0


def can_connect(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=_PROBE_TIMEOUT_SEC):
            return True
    except OSError:
        return False


def _in_thread(work: Callable[[], None]) -> None:
    threading.Thread(target=work, name="connectivity", daemon=True).start()


class ConnectionCheck:
    """``update`` is called on every monitor round and never blocks."""

    def __init__(self, probe: Callable[[str, int], bool] = can_connect,
                 run: Callable[[Callable[[], None]], None] = _in_thread):
        self._probe, self._run = probe, run
        self._busy = False
        self._answer: bool | None = None
        self._all_missing_since: float | None = None
        self._last_probe = float("-inf")
        self._interval = _PROBE_EVERY_SEC
        self._returned_at = float("-inf")
        self.offline_since: float | None = None

    def update(self, all_missing: bool, witness: tuple[str, int] | None, now: float) -> float | None:
        """Returns the start of an offline period at the moment it ends, otherwise None."""
        if not all_missing or witness is None:
            self._all_missing_since = self._answer = None
            self._interval = _PROBE_EVERY_SEC
            return self._end(now)
        if self._all_missing_since is None:
            self._all_missing_since = now
        answer, self._answer = self._answer, None
        if answer is True:
            self._interval = min(self._interval * 2, _PROBE_SLOWEST_SEC)
            ended = self._end(now)
            if ended is not None:
                return ended
        elif answer is False and self.offline_since is None:
            self.offline_since = self._all_missing_since
            log.warning("No stream and no mail server can be reached: this PC seems to be offline")
        if (not self._busy and now - self._all_missing_since >= _SUSPECT_SEC
                and now - self._last_probe >= self._interval):
            self._busy, self._last_probe = True, now
            self._run(lambda: self._ask(witness))
        return None

    def _ask(self, witness: tuple[str, int]) -> None:
        try:
            self._answer = self._probe(*witness)
        except Exception:
            log.exception("Connection check failed")
        finally:
            self._busy = False

    def _end(self, now: float) -> float | None:
        since, self.offline_since = self.offline_since, None
        if since is not None:
            self._returned_at = now
            log.warning("The connection of this PC is back")
        return since

    def blames_this_pc(self, now: float, grace_sec: float) -> bool:
        """Also true for ``grace_sec`` after the return, while the streams reconnect."""
        return self.offline_since is not None or now - self._returned_at < grace_sec
