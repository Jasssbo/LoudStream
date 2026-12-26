import os
import random
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest
from fakes import wait_for

from loudstream_core import stream_worker
from loudstream_core.alerts import AlertPolicy, EventKind, StreamAlertState
from loudstream_core.settings import Settings
from loudstream_core.stream_worker import DisplayData, StreamWorker


def test_receives_measures_and_recovers_from_a_real_stream(station):
    worker = StreamWorker(station.url, Settings())
    display = DisplayData.empty()
    worker.start()
    try:
        assert wait_for(lambda: worker.levels.short_term_lufs > -21)
        assert worker.sample_rate == 44100
        assert wait_for(lambda: worker.levels.correlation > 0.5)  # smoothed, rises after connecting
        assert worker.copy_display(display) and np.abs(display.waveform).max() > 0.05

        station.mode = "silence"
        assert wait_for(lambda: worker.reading().silent_sec > 1)

        station.mode = "offline"
        assert wait_for(lambda: not worker.reading().connected)
        assert worker.error

        station.mode = "tone"
        assert wait_for(lambda: worker.reading().connected and worker.reading().silent_sec == 0)
        assert worker.error == ""
    finally:
        worker.stop()
        worker.join(5)
    assert not worker.reading().connected


def test_failure_of_the_retry_rules_does_not_end_monitoring(monkeypatch, caplog):
    monkeypatch.setattr(stream_worker, "_FALLBACK_WAIT_SEC", 0.01, raising=False)
    attempts = []

    def refuse(*args, **kwargs):
        attempts.append(1)
        raise OSError("refused")

    def broken(*args):
        raise RuntimeError("http://me:hunter2@x")
    worker = StreamWorker("http://x", Settings(), open_stream=refuse)
    worker._retry.wait_after = broken
    worker.start()
    try:
        assert wait_for(lambda: len(attempts) > 2, 3)
    finally:
        worker.stop()
        worker.join(5)
    assert "RuntimeError" in caplog.text and "hunter2" not in caplog.text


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


RATE = 48000
TONE = np.column_stack([(8000 * np.sin(np.arange(4800) * 0.13)).astype(np.int16)] * 2)
QUIET = np.zeros_like(TONE)


def feed(worker, pcm, seconds):
    for _ in range(round(seconds * 10)):
        worker.process(pcm)


def test_silence_is_measured_in_playing_time(clock):
    """The clock stands still: a whole HLS segment arrives at once."""
    worker = StreamWorker("http://x", Settings(), clock=clock)
    feed(worker, TONE, 5)
    assert worker.reading().silent_sec == 0 and worker.reading().loud_total == pytest.approx(5, abs=0.1)
    feed(worker, QUIET, 12)
    assert worker.reading().silent_sec == pytest.approx(11.6, abs=0.2)  # 400 ms loudness window


def test_clicks_do_not_interrupt_silence_but_speech_does(clock):
    worker = StreamWorker("http://x", Settings(), clock=clock)
    for _ in range(5):
        feed(worker, QUIET, 4)
        feed(worker, TONE, 0.3)
    assert worker.reading().silent_sec > 20 and worker.reading().loud_total == 0
    feed(worker, TONE, 2)
    assert worker.reading().silent_sec == 0 and worker.reading().loud_total > 0


def test_segmented_audio_lasts_for_its_playing_time(clock):
    worker = StreamWorker("http://x", Settings(), clock=clock)
    worker._segmented = True
    feed(worker, TONE, 12)
    assert worker.reading().last_audio == pytest.approx(clock.now + 12, abs=0.01)
    feed(worker, TONE, 60)
    assert worker.reading().last_audio == clock.now + 20     # never trusted for longer


@pytest.mark.parametrize("level, silent", [(-47, True), (-43, False)])
def test_silence_begins_below_the_level_in_the_readme(clock, level, silent):
    """A 1 kHz stereo sine reads its own peak level in LUFS."""
    sine = 32767 * 10 ** (level / 20) * np.sin(2 * np.pi * 1000 * np.arange(4800) / 48000)
    worker = StreamWorker("http://x", Settings(), clock=clock)
    feed(worker, np.column_stack([sine, sine]).round().astype(np.int16), 12)
    assert worker.analyzer.momentary == pytest.approx(level, abs=0.2)
    assert (worker.reading().silent_sec > 10) == silent


