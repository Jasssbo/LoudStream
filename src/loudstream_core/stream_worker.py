"""Connects to one stream, decodes it and measures it, reconnecting for ever.

Runs in its own thread. Other threads only read :meth:`StreamWorker.reading` and
:meth:`StreamWorker.copy_display`, which are lock-protected copies.
"""

import logging
import math
import threading
import time
import urllib.parse
from dataclasses import dataclass

import av
import numpy as np
from av.audio.resampler import AudioResampler

from .alerts import Reading
from .analyzer import FLOOR_LUFS, AudioAnalyzer
from .privacy import hide_secrets
from .retry_policy import USER_AGENT, RetryPolicy
from .settings import Settings
from .song_title import read_title
from .tls import certificate_problem, ffmpeg_options

log = logging.getLogger(__name__)

WAVEFORM_HISTORY = 2048
SPECTRUM_BINS = 256
SPECTRUM_FLOOR_DB = -80.0
_FFT_SIZE = 2048
_SPECTRUM_INTERVAL_SEC = 0.20
_CHUNK_SEC = 0.1
_TITLE_EVERY_SEC = 2.0

_STABLE_CONNECTION_SEC = 10.0
_FALLBACK_WAIT_SEC = 30.0

# FFmpeg's socket timeouts see only a silent network. These also end a connection on which data
# arrives but no audio comes out, e.g. after the encoder was replaced by another codec.
_OPEN_TIMEOUT_SEC = 20.0
_READ_TIMEOUT_SEC = 25.0
_UNDECODABLE_SEC = 5.0
_LATE_SEC = 45.0        # beyond its own limit, a thread this late is stuck in a library or the system

# Segmented formats deliver many seconds at once and then nothing. Received audio counts as
# lasting for its playing time, up to this limit.
_SEGMENTED_FORMATS = {"hls", "dash"}
_MAX_AHEAD_SEC = 20.0

# Shorter sounds are clicks or beeps, and do not end a silence
_BLIP_SEC = 1.0

