"""Failures found by attacking the program from outside, with real audio and real servers.

These use only the public interface: worker + alert rules, or the notifier.
"""

import asyncio
import time

import pytest
from fakes import encode, wait_for

from loudstream_core import notifier
from loudstream_core.alerts import AlertPolicy, EventKind, Problem, StreamAlertState
from loudstream_core.retry_policy import USER_AGENT
from loudstream_core.settings import Settings
from loudstream_core.store import AlertStore, NewMail
from loudstream_core.stream_worker import StreamWorker


def observe(url, seconds):
    """Watch a stream like the monitor does. Returns the problems seen after the first audio."""
    worker, seen = StreamWorker(url, Settings()), set()
    rules = StreamAlertState(time.monotonic())
    worker.start()
    try:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            now, reading = time.monotonic(), worker.reading()
            rules.update(reading, now)
            if reading.last_audio is not None and rules.down_for(now):
                seen.add(rules.problem)
            time.sleep(0.25)
    finally:
        worker.stop()
    return seen


def test_hls_with_a_quiet_moment_at_each_segment_end_is_not_silent(serve):
    """Audio arrives in bursts. The last moment of a burst used to stand for all of it."""
    length, began = 6, time.monotonic()
    segments = [encode("aac", "mpegts", length - 0.6, 0.6, i * length) for i in range(7)]

    agents = set()

    def answer(request):
        agents.add(request.headers["User-Agent"])
        if request.path.endswith(".m3u8"):
            last = min(len(segments) - 1, 2 + int((time.monotonic() - began) / length))
            lines = ["#EXTM3U", "#EXT-X-VERSION:3", f"#EXT-X-TARGETDURATION:{length}",
                     f"#EXT-X-MEDIA-SEQUENCE:{last - 2}"]
            for i in range(last - 2, last + 1):
                lines += [f"#EXTINF:{length}.0,", f"{i}.ts"]
            kind, body = "application/vnd.apple.mpegurl", ("\n".join(lines) + "\n").encode()
        else:
            kind, body = "video/mp2t", segments[int(request.path[1:-3])]
        request.send_response(200)
        request.send_header("Content-Type", kind)
        request.send_header("Content-Length", str(len(body)))
        request.end_headers()
        request.wfile.write(body)

    assert observe(serve(answer) + "/live.m3u8", 20) == set()
    assert agents == {USER_AGENT}   # playlist and segments