def test_threshold_change_applies_at_once(clock):
    worker = StreamWorker("http://x", Settings(silence_threshold_lufs=-20), clock=clock)
    faint = TONE // 40
    feed(worker, faint, 3)
    assert worker.reading().silent_sec == pytest.approx(3, abs=0.1)
    worker.settings = Settings(silence_threshold_lufs=-60)
    feed(worker, faint, 2)
    assert worker.reading().silent_sec == 0


class Outage:
    """Run the real reconnect loop of a worker against a scripted server, without real time."""

    def __init__(self, clock, ends_at, connect_sec, confirm=30):
        self.clock, self.ends_at, self.connect_sec, self.attempts = clock, ends_at, connect_sec, []
        self.began = clock.now
        self.worker = StreamWorker("http://x", Settings(alert_confirm_seconds=confirm), clock=clock)
        self.rules = StreamAlertState(clock.now, AlertPolicy(confirm_sec=confirm))
        self.kinds = []
        self.worker._stop = self
        self.worker._receive = self._attempt
        self.stopped = False

    def is_set(self): return self.stopped

    def wait(self, seconds):
        """Stands in for threading.Event.wait: time passes while the monitor keeps checking."""
        end = self.clock.now + seconds
        while self.clock.now < end and not self.stopped:
            self.clock.now = min(end, self.clock.now + 0.25)
            self.kinds += [e.kind for e in self.rules.update(self.worker.reading(), self.clock.now)]

    def _attempt(self):
        self.attempts.append(self.clock.now - self.began)
        if self.attempts[-1] < self.ends_at:
            raise OSError("refused")
        self.wait(self.connect_sec)
        for _ in range(self.worker.settings.alert_confirm_seconds + 5):
            self.worker.process(TONE)
            self.wait(1)
        self.stopped = True

    def run(self):
        self.worker._run(0)
        return self


@pytest.mark.parametrize("connect_sec", [0.5, 2])
@pytest.mark.parametrize("seconds", [15, 20, 24, 28, 29])
def test_outages_below_the_limit_are_never_reported(clock, seconds, connect_sec):
    """Up to half of all 20 s outages used to be reported as 30 s."""
    for seed in range(6):
        random.seed(seed)
        clock.now = 1000.0
        assert Outage(clock, seconds, connect_sec).run().kinds == [EventKind.SETTLED]


@pytest.mark.parametrize("confirm", [10, 30, 120])
def test_outages_above_the_limit_are_reported_on_time(clock, confirm):
    for seed in range(6):
        random.seed(seed)
        clock.now = 1000.0
        outage = Outage(clock, confirm + 2, 0.5, confirm).run()
        assert outage.kinds == [EventKind.DOWN, EventKind.RECOVERED]
        assert any(confirm <= at <= confirm + 1.5 for at in outage.attempts)


# ── threads that die or hang ─────────────────────────────────────────────────
def test_dead_thread_is_noticed_and_replaced_with_its_history(station, monkeypatch):
    worker = StreamWorker(station.url, Settings())
    assert worker.failure == ""                 # not started yet
    worker.start()
    assert wait_for(lambda: worker.reading().loud_total > 0.5)
    assert worker.failure == ""

    class Fatal(BaseException):
        pass

    def die(*args):
        raise Fatal
    monkeypatch.setattr(threading, "excepthook", lambda args: None)
    monkeypatch.setattr(worker, "process", die)
    worker._thread.join(5)
    assert worker.failure == "stopped"

    before = worker.reading()
    new = worker.replacement()
    after = new.reading()
    assert (after.last_audio, after.loud_total) == (before.last_audio, before.loud_total)
    assert not after.connected and "started again" in new.error
    new.start()
    try:
        assert wait_for(lambda: new.reading().loud_total > before.loud_total and new.error == "")
    finally:
        new.stop()
        new.join(5)


