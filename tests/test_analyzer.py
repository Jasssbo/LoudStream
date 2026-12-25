import math
import time

import numpy as np
import pyloudnorm
import pytest
import scipy.signal as sig

from loudstream_core.analyzer import AudioAnalyzer


def tone(level_db, seconds, rate=48000, freq=1000.0, right=1.0):
    t = np.arange(int(rate * seconds)) / rate
    x = 10 ** (level_db / 20) * np.sin(2 * np.pi * freq * t)
    return np.column_stack([x, right * x]).astype(np.float32)


def feed(analyzer, audio):
    step = analyzer.sample_rate // 10
    for i in range(0, len(audio), step):
        analyzer.process_chunk(audio[i:i + step])
    return analyzer.short_term


def itu_loudness(audio):
    """Independent reference: the 48 kHz coefficients printed in ITU-R BS.1770, last 3 s."""
    y = sig.lfilter([1.53512485958697, -2.69169618940638, 1.19839281085285],
                    [1, -1.69065929318241, 0.73248077421585], audio, axis=0)
    y = sig.lfilter([1, -2, 1], [1, -1.99004745483398, 0.99007225036621], y, axis=0)[-3 * 48000:]
    return -0.691 + 10 * math.log10((y ** 2).mean(axis=0).sum())


@pytest.mark.parametrize("rate", [22050, 32000, 44100, 48000, 96000])
@pytest.mark.parametrize("level", [-23.0, -33.0])
def test_ebu_3341_stereo_tone_reads_its_level(rate, level):
    """EBU Tech 3341: a 1 kHz stereo sine at -23 dBFS must read -23.0 ±0.1 LUFS."""
    assert feed(AudioAnalyzer(rate), tone(level, 4, rate)) == pytest.approx(level, abs=0.1)


@pytest.mark.parametrize("freq", [60, 200, 1000, 4000, 10000])
def test_matches_itu_coefficients(freq):
    audio = tone(-20, 4, freq=freq)
    assert feed(AudioAnalyzer(), audio) == pytest.approx(itu_loudness(audio), abs=0.1)


def test_noise_matches_itu_and_pyloudnorm():
    audio = (np.random.default_rng(1).standard_normal((48000 * 4, 2)) * 0.05).astype(np.float32)
    measured = feed(AudioAnalyzer(), audio)
    assert measured == pytest.approx(itu_loudness(audio), abs=0.1)
    assert measured == pytest.approx(pyloudnorm.Meter(48000).integrated_loudness(audio), abs=0.1)


def test_different_channels_for_a_long_time():
    """The running sums are renewed every 100 blocks: also for each channel from its own history."""
    audio = tone(-20, 12, right=0.3)
    assert feed(AudioAnalyzer(), audio) == pytest.approx(itu_loudness(audio), abs=0.1)


def test_antiphase_is_as_loud_as_in_phase():
    assert feed(AudioAnalyzer(), tone(-20, 4, right=-1.0)) == pytest.approx(-20, abs=0.1)


def test_momentary_reacts_in_400_ms_while_short_term_still_holds():
    a = AudioAnalyzer()
    feed(a, tone(-18, 4))
    feed(a, np.zeros((24000, 2), np.float32))
    assert a.momentary < -60
    assert a.short_term > -25


def test_loud_audio_leaves_no_residue_after_silence():
    a = AudioAnalyzer()
    feed(a, tone(0, 4))
    feed(a, np.zeros((48000 * 13, 2), np.float32))
    assert a.short_term == -70.0


def test_nan_sample_does_not_poison_the_meter():
    a = AudioAnalyzer()
    bad = tone(-20, 0.1)
    bad[5] = np.nan
    a.process_chunk(bad)
    assert feed(a, tone(-20, 4)) == pytest.approx(-20, abs=0.1)


def test_digital_silence_costs_no_more_than_audio():
    """Subnormal filter state made silent streams ~14x slower."""
    def median_cost(chunk):
        a, costs = AudioAnalyzer(), []
        feed(a, tone(-10, 1))
        for _ in range(300):
            start = time.perf_counter()
            a.process_chunk(chunk)
            costs.append(time.perf_counter() - start)
        return np.median(costs[100:])
    loud, silent = tone(-18, 0.1), np.zeros((4800, 2), np.float32)
    assert median_cost(silent) < 3 * median_cost(loud)


def test_memory_stays_bounded():
    a = AudioAnalyzer()
    for _ in range(5000):
        a.process_chunk(np.zeros((4800, 2), np.float32))
    assert len(a._history) <= 31


@pytest.mark.parametrize("left, right, expected", [
    (0.1, 0.0, "right"), (0.0, 0.1, "left"),
    (0.1, 0.002, "right"),      # 34 dB below: the noise of a broken cable
    (0.1, 0.01, ""),            # 20 dB below: unusual, but there is a signal
    (0.1, 0.1, ""), (0.0, 0.0, "")])
def test_silent_channel(left, right, expected):
    meter = AudioAnalyzer(48000)
    tone = np.sin(2 * np.pi * 1000 * np.arange(48000) / 48000)
    meter.process_chunk(np.column_stack([left * tone, right * tone]).astype(np.float32))
    assert meter.silent_channel == expected
