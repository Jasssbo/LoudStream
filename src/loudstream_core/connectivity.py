"""Tells a failure of this PC's own connection from a failure of the stations.

The mail server is the independent witness: if no stream can be received *and* the mail server
cannot be reached, the fault is almost certainly here, and no station should be blamed for it.

A mail server in the local network is no such witness: it also answers without internet. Then
the streams themselves decide: if several independent servers disappear together and none of them
gives any answer, not even an error, the connection is the likely cause.
"""

import ipaddress
import logging
import socket
import threading
import urllib.parse
from collections.abc import Callable, Iterable

log = logging.getLogger(__name__)

_SUSPECT_SEC = 5.0      # all streams missing for this long: ask the witness
_PROBE_EVERY_SEC = 5.0
_PROBE_SLOWEST_SEC = 300.0     # do not bother a mail server that answers
_PROBE_TIMEOUT_SEC = 5.0


LOCAL = "local"     # the mail server can be reached, but it is in the network of this PC


def _is_local_address(text: str) -> bool:
    address = ipaddress.ip_address(text.partition("%")[0])
    return address.is_private or address.is_loopback or address.is_link_local


def probe(host: str, port: int) -> bool | str:
    """False, True or LOCAL."""
    try:
        with socket.create_connection((host, port), timeout=_PROBE_TIMEOUT_SEC) as connection:
            return LOCAL if _is_local_address(connection.getpeername()[0]) else True
    except OSError:
        return False


def are_independent(urls: Iterable[str]) -> bool:
    """Several servers, all of them outside: only the connection of this PC has them in common."""
    hosts = {(urllib.parse.urlsplit(url).hostname or "").lower() for url in urls}

    def is_local(host):
        try:
            return _is_local_address(host)
        except ValueError:      # a name; without a connection it cannot be looked up
            return "." not in host or host.endswith((".local", ".lan", ".internal", ".home.arpa"))
    return len(hosts) > 1 and not any(map(is_local, hosts))


def _in_thread(work: Callable[[], None]) -> None:
    threading.Thread(target=work, name="connectivity", daemon=True).start()


class ConnectionCheck:
    """``update`` is called on every monitor round and never blocks."""

    def __init__(self, probe: Callable[[str, int], bool | str] = probe,
                 run: Callable[[Callable[[], None]], None] = _in_thread):
        self._probe, self._run = probe, run
        self._busy = False
        self._answer: bool | str | None = None
        self._all_missing_since: float | None = None
        self._last_probe = float("-inf")
        self._interval = _PROBE_EVERY_SEC
        self._returned_at = float("-inf")
        self.offline_since: float | None = None
        self.mail_works = False     # offline, but the mail server is in the local network

    def update(self, all_missing: bool, witness: tuple[str, int] | None, now: float,
               answered_at: float | None = None, independent: bool = False) -> float | None:
        """Returns the start of an offline period at the moment it ends, otherwise None.

        ``answered_at``: when a stream server last gave any answer, even an error.
        ``independent``: the streams may be judged together, see :func:`are_independent`.
        """
        if not all_missing or witness is None:
            self._all_missing_since = self._answer = None
            self._interval = _PROBE_EVERY_SEC
            return self._end(now)
        if self._all_missing_since is None:
            self._all_missing_since = now
        answer, self._answer = self._answer, None
        if answered_at is not None and answered_at >= self._all_missing_since:
            return self._end(now)       # a server answered during the outage: this PC is online
        if answer is True or (answer == LOCAL and not independent):
            self._interval = min(self._interval * 2, _PROBE_SLOWEST_SEC)
            ended = self._end(now)
            if ended is not None:
                return ended
        elif answer in (False, LOCAL) and self.offline_since is None:
            self.offline_since = self._all_missing_since
            log.warning("No stream can be reached%s: this PC seems to be offline",
                        "" if answer == LOCAL else " and no mail server")
        if answer is not None:
            self.mail_works = answer == LOCAL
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
