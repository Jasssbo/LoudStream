"""When to try a stream again: soon enough to notice a return, without being a burden.

Network faults and server errors usually pass by themselves and are retried quickly. A refusal
(wrong password, no such stream) does not, so once the outage is confirmed it is retried slowly.
A server that asks for a pause gets it.
"""

import base64
import email.utils
import http.client
import random
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable

import av

from . import __version__

# Lets stations recognise the monitor in their logs and leave it out of their audience figures
USER_AGENT = f"LoudStream/{__version__}"

# Several quick attempts must fit in the 30 s alert confirmation time. Otherwise the waiting
# itself would turn a one-second glitch into a reported outage.
_RECONNECT_SEC = (1, 2, 5, 5, 5, 10, 30)
_REFUSED_SEC = (60, 120, 300)
MAX_WAIT_SEC = 300.0        # the longest a returned stream may stay unnoticed
_ASK_TIMEOUT_SEC = 10


def reconnect_delay(failures: int, rng: random.Random | None = None) -> float:
    """Seconds to wait after the n-th consecutive failure (from 0), spread by ±20%."""
    base = _RECONNECT_SEC[min(failures, len(_RECONNECT_SEC) - 1)]
    return base * (rng or random).uniform(0.8, 1.2)


def parse_retry_after(value: str | None, wall_now: float) -> float | None:
    """The header holds seconds or a date."""
    if not value:
        return None
    try:
        return max(0.0, float(int(value)))
    except (ValueError, OverflowError):
        pass
    try:
        return max(0.0, email.utils.parsedate_to_datetime(value).timestamp() - wall_now)
    except (ValueError, OverflowError):
        return None


def ask_retry_after(url: str) -> float | None:
    """FFmpeg does not pass this header on, so ask once for it. None if the server names no pause."""
    try:
        parts = urllib.parse.urlsplit(url)
        login, _, host = parts.netloc.rpartition("@")
        request = urllib.request.Request(parts._replace(netloc=host).geturl(),
                                         headers={"User-Agent": USER_AGENT})
        if login:
            plain = urllib.parse.unquote(login).encode()
            request.add_unredirected_header("Authorization", "Basic " + base64.b64encode(plain).decode())
        with urllib.request.urlopen(request, timeout=_ASK_TIMEOUT_SEC):
            return None     # it answers again
    except urllib.error.HTTPError as exc:
        with exc:
            return parse_retry_after(exc.headers.get("Retry-After"), time.time())
    except (OSError, ValueError, http.client.HTTPException):    # the last: not HTTP, e.g. "ICY 200 OK"
        return None


class RetryPolicy:
    def __init__(self, url: str, ask: Callable[[str], float | None] = ask_retry_after):
        self._url, self._ask = url, ask
        self.connected()

    def connected(self) -> None:
        """The stream ran long enough to start again from the quickest retries."""
        self._failures = self._refusals = 0
        self._asked = False

    def wait_after(self, error: Exception | None, down_for: float, confirm_sec: float) -> float:
        """Seconds until the next attempt. ``down_for``: since the last audio."""
        if isinstance(error, av.HTTPTooManyRequestsError):
            pause = self._ask(self._url)
            return self._pause(pause) if pause is not None else self._refused()
        if isinstance(error, av.HTTPServerError) and not self._asked:
            self._asked = True      # once per outage: asking is a request, too
            if pause := self._ask(self._url):
                return self._pause(pause)
        # Streaming servers answer 404 while an encoder restarts: be slow only when it lasts.
        if isinstance(error, av.HTTPClientError) and down_for >= confirm_sec:
            return self._refused()

        wait = reconnect_delay(self._failures)
        self._failures += 1
        # An outage is reported only if an attempt fails after the confirmation time: be there at
        # that moment, or an outage that ended during a long wait would be reported.
        due = confirm_sec + 0.5 - down_for
        return due if 0 < due < wait else wait

    @staticmethod
    def _pause(seconds: float) -> float:
        """Never earlier than the server asked, except for the upper limit."""
        return min(max(seconds, 1.0) * random.uniform(1.0, 1.1), MAX_WAIT_SEC)

    def _refused(self) -> float:
        base = _REFUSED_SEC[min(self._refusals, len(_REFUSED_SEC) - 1)]
        self._refusals += 1
        return min(base * random.uniform(0.8, 1.2), MAX_WAIT_SEC)
