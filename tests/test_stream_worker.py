import random
import time

import numpy as np
import pytest
from fakes import wait_for

from loudstream_core.alerts import AlertPolicy
from loudstream_core.settings import Settings
from loudstream_core.stream_worker import DisplayData, StreamWorker, reconnect_delay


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
        assert wait_for(lambda: worker.levels.correlation > 0.5)  # smoothed, rises after connecting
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
