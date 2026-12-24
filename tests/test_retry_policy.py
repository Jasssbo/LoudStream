import random

import av
import pytest

from loudstream_core.alerts import AlertPolicy
from loudstream_core.retry_policy import (
    MAX_WAIT_SEC,
    USER_AGENT,
    RetryPolicy,
    ask_retry_after,
    parse_retry_after,
    reconnect_delay,
)

NOT_FOUND = av.HTTPNotFoundError(1, "404")
WRONG_LOGIN = av.HTTPUnauthorizedError(1, "401")
TOO_MANY = av.HTTPTooManyRequestsError(1, "429")
SERVER_ERROR = av.HTTPServerError(1, "5XX")
NETWORK = OSError("refused")


def attempts(error, seconds, answer=None, confirm=30):
    """When the attempts happen, and how often the server was asked for its header."""
    asked = []

    def ask(url):
        asked.append(url)
        return answer
    policy, now, times = RetryPolicy("http://x", ask), 0.0, []
    while now < seconds:
        times.append(now)
        now += policy.wait_after(error, now, confirm)
    return times, len(asked)


def test_quick_retries_fit_into_the_confirmation_time():
    """The old schedule (10 s, then 30 s) turned a short glitch into a reported outage."""
    rng = random.Random(1)
    for _ in range(100):
        assert sum(reconnect_delay(n, rng) for n in range(5)) < AlertPolicy().confirm_sec
    assert reconnect_delay(0) < 1.5 and reconnect_delay(99) > 20


@pytest.mark.parametrize("error", [NOT_FOUND, WRONG_LOGIN])
def test_refusals_are_quick_at_first_and_rare_later(error):
    """A wrong address used to be requested 2880 times a day."""
    times, _ = attempts(error, 86400)
    assert sum(t < 30 for t in times) >= 5
    assert any(30 <= t <= 31.5 for t in times)      # the attempt that confirms the outage
    assert len(times) < 400
    assert max(b - a for a, b in zip(times, times[1:], strict=False)) <= MAX_WAIT_SEC + 0.001


def test_network_faults_stay_quick():
    times, asked = attempts(NETWORK, 3600)
    assert max(b - a for a, b in zip(times, times[1:], strict=False)) <= 36 and asked == 0


@pytest.mark.parametrize("error", [TOO_MANY, SERVER_ERROR])
@pytest.mark.parametrize(
    "asked_for, low, high", [(8, 8, 8.8), (120, 120, 132), (3600, 300, 300), (0, 0, 1.2)])
def test_requested_pause_is_kept_up_to_the_limit(error, asked_for, low, high):
    for _ in range(20):
        assert low <= RetryPolicy("http://x", lambda url: asked_for).wait_after(error, 5, 30) <= high


def test_too_many_requests_without_a_time():
    times, _ = attempts(TOO_MANY, 3600)
    assert times[1] >= 48 and len(times) < 20


def test_server_errors_are_asked_once_per_outage():
    assert attempts(SERVER_ERROR, 3600)[1] == 1


def test_a_working_connection_starts_afresh():
    policy = RetryPolicy("http://x", lambda url: None)
    for _ in range(9):
        policy.wait_after(NOT_FOUND, 100, 30)
    policy.connected()
    assert policy.wait_after(NOT_FOUND, 0, 30) < 1.5


def test_header_formats():
    assert parse_retry_after("120", 0) == 120
    assert parse_retry_after("Thu, 01 Jan 1970 00:02:00 GMT", 20) == 100
    assert parse_retry_after("Thu, 01 Jan 1970 00:02:00 GMT", 500) == 0
    assert [parse_retry_after(v, 0) for v in (None, "", "soon", "-5")] == [None, None, None, 0]
    assert parse_retry_after("1" + "0" * 400, 0) is None


def test_asking_a_real_server(serve):
    seen = []

    def answer(request):
        seen.append(request.headers)
        request.send_response(503)
        request.send_header("Retry-After", "77")
        request.send_header("Content-Length", "0")
        request.end_headers()
    url = serve(answer)
    assert ask_retry_after(url.replace("://", "://me:p%40ss@") + "/live") == 77
    assert seen[0]["User-Agent"] == USER_AGENT and seen[0]["Authorization"] == "Basic bWU6cEBzcw=="
    assert ask_retry_after("http://127.0.0.1:1/") is None
