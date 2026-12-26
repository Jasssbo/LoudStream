---
name: dsp-metering
description: Loudness, correlation, waveform and spectrum calculations. Use when changing analyzer.py, the DSP part of stream_worker.py, standards.json, or any published accuracy claim.
---

# Metering

- K-weighting from ITU-R BS.1770; short-term 3 s and momentary 400 ms windows, ungated, as in EBU Tech 3341. There is no integrated loudness, LRA, sample peak or true peak: do not claim them.
- Tolerance: ±0.1 LU. A 1 kHz stereo sine at -23 dBFS must read -23.0 LUFS.
- References in tests must be **independent** of the code: ITU's printed coefficients or pyloudnorm, never a value the analyzer produced.
- Filter state below 1e-15 is set to zero. Without that, digital silence costs about 14x more CPU (subnormal numbers).
- One NaN sample must not poison the filters.
- `process()` runs every 100 ms for each of up to 124 streams; waveform and spectrum only for the 16 shown. Use NumPy on whole blocks, no Python loop over samples.
- `loudstream_core/__init__.py` limits OpenBLAS to one thread, before NumPy is loaded. With blocks of more than 10,000 frames (88.2 kHz) it otherwise keeps every core busy waiting. Measure processor use also with sample rates other than 44.1 kHz.
- The song title comes from the open connection (`song_title.py`). Never ask the station a second time for it: that counts as a listener, and some stations answer with an advertisement.
- `standards.json`: each entry needs a published source for its target. A codec specification is not a loudness target.

Run `pytest tests/test_analyzer.py tests/test_stream_worker.py`.
