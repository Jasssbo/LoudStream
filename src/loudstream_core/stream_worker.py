"""Connects to one stream, decodes it and measures it, reconnecting for ever.

Runs in its own thread. Other threads only read :meth:`StreamWorker.reading` and
:meth:`StreamWorker.copy_display`, which are lock-protected copies.
"""

import logging
import math
import random
import threading
import time
import urllib.parse
from dataclasses import dataclass

import av
import numpy as np
from av.audio.resampler import AudioResampler

from .alerts import Reading
from .analyzer import FLOOR_LUFS, AudioAnalyzer
from .settings import Settings

log = logging.getLogger(__name__)

WAVEFORM_HISTORY = 2048
SPECTRUM_BINS = 256
SPECTRUM_FLOOR_DB = -80.0
_FFT_SIZE = 2048
_SPECTRUM_INTERVAL_SEC = 0.20
_CHUNK_SEC = 0.1

# Several quick attempts must fit in the 30 s alert confirmation time. Otherwise the waiting
# itself would turn a one-second glitch into a reported outage.
_RECONNECT_SEC = (1, 2, 5, 5, 5, 10, 30)
_STABLE_CONNECTION_SEC = 10.0

_STREAM_OPTIONS = {
    "timeout": "15000000",      # µs
    "rw_timeout": "15000000",
    # FFmpeg's own reconnection is left off: it would hide the drops that alerts must count.
    "protocol_whitelist": "http,https,tcp,tls,crypto,data",
}


def reconnect_delay(failures: int, rng: random.Random | None = None) -> float:
    """Seconds to wait after the n-th consecutive failure (from 0), spread by ±20%."""
    base = _RECONNECT_SEC[min(failures, len(_RECONNECT_SEC) - 1)]
    return base * (rng or random).uniform(0.8, 1.2)


_fft_cache: dict[int, tuple[np.ndarray, np.ndarray, np.ndarray]] = {}


