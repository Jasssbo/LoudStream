"""Loudness measurement (ITU-R BS.1770 K-weighting, EBU Tech 3341 windows).

Measures only. Deciding what is an outage belongs to :mod:`loudstream_core.alerts`.
"""

import logging
import math
from collections import deque

import numpy as np
import scipy.signal as sig

log = logging.getLogger(__name__)

FLOOR_LUFS = -70.0
SHORT_TERM_SEC = 3.0
MOMENTARY_SEC = 0.4
# One channel this many times (30 dB) weaker than the other carries noise or crosstalk, no programme
_SILENT_CHANNEL_RATIO = 1000.0

# IIR state decays forever on digital silence. Below ~1e-308 the CPU switches to subnormal
# arithmetic and each chunk costs ~14x more, so state this small is flushed to zero.
_STATE_FLUSH = 1e-15


def _to_lufs(mean_square: float) -> float:
    lufs = -0.691 + 10.0 * math.log10(mean_square + 1e-10)
    return max(FLOOR_LUFS, lufs) if math.isfinite(lufs) else FLOOR_LUFS


class AudioAnalyzer:
    """Streaming short-term (3 s) and momentary (400 ms) loudness of a stereo signal."""

    _COEFFS = {
        48000: {
            "b_hs": np.array([1.53518289, -2.69180403, 1.19842626], dtype=np.float64),
            "a_hs": np.array([1.0, -1.69069959, 0.73250471], dtype=np.float64),
            "b_hp": np.array([0.99504430, -1.99008859, 0.99504430], dtype=np.float64),
            "a_hp": np.array([1.0, -1.99007628, 0.99010090], dtype=np.float64),
        },
        44100: {
            "b_hs": np.array([1.53090959, -2.65116903, 1.16916686], dtype=np.float64),
            "a_hs": np.array([1.0, -1.66375011, 0.71265753], dtype=np.float64),
            "b_hp": np.array([0.99460781, -1.98921562, 0.99460781], dtype=np.float64),
            "a_hp": np.array([1.0, -1.98920104, 0.98923020], dtype=np.float64),
        },
    }

    def __init__(self, sample_rate: int = 48000):
        self.sample_rate = int(sample_rate)
        self._frames_shortterm = int(SHORT_TERM_SEC * self.sample_rate)
        self._frames_momentary = int(MOMENTARY_SEC * self.sample_rate)
        self._init_filters()
        self.reset()

    def _init_filters(self):
        if self.sample_rate in self._COEFFS:
            coeffs = self._COEFFS[self.sample_rate]
            self.b_hs = coeffs["b_hs"].copy()
            self.a_hs = coeffs["a_hs"].copy()
            self.b_hp = coeffs["b_hp"].copy()
            self.a_hp = coeffs["a_hp"].copy()
        else:
            try:
                import pyloudnorm as pyln
                m = pyln.Meter(self.sample_rate)
                self.b_hs = m._filters['high_shelf'].b.copy()
                self.a_hs = m._filters['high_shelf'].a.copy()
                self.b_hp = m._filters['high_pass'].b.copy()
                self.a_hp = m._filters['high_pass'].a.copy()
            except Exception:
                log.warning("No K-weighting for %s Hz; using 48 kHz coefficients", self.sample_rate)
                coeffs = self._COEFFS[48000]
                self.b_hs = coeffs["b_hs"].copy()
                self.a_hs = coeffs["a_hs"].copy()
                self.b_hp = coeffs["b_hp"].copy()
                self.a_hp = coeffs["a_hp"].copy()

    def reset(self) -> None:
        """Forget all audio, for a clean reconnection."""
        self._history: deque[tuple[float, float, int]] = deque()
        self._acc_sum_sq_l = 0.0
        self._acc_sum_sq_r = 0.0
        self._acc_total_frames = 0
        self._chunk_count = 0
        self._zi_hs = np.zeros((2, 2))
        self._zi_hp = np.zeros((2, 2))
        self.short_term = FLOOR_LUFS
        self.momentary = FLOOR_LUFS
        self.silent_channel = ""        # "left" or "right" if only the other one has a signal

    def process_chunk(self, stereo: np.ndarray) -> float:
        """Add ``(frames, 2)`` float samples in [-1, 1]; return the short-term loudness."""
        n_frames = stereo.shape[0]
        if n_frames == 0:
            return self.short_term

        x, self._zi_hs = sig.lfilter(self.b_hs, self.a_hs, stereo.T, axis=1, zi=self._zi_hs)
        x, self._zi_hp = sig.lfilter(self.b_hp, self.a_hp, x, axis=1, zi=self._zi_hp)
        for state in (self._zi_hs, self._zi_hp):
            state[np.abs(state) < _STATE_FLUSH] = 0.0

        sum_sq_l = float(np.dot(x[0], x[0]))
        sum_sq_r = float(np.dot(x[1], x[1]))
        if not math.isfinite(sum_sq_l + sum_sq_r):
            # One NaN/inf sample would otherwise poison the filters until the next reconnection.
            log.warning("Non-finite audio samples; meter reset")
            self.reset()
            return self.short_term

        self._chunk_count += 1
        self._history.append((sum_sq_l, sum_sq_r, n_frames))
        self._acc_sum_sq_l += sum_sq_l
        self._acc_sum_sq_r += sum_sq_r
        self._acc_total_frames += n_frames
        while self._acc_total_frames - self._history[0][2] >= self._frames_shortterm:
            old_l, old_r, old_f = self._history.popleft()
            self._acc_sum_sq_l -= old_l
            self._acc_sum_sq_r -= old_r
            self._acc_total_frames -= old_f

        # A running sum keeps the rounding error of loud audio that has already left the window.
        if self._chunk_count % 100 == 0:
            self._acc_sum_sq_l = sum(h[0] for h in self._history)
            self._acc_sum_sq_r = sum(h[1] for h in self._history)

        total = max(0.0, self._acc_sum_sq_l) + max(0.0, self._acc_sum_sq_r)
        self.short_term = _to_lufs(total / self._acc_total_frames)

        energy_l, energy_r, frames = 0.0, 0.0, 0
        for left, right, count in reversed(self._history):
            energy_l += left
            energy_r += right
            frames += count
            if frames >= self._frames_momentary:
                break
        self.momentary = _to_lufs((energy_l + energy_r) / frames)
        self.silent_channel = ("left" if energy_r > energy_l * _SILENT_CHANNEL_RATIO else
                               "right" if energy_l > energy_r * _SILENT_CHANNEL_RATIO else "")
        return self.short_term