def test_hanging_thread_is_noticed_but_not_a_long_pause(clock):
    entered, release = threading.Event(), threading.Event()

    def hang(*args, **kwargs):
        entered.set()
        release.wait(20)
        raise OSError("refused")
    worker = StreamWorker("http://x", Settings(), clock=clock, open_stream=hang)
    worker._retry.wait_after = lambda *args: 300
    worker.start()
    try:
        assert entered.wait(3)
        clock.now += 30
        assert worker.failure == ""             # connecting may take a while
        clock.now += 300
        assert worker.failure == "hangs"
        release.set()
        assert wait_for(lambda: worker.error, 3)
        assert wait_for(lambda: worker.failure == "", 3)
        clock.now += 299                        # the pause before the next attempt
        assert worker.failure == ""
    finally:
        release.set()
        worker.stop()
        worker.join(5)
    assert worker.failure == ""                 # ended on purpose


def test_time_of_a_silent_channel_is_measured():
    worker = StreamWorker("http://x", Settings())
    tone = (3000 * np.sin(2 * np.pi * 1000 * np.arange(4800) / 48000)).astype(np.int16)
    none = np.zeros_like(tone)

    def play(seconds, left, right):
        for _ in range(round(seconds * 10)):
            worker.process(np.column_stack([left, right]))
        reading = worker.reading()
        return reading.dead_channel, round(reading.dead_sec)
    assert play(5, tone, tone) == ("", 0)
    assert play(20, tone, none)[0] == "right"
    assert worker.reading().dead_sec == pytest.approx(20, abs=0.6)
    assert play(5, none, none)[0] == "right"            # a pause proves nothing
    assert worker.reading().dead_sec == pytest.approx(20, abs=1)
    assert worker.replacement().reading().dead_sec == worker.reading().dead_sec
    assert play(3, tone, tone) == ("", 0)


def test_an_answer_of_the_server_is_told_from_a_dead_connection(serve):
    def busy(request):
        request.send_error(503)
    for url, answers in ((serve(busy), True), ("http://127.0.0.1:1/", False)):
        worker = StreamWorker(url, Settings())
        worker.start()
        try:
            # Windows can take many seconds to report a refused connection
            assert wait_for(lambda worker=worker: worker.error, 30)
            assert (worker.answered_at is not None) == answers
        finally:
            worker.stop()


def test_hidden_stream_is_measured_but_not_drawn(clock):
    worker = StreamWorker("http://x.test/", Settings(), clock)
    sound = (np.random.default_rng(1).normal(0, 3000, (4800, 2))).astype(np.int16)
    worker.shown = False
    display = DisplayData.empty()
    for _ in range(20):
        clock.now += 0.1
        worker.process(sound)
    assert worker.levels.short_term_lufs > -40 and worker.reading().loud_total > 1
    assert not worker.copy_display(display)
    worker.shown = True
    clock.now += 1
    worker.process(sound)
    assert worker.copy_display(display) and display.waveform.any() and display.spectrum.max() > -80


def test_large_blocks_do_not_keep_other_cores_busy():
    """Streams of 88.2 kHz have blocks for which OpenBLAS starts threads. They wait by turning in circles."""
    code = """if True:
        import time
        from loudstream_core.settings import Settings       # as in every program: before NumPy
        from loudstream_core.stream_worker import StreamWorker
        import numpy as np
        worker = StreamWorker("http://a/1", Settings())
        worker._reset_dsp(88200)
        pcm = np.random.default_rng(1).normal(0, 3000, (10240, 2)).astype(np.int16)
        worker.process(pcm)
        everything, own, began = time.process_time(), time.thread_time(), time.monotonic()
        while time.monotonic() - began < 1.5:
            worker.process(pcm)
            time.sleep(0.05)
        others = time.process_time() - everything - (time.thread_time() - own)
        print(others / (time.monotonic() - began))
    """
    env = {k: v for k, v in os.environ.items() if k != "OPENBLAS_NUM_THREADS"}
    env["PYTHONPATH"] = str(Path(stream_worker.__file__).parents[1])
    done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
    assert float(done.stdout) < 0.2, done.stderr
