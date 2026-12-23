import http.server
import io
import random
import threading
import time
import wave

import numpy as np
import pytest

from loudstream_core.alerts import AlertPolicy
from loudstream_core.settings import Settings
from loudstream_core.stream_worker import DisplayData, StreamWorker, reconnect_delay


def wav(level, seconds=600, rate=44100):
    """A WAV header announcing a long stream, and one second of tone."""
    t = np.arange(rate) / rate
    x = (level * 32767 * np.sin(2 * np.pi * 1000 * t)).astype("<i2")
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams((2, 2, rate, 0, "NONE", ""))
        w.writeframes(np.column_stack([x, x]).tobytes())
    data = bytearray(out.getvalue())
    data[4:8] = data[40:44] = (rate * 4 * seconds).to_bytes(4, "little")
    return bytes(data)


class Station:
    """A local radio station whose signal can be switched while it is being received."""

    def __init__(self):
        self.mode, self.connections = "tone", 0
        station = self
        head, tone, quiet = wav(0.1)[:44], wav(0.1)[44:], wav(0.0)[44:]

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                station.connections += 1
                if station.mode == "offline":
                    return self.send_error(503)
                self.send_response(200)
                self.send_header("Content-Type", "audio/wav")
                self.end_headers()
                step = 44100 * 4 // 20
                try:
                    self.wfile.write(head)
                    i = 0
                    while station.mode != "offline":
                        if station.mode != "stall":
                            source = tone if station.mode == "tone" else quiet
                            at = i % 20 * step
                            self.wfile.write(source[at:at + step])
                            i += 1
                        time.sleep(0.05 if i > 40 else 0)
                except OSError:
                    pass

            def log_message(self, *args): pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}/live"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.mode = "offline"
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def station():
    s = Station()
    yield s
    s.close()


def wait_for(condition, timeout=12):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.05)
    return False


def test_quick_retries_fit_into_the_confirmation_time():
    """The old schedule (10 s, then 30 s) turned a short glitch into a reported outage."""
    rng = random.Random(1)
    for _ in range(100):
        waits = [reconnect_delay(n, rng) for n in range(5)]
        assert sum(waits) < AlertPolicy().confirm_sec
    assert reconnect_delay(0) < 1.5 and reconnect_delay(99) > 20


def test_receives_measures_and_recovers_from_a_real_stream(station):
    worker = StreamWorker(station.url, Settings())
    display = DisplayData.empty()
    worker.start()
    try:
        assert wait_for(lambda: worker.levels.short_term_lufs > -21)
        assert worker.sample_rate == 44100
        assert worker.levels.correlation > 0.5
        assert worker.copy_display(display) and np.abs(display.waveform).max() > 0.05

        station.mode = "silence"
        assert wait_for(lambda: worker.reading().momentary_lufs < -60)

        station.mode = "offline"
        assert wait_for(lambda: not worker.reading().connected)
        assert worker.error

        station.mode = "tone"
        assert wait_for(lambda: worker.reading().connected and worker.reading().momentary_lufs > -30)
        assert worker.error == ""
    finally:
        worker.stop()
        worker.join(5)
    assert not worker.reading().connected


def test_stalled_stream_stops_updating(station):
    worker = StreamWorker(station.url, Settings())
    worker.start()
    try:
        assert wait_for(lambda: worker.reading().connected)
        station.mode = "stall"
        time.sleep(1.5)
        before = worker.reading().last_audio
        time.sleep(1)
        assert worker.reading().last_audio == before
    finally:
        station.mode = "offline"
        worker.stop()
        worker.join(5)


def test_waveform_scrolls_and_is_symmetric(clock):
    worker = StreamWorker("http://x", Settings(), clock=clock)
    pcm = np.full((4800, 2), 16384, np.int16)
    worker.process(pcm)
    shown = worker._shown_wave
    assert shown[0, -2:] == pytest.approx([0.5, -0.5])
    assert shown[0, 0] == 0
    for _ in range(30):
        worker.process(pcm)
    assert np.abs(worker._shown_wave).min() == pytest.approx(0.5)


def test_correlation_sign(clock):
    x = (np.random.default_rng(1).standard_normal(4800) * 3000).astype(np.int16)
    for sign in (1, -1):
        worker = StreamWorker("http://x", Settings(), clock=clock)
        for _ in range(60):
            worker.process(np.column_stack([x, sign * x]))
        assert worker.levels.correlation == pytest.approx(sign, abs=0.02)