def test_encoder_replaced_by_another_codec_reconnects(serve):
    """Undecodable data kept arriving, so the worker stayed on a dead connection for ever."""
    mp3, aac = encode("libmp3lame", "mp3", 3), encode("aac", "adts", 3)
    connections = []

    def answer(request):
        connections.append(1)
        first, began = len(connections) == 1, time.monotonic()
        request.send_response(200)
        request.end_headers()
        while True:
            data = mp3 if first and time.monotonic() - began < 3 else aac
            for i in range(0, len(data), len(data) // 30):
                request.wfile.write(data[i:i + len(data) // 30])
                time.sleep(0.09)

    worker = StreamWorker(serve(answer), Settings())
    worker.start()
    try:
        assert wait_for(lambda: worker.reading().connected)
        assert wait_for(lambda: len(connections) > 1, 25)
        assert wait_for(lambda: worker.reading().connected and worker.error == "")
    finally:
        worker.stop()


@pytest.mark.parametrize("later, expected", [
    (None, {EventKind.SETTLED}),                        # cut once: nobody is told
    (3000, {EventKind.DOWN, EventKind.UNSTABLE}),       # each connection brings 0.2 s of audio
    (300, {EventKind.DOWN}),                            # less than one frame: never any audio
])
def test_truncated_stream(serve, later, expected):
    """The server announces more than it sends, and ends the first connection inside a frame."""
    data = encode("libmp3lame", "mp3", 4)
    connections = []

    def answer(request):
        connections.append(1)
        request.send_response(200)
        request.send_header("Content-Length", str(10 ** 9))
        request.end_headers()
        if len(connections) == 1:
            body, times = data[:len(data) // 2 + 7], 1
        else:
            body, times = data[:later], 1 if later else 10
        for _ in range(times):
            for i in range(0, len(body), len(data) // 40):
                request.wfile.write(body[i:i + len(data) // 40])
                time.sleep(0.09)

    confirm = 5
    worker, events = StreamWorker(serve(answer), Settings(alert_confirm_seconds=confirm)), []
    rules = StreamAlertState(time.monotonic(), AlertPolicy(confirm_sec=confirm))

    def told():
        events.extend(e.kind for e in rules.update(worker.reading(), time.monotonic()))
        return bool(events)
    worker.start()
    try:
        assert wait_for(told, 25)
    finally:
        worker.stop()
    assert len(connections) > 1 and worker.reading().last_audio is not None
    assert len(events) == 1 and events[0] in expected


def test_slow_confirmation_does_not_repeat_the_email(server, tmp_path, clock, monkeypatch):
    """The server took the message but answered after the timeout: 16 copies in an hour."""
    box, cfg = server
    plain = type(box).handle_DATA

    async def slow(self, *args):
        reply = await plain(self, *args)
        await asyncio.sleep(1.2)
        return reply
    monkeypatch.setattr(type(box), "handle_DATA", slow)
    monkeypatch.setattr(notifier, "SMTP_TIMEOUT_SEC", 0.5)
    store = AlertStore(tmp_path / "a.db", clock)
    mails = notifier.Notifier(store, cfg)
    store.report_problem("k", "down", 3600, NewMail("Radio", "a@x.it", "DOWN", "b"))
    for _ in range(4):
        clock.now += 400
        mails.process_once()
    assert len(box.messages) == 1 and store.pending() == 0


def test_rejected_message_does_not_hammer_the_mail_server(server, tmp_path, clock, monkeypatch):
    """A final rejection used to be repeated 292 times a day."""
    box, cfg = server
    attempts = []

    async def spam(self, srv, session, envelope):
        attempts.append(clock.now)
        return "554 5.7.1 Message rejected"
    monkeypatch.setattr(type(box), "handle_DATA", spam)
    store = AlertStore(tmp_path / "a.db", clock)
    mails = notifier.Notifier(store, cfg)
    store.report_problem("k", "down", 3600, NewMail("Radio", "a@x.it", "DOWN", "b"))
    for _ in range(24 * 12):
        clock.now += 300
        mails.process_once()
    assert 5 < len(attempts) < 30
    assert "rejected" in mails.health.error or not store.pending()


def test_silent_from_the_start_is_still_silence(serve):
    quiet = encode("libmp3lame", "mp3", 0, 3)

    def answer(request):
        request.send_response(200)
        request.end_headers()
        while True:
            for i in range(0, len(quiet), len(quiet) // 30):
                request.wfile.write(quiet[i:i + len(quiet) // 30])
                time.sleep(0.095)
    assert Problem.SILENCE in observe(serve(answer), 16)


def test_pause_requested_by_the_server_is_kept(serve):
    """The request to wait used to be ignored: 7 more requests in 45 s."""
    requests = []

    def answer(request):
        requests.append((time.monotonic(), request.headers["User-Agent"]))
        request.send_response(429 if len(requests) < 3 else 404)
        request.send_header("Retry-After", "6")
        request.send_header("Content-Length", "0")
        request.end_headers()

    worker = StreamWorker(serve(answer), Settings())
    worker.start()
    try:
        assert wait_for(lambda: len(requests) >= 3)
    finally:
        worker.stop()
    # The second request reads the header; the third is the next real attempt.
    assert requests[1][0] - requests[0][0] < 1
    assert requests[2][0] - requests[1][0] >= 6
    assert {agent for _, agent in requests} == {USER_AGENT}


def test_password_in_the_address_stays_out_of_logs_and_messages(serve, caplog):
    def answer(request):
        request.send_response(404)
        request.send_header("Content-Length", "0")
        request.end_headers()

    worker = StreamWorker(serve(answer).replace("://", "://me:hunter2@") + "/live", Settings())
    worker.start()
    try:
        assert wait_for(lambda: worker.error)
    finally:
        worker.stop()
    assert "404" in worker.error and "/live" in worker.error
    assert "hunter2" not in worker.error + caplog.text


@pytest.mark.parametrize("answer_to_question", [
    b"ICY 200 OK\r\n\r\n",
    b"HTTP/1.0 503 Busy\r\nRetry-After: 1" + b"0" * 400 + b"\r\nContent-Length: 0\r\n\r\n",
], ids=["icy", "absurd-pause"])
def test_strange_answer_to_the_retry_question_does_not_end_monitoring(serve, answer_to_question):
    """The thread died, so the stream was reported as down for ever, even after its return."""
    mp3, requests = encode("libmp3lame", "mp3", 3), []

    def answer(request):
        requests.append(1)
        if len(requests) == 1:
            request.send_error(503)
        elif len(requests) == 2:    # the question about Retry-After
            request.wfile.write(answer_to_question)
        else:
            request.send_response(200)
            request.end_headers()
            while True:
                for i in range(0, len(mp3), len(mp3) // 30):
                    request.wfile.write(mp3[i:i + len(mp3) // 30])
                    time.sleep(0.09)

    worker = StreamWorker(serve(answer), Settings())
    worker.start()
    try:
        assert wait_for(lambda: worker.reading().connected)
    finally:
        worker.stop()


@pytest.mark.parametrize("song, station_name", [
    (b"COSA HAI MESSO NEL CAFFE\xb4", "Radio"),
    (b"Pop", "Citt\xe0 FM"),           # HTTP headers are sent in Latin-1
])
def test_text_in_an_old_encoding_does_not_refuse_the_stream(serve, song, station_name):
    """An accent in Latin-1 made the station look down for as long as the song lasted."""
    audio, asked = encode("libmp3lame", "mp3", 3), []
    title = b"StreamTitle='" + song + b"';"
    title += bytes(-len(title) % 16)

    def answer(request):
        asked.append(request.headers["Icy-MetaData"])
        request.send_response(200)
        request.send_header("Content-Type", "audio/mpeg")
        request.send_header("icy-metaint", "4000")
        request.send_header("icy-name", station_name)
        request.end_headers()
        for i in range(200):
            at = i * 4000 % (len(audio) - 4000)
            request.wfile.write(audio[at:at + 4000] + bytes([len(title) // 16]) + title)
            time.sleep(0.05)

    worker = StreamWorker(serve(answer), Settings())
    worker.start()
    try:
        assert wait_for(lambda: worker.reading().loud_total > 1), worker.error
    finally:
        worker.stop()
    assert asked == ["1"]       # the server sent the title because it was asked to