_STREAM_OPTIONS = {
    "user_agent": USER_AGENT,
    "timeout": "15000000",      # µs
    "rw_timeout": "15000000",
    # FFmpeg's own reconnection is left off: it would hide the drops that alerts must count.
    "protocol_whitelist": "http,https,tcp,tls,crypto,data",
}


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
        self.shown = True             # waveform and spectrum cost time, and only a window needs them
        self._was_shown = True
        self._clock, self._open = clock, open_stream
        self._retry = RetryPolicy(url)
        self._stop = threading.Event()
        self._live_since: float | None = None   # first audio of the current connection
        self._thread: threading.Thread | None = None
        self.answered_at: float | None = None   # last time the server refused: it can be reached
        self._due = math.inf        # when the thread shows itself again at the latest
        self._lock = threading.Lock()
        # Shared with other threads, guarded by _lock
        self._connected = False
        self._last_audio: float | None = None
        self._silent_sec = 0.0
        self._loud_total = 0.0
        self._dead_channel, self._dead_sec = "", 0.0
        self._failed_at: float | None = None
        self._levels = Levels()
        self._error = ""
        self._title: str | None = None
        self._version = 0
        self._shown_wave = np.zeros((2, WAVEFORM_HISTORY), np.float32)
        self._shown_spec = np.full((2, SPECTRUM_BINS), SPECTRUM_FLOOR_DB, np.float32)
        self.sample_rate = 48000
        self._reset_dsp(48000)

    # ── control ──────────────────────────────────────────────────────────────
    def start(self, delay: float = 0.0) -> None:
        self._expect(delay)
        self._thread = threading.Thread(target=self._run, args=(delay,), name="stream", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Returns immediately; a thread blocked on the network ends at its timeout."""
        self._stop.set()

    def join(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)

    def _expect(self, seconds: float) -> None:
        self._due = self._clock() + seconds + _LATE_SEC

    @property
    def failure(self) -> str:
        """"stopped" or "hangs" if the thread no longer does its work, otherwise empty."""
        if self._thread is None or self._stop.is_set():
            return ""
        if not self._thread.is_alive():
            return "stopped"
        return "hangs" if self._clock() > self._due else ""

    def replacement(self) -> "StreamWorker":
        """A new worker that knows what was received, so that no outage is invented or forgotten."""
        new = StreamWorker(self.url, self.settings, self._clock, self._open)
        new.resume_from(self.reading(), self.answered_at)
        new.shown, new._version = self.shown, self._version
        new._error = "The receiver failed inside LoudStream and was started again"
        return new

    def resume_from(self, reading: Reading, answered_at: float | None) -> None:
        """Before the start: go on from what another worker has received."""
        self._last_audio, self._loud_total = reading.last_audio, reading.loud_total
        self._failed_at, self.answered_at = reading.failed_at, answered_at
        self._dead_channel, self._dead_sec = reading.dead_channel, reading.dead_sec

    # ── results ──────────────────────────────────────────────────────────────
    def reading(self) -> Reading:
        with self._lock:
            return Reading(self._connected, self._last_audio, self._silent_sec, self._loud_total,
                           self._failed_at, self._dead_channel, self._dead_sec)

    @property
    def levels(self) -> Levels:
        with self._lock:
            return self._levels

    @property
    def error(self) -> str:
        with self._lock:
            return self._error

    @property
    def title(self) -> str | None:
        """The current song. Empty if the station sends none, None while it is not known."""
        with self._lock:
            return self._title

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
        logged = ""
        asked_about = certificate = ""      # ask the server once per kind of error, not per retry
        self._stop.wait(delay)
        started = self._clock()
        while not self._stop.is_set():
            self._live_since = error = None
            self._expect(_OPEN_TIMEOUT_SEC)
            try:
                self._receive()
                message = "The server ended the stream"
            except Exception as exc:
                # While a title is read, PyAV may add what FFmpeg logged about another stream
                text = str(exc).partition("; last error log:")[0]
                error, message = exc, hide_secrets(text) or type(exc).__name__
                self._expect(_OPEN_TIMEOUT_SEC)     # the server may be asked about its certificate
                if self._live_since is not None:
                    asked_about = ""
                elif self.url.lower().startswith("https:") and not isinstance(
                        exc, (av.HTTPClientError, av.HTTPServerError)):
                    if message != asked_about:
                        asked_about, certificate = message, certificate_problem(self.url)
                    message = certificate or message
            if self._stop.is_set():
                break
            now = self._clock()
            if isinstance(error, (av.HTTPClientError, av.HTTPServerError)):
                self.answered_at = now
            with self._lock:
                self._connected = False
                self._title = None
                self._error = message
                self._failed_at = now
                last_audio = self._last_audio
            # Only a connection that lasted earns a fresh start of the retry schedule.
            if self._live_since is not None and self._heard_at - self._live_since >= _STABLE_CONNECTION_SEC:
                self._retry.connected()
            down_for = now - (last_audio if last_audio is not None else started)
            try:
                wait = self._retry.wait_after(error, down_for, self.settings.alert_confirm_seconds)
            except Exception as exc:    # this thread must never end by itself; the text may hold a login
                log.error("Could not plan the next attempt: %s", type(exc).__name__)
                wait = _FALLBACK_WAIT_SEC
            if message != logged or self._live_since is not None:  # not once per retry, for days
                logged = message
                log.warning("%s: %s; retrying", urllib.parse.urlsplit(self.url).hostname, message)
            self._expect(wait)
            self._stop.wait(wait)
        with self._lock:
            self._connected = False

    def _receive(self) -> None:
        """Decode and measure until the connection ends."""
        cfg = self.settings
        try:
            # Many stations send song titles in Latin-1. PyAV refuses those unless told otherwise.
            container = self._open(
                self.url, timeout=(_OPEN_TIMEOUT_SEC, _READ_TIMEOUT_SEC), metadata_errors="replace",
                options={**_STREAM_OPTIONS, **ffmpeg_options(), "probesize": str(cfg.probesize),
                         "analyzeduration": str(cfg.analyzeduration)})
        except av.ExitError as exc:
            raise TimeoutError("No audio stream found in time") from exc
        with container:
            if not container.streams.audio:
                raise ValueError("No audio in this stream")
            self._segmented = not _SEGMENTED_FORMATS.isdisjoint(container.format.name.split(","))
            source = container.streams.audio[0]
            rate = source.codec_context.sample_rate or 48000
            self._reset_dsp(rate)
            resampler = AudioResampler(format="s16", layout="stereo", rate=rate)
            target = int(rate * _CHUNK_SEC)
            parts: list[np.ndarray] = []
            frames = 0
            damaged_since: float | None = None
            self._title_due = -math.inf
            for packet in self._packets(container, source):
                if self._stop.is_set():
                    return
                self._expect(_READ_TIMEOUT_SEC)
                self._update_title(container)
                try:
                    decoded = [out for frame in packet.decode() for out in resampler.resample(frame)]
                except av.FFmpegError as exc:
                    decoded = []
                    error = exc
                else:
                    error = None
                if decoded:
                    damaged_since = None
                elif damaged_since is None:
                    damaged_since = self._clock()
                elif self._clock() - damaged_since >= _UNDECODABLE_SEC:
                    raise ValueError("The audio data cannot be decoded") from error
                for frame in decoded:
                    parts.append(frame.to_ndarray().reshape(-1, 2))
                    frames += len(parts[-1])
                if frames >= target:
                    self.process(np.concatenate(parts))
                    parts, frames = [], 0
                    if self._live_since is None:
                        self._live_since = self._heard_at

    @staticmethod
    def _packets(container, source):
        try:
            yield from container.demux(source)
        except av.ExitError as exc:
            raise TimeoutError("Connected, but no audio arrived in time") from exc

    def _update_title(self, container) -> None:
        """Only while the stream is shown. Otherwise an old title would look like the current one."""
        if not self.shown:
            title, self._title_due = None, -math.inf
        elif (now := self._clock()) < self._title_due:
            return
        else:
            self._title_due = now + _TITLE_EVERY_SEC
            try:
                title = read_title(container)
            except Exception as exc:        # must never end the connection
                log.debug("Could not read the song title: %s", type(exc).__name__)
                title = None
        with self._lock:
            self._title = title

    # ── measurement ──────────────────────────────────────────────────────────
    def _reset_dsp(self, rate: int) -> None:
        self.analyzer = AudioAnalyzer(rate)
        self._corr = 0.0
        self._recent = np.zeros((_FFT_SIZE, 2), np.int16)
        self._wave = np.zeros((2, WAVEFORM_HISTORY), np.float32)
        self._spec = np.full((2, SPECTRUM_BINS), SPECTRUM_FLOOR_DB, np.float32)
        self._last_fft = -math.inf
        self._loud_run = self._both_run = 0.0
        self._heard_at = 0.0        # when audio was last processed
        self._segmented = False
        with self._lock:
            self.sample_rate = rate
            self._silent_sec = 0.0

    def process(self, pcm: np.ndarray) -> None:
        """Measure a block of ``(frames, 2)`` int16 samples and publish the results."""
        now = self._clock()
        audio = pcm.astype(np.float32) * (1.0 / 32768.0)
        short_term = self.analyzer.process_chunk(audio)
        self._update_correlation(audio)
        shown = self.shown
        if shown:
            self._update_display(pcm, audio, now)
        self._was_shown = shown
        self._heard_at = now
        with self._lock:
            self._connected = True
            self._error = ""
            self._count_silence(len(pcm) / self.analyzer.sample_rate, now)
            self._levels = Levels(short_term, self._corr)
            if shown:
                self._shown_wave[:] = self._wave
                self._shown_spec[:] = self._spec
                self._version += 1

    def _count_silence(self, duration: float, now: float) -> None:
        """Measured in playing time: it must not matter whether audio arrives evenly or in bursts."""
        if self._segmented:
            self._last_audio = min(max(self._last_audio or now, now) + duration, now + _MAX_AHEAD_SEC)
        else:
            self._last_audio = now
        if not self.analyzer.momentary > self.settings.silence_threshold_lufs:  # also true for NaN
            self._loud_run = 0.0
            self._silent_sec += duration
            return
        self._loud_run += duration
        if self._loud_run < _BLIP_SEC:
            self._silent_sec += duration if self._silent_sec else 0.0
        else:
            self._silent_sec = 0.0
        if not self._silent_sec:
            self._loud_total += duration
        self._count_dead_channel(duration)

    def _count_dead_channel(self, duration: float) -> None:
        """Called only while there is sound: silence on both sides is not a missing channel."""
        side = self.analyzer.silent_channel
        if side:
            self._both_run = 0.0
            if side != self._dead_channel:
                self._dead_channel, self._dead_sec = side, 0.0
            self._dead_sec += duration
            return
        self._both_run += duration
        if self._both_run >= _BLIP_SEC:     # a click on the dead side is no signal
            self._dead_channel, self._dead_sec = "", 0.0

    def _update_correlation(self, audio: np.ndarray) -> None:
        left, right = audio[:, 0], audio[:, 1]
        power = math.sqrt(float(np.dot(left, left)) * float(np.dot(right, right)))
        instant = float(np.dot(left, right)) / power if power > 0 else 0.0
        weight = min(len(audio) / self.analyzer.sample_rate, 1.0)  # ~1 s time constant
        self._corr += weight * (instant - self._corr)

    def _update_display(self, pcm: np.ndarray, audio: np.ndarray, now: float) -> None:
        if not self._was_shown:     # what was drawn before is not connected to this audio
            self._wave[:] = 0.0
            self._recent[:] = 0
        self._update_waveform(audio)
        tail = pcm[-_FFT_SIZE:]
        self._recent = np.concatenate((self._recent[len(tail):], tail))
        if now - self._last_fft >= _SPECTRUM_INTERVAL_SEC:
            self._last_fft = now
            self._update_spectrum()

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