def fft_tables(sample_rate: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(window, FFT bin of each display point, log10 frequency of each display point)."""
    if sample_rate not in _fft_cache:
        window = np.hanning(_FFT_SIZE).astype(np.float32)
        freqs = np.logspace(np.log10(20), np.log10(20000), SPECTRUM_BINS)
        bins = np.clip((freqs / (sample_rate / _FFT_SIZE)).astype(int), 0, _FFT_SIZE // 2)
        _fft_cache[sample_rate] = (window, bins, np.log10(freqs).astype(np.float32))
    return _fft_cache[sample_rate]


@dataclass
class DisplayData:
    """Buffers owned by the reader and filled in place by :meth:`StreamWorker.copy_display`."""

    waveform: np.ndarray
    spectrum: np.ndarray
    spectrum_x: np.ndarray
    version: int = 0

    @classmethod
    def empty(cls) -> "DisplayData":
        return cls(np.zeros((2, WAVEFORM_HISTORY), np.float32),
                   np.full((2, SPECTRUM_BINS), SPECTRUM_FLOOR_DB, np.float32), fft_tables(48000)[2])


@dataclass(frozen=True)
class Levels:
    short_term_lufs: float = FLOOR_LUFS
    correlation: float = 0.0


class StreamWorker:
    def __init__(self, url: str, settings: Settings, clock=time.monotonic, open_stream=av.open):
        self.url = url
        self.settings = settings      # replaced as a whole when options change
        self._clock, self._open = clock, open_stream
        self._stop = threading.Event()
        self._live_since: float | None = None   # first audio of the current connection
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        # Shared with other threads, guarded by _lock
        self._connected = False
        self._last_audio: float | None = None
        self._momentary = FLOOR_LUFS
        self._levels = Levels()
        self._error = ""
        self._version = 0
        self._shown_wave = np.zeros((2, WAVEFORM_HISTORY), np.float32)
        self._shown_spec = np.full((2, SPECTRUM_BINS), SPECTRUM_FLOOR_DB, np.float32)
        self.sample_rate = 48000
        self._reset_dsp(48000)

    # ── control ──────────────────────────────────────────────────────────────
    def start(self, delay: float = 0.0) -> None:
        self._thread = threading.Thread(target=self._run, args=(delay,), name="stream", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Returns immediately; a thread blocked on the network ends at its timeout."""
        self._stop.set()

    def join(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)

    # ── results ──────────────────────────────────────────────────────────────
    def reading(self) -> Reading:
        with self._lock:
            return Reading(self._connected, self._last_audio, self._momentary)

    @property
    def levels(self) -> Levels:
        with self._lock:
            return self._levels

    @property
    def error(self) -> str:
        with self._lock:
            return self._error

    def copy_display(self, into: DisplayData) -> bool:
        """Copy waveform and spectrum if they changed since the last call."""
        with self._lock:
            if into.version == self._version:
                return False
            into.waveform[:] = self._shown_wave
            into.spectrum[:] = self._shown_spec
            into.spectrum_x = fft_tables(self.sample_rate)[2]
            into.version = self._version
            return True

    # ── connection ───────────────────────────────────────────────────────────
    def _run(self, delay: float) -> None:
        failures, logged = 0, ""
        self._stop.wait(delay)
        while not self._stop.is_set():
            self._live_since = None
            try:
                self._receive()
                message = "The server ended the stream"
            except Exception as exc:
                message = str(exc) or type(exc).__name__
            if self._stop.is_set():
                break
            with self._lock:
                self._connected = False
                self._error = message
                last_audio = self._last_audio
            # Only a connection that lasted earns a fresh start of the retry schedule.
            if self._live_since is not None and last_audio - self._live_since >= _STABLE_CONNECTION_SEC:
                failures = 0
            wait = reconnect_delay(failures)
            if message != logged or self._live_since is not None:  # not once per retry, for days
                logged = message
                log.warning("%s: %s; retrying", urllib.parse.urlsplit(self.url).hostname, message)
            failures += 1
            self._stop.wait(wait)
        with self._lock:
            self._connected = False

    def _receive(self) -> None:
        """Decode and measure until the connection ends."""
        cfg = self.settings
        with self._open(self.url, options={
                **_STREAM_OPTIONS, "probesize": str(cfg.probesize),
                "analyzeduration": str(cfg.analyzeduration)}) as container:
            if not container.streams.audio:
                raise ValueError("No audio in this stream")
            source = container.streams.audio[0]
            rate = source.codec_context.sample_rate or 48000
            self._reset_dsp(rate)
            resampler = AudioResampler(format="s16", layout="stereo", rate=rate)
            target = int(rate * _CHUNK_SEC)
            parts: list[np.ndarray] = []
            frames = 0
            for packet in container.demux(source):
                if self._stop.is_set():
                    return
                try:
                    decoded = [out for frame in packet.decode() for out in resampler.resample(frame)]
                except av.FFmpegError:
                    continue  # damaged packet; if all are damaged the stream is reported as stalled
                for frame in decoded:
                    parts.append(frame.to_ndarray().reshape(-1, 2))
                    frames += len(parts[-1])
                if frames >= target:
                    self.process(np.concatenate(parts))
                    parts, frames = [], 0
                    if self._live_since is None:
                        self._live_since = self._last_audio

    # ── measurement ──────────────────────────────────────────────────────────
    def _reset_dsp(self, rate: int) -> None:
        self.analyzer = AudioAnalyzer(rate)
        self._corr = 0.0
        self._recent = np.zeros((_FFT_SIZE, 2), np.int16)
        self._wave = np.zeros((2, WAVEFORM_HISTORY), np.float32)
        self._spec = np.full((2, SPECTRUM_BINS), SPECTRUM_FLOOR_DB, np.float32)
        self._last_fft = -math.inf
        with self._lock:
            self.sample_rate = rate

    def process(self, pcm: np.ndarray) -> None:
        """Measure a block of ``(frames, 2)`` int16 samples and publish the results."""
        now = self._clock()
        audio = pcm.astype(np.float32) * (1.0 / 32768.0)
        short_term = self.analyzer.process_chunk(audio)
        self._update_correlation(audio)
        self._update_waveform(audio)
        tail = pcm[-_FFT_SIZE:]
        self._recent = np.concatenate((self._recent[len(tail):], tail))
        if now - self._last_fft >= _SPECTRUM_INTERVAL_SEC:
            self._last_fft = now
            self._update_spectrum()
        with self._lock:
            self._connected = True
            self._error = ""
            self._last_audio = now
            self._momentary = self.analyzer.momentary
            self._levels = Levels(short_term, self._corr)
            self._shown_wave[:] = self._wave
            self._shown_spec[:] = self._spec
            self._version += 1

    def _update_correlation(self, audio: np.ndarray) -> None:
        left, right = audio[:, 0], audio[:, 1]
        power = math.sqrt(float(np.dot(left, left)) * float(np.dot(right, right)))
        instant = float(np.dot(left, right)) / power if power > 0 else 0.0
        weight = min(len(audio) / self.analyzer.sample_rate, 1.0)  # ~1 s time constant
        self._corr += weight * (instant - self._corr)

    def _update_waveform(self, audio: np.ndarray) -> None:
        block = max(8, self.settings.waveform_smooth * 16)
        count = min(len(audio) // block, WAVEFORM_HISTORY // 2)
        if not count:
            return
        peaks = np.abs(audio[-count * block:]).reshape(count, block, 2).max(axis=1).T
        self._wave[:, :-2 * count] = self._wave[:, 2 * count:].copy()
        self._wave[:, -2 * count::2] = peaks
        self._wave[:, -2 * count + 1::2] = -peaks

    def _update_spectrum(self) -> None:
        window, bins, _ = fft_tables(self.analyzer.sample_rate)
        samples = self._recent.T.astype(np.float32) * (1.0 / 32768.0)
        magnitude = np.abs(np.fft.rfft(samples * window, axis=1))[:, bins] / _FFT_SIZE
        self._spec = np.clip(20.0 * np.log10(magnitude + 1e-10), SPECTRUM_FLOOR_DB, 0).astype(np.float32)
