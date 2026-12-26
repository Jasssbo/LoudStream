# LoudStream

Real-time monitor for up to 124 HTTP audio streams (MP3/AAC), made for radio and web radio.
It shows waveform, spectrum, short-term loudness and stereo correlation for each stream, and sends an email when a stream goes down, falls silent or becomes unstable.

![Python](https://img.shields.io/badge/Python-3.12+-blue.svg)
![Version](https://img.shields.io/badge/Version-1.2-orange.svg)
![Platform](https://img.shields.io/badge/Platform-Windows-lightgrey.svg)
![Platform](https://img.shields.io/badge/Platform-Linux-lightgrey.svg)
![License](https://img.shields.io/badge/License-GPLv3-blue.svg)

**[Quick guide](docs/GUIDE.md)** · [Changelog](CHANGELOG.md) · [Security](SECURITY.md)

---

## Features

- **Up to 124 stereo streams at once**, 16 on each page, loaded from CSV presets. Files saved by Excel with `;` work too, and every row that cannot be used is reported.
- **Short-term loudness** (3 s, LUFS) with ITU-R BS.1770 K-weighting, coloured against a selectable target (EBU R128, AES77, Spotify, YouTube and others).
- **Stereo correlation**, waveform and a 256-point logarithmic spectrum (20 Hz to 20 kHz).
- **Outage, silence and instability alerts** by email, described below.
- **Overview** of all streams on one screen: name, level and a small fader for each, yellow or red if there is a problem, with the details of a stream one click away.
- **Any number of windows, or none**: monitoring is a program of its own, `LoudStreamHeadless`. Windows only show and control it.
- **Audio preview** of any stream through `ffplay`.
- **Secrets in stream addresses** (logins, `?token=…` and similar) are left out of emails, logs and the window. A key that is part of the path cannot be recognised.
- **Protected SMTP password**: Windows DPAPI, or the system keyring on Linux. If neither works, LoudStream asks before saving it unencrypted.

## Alerts

> **Alerts are sent only while LoudStream is monitoring**: with a window open, or without one if **Go on without a window** is on. If the PC is off or without a connection, nobody can be told until it returns.

### Unattended PC (Windows installer)

Turn on **Options → Keep LoudStream running**. A small second program, `LoudStreamWatchdog.exe`, then

- starts LoudStream within about two minutes after login, with the streams that were open last;
- starts it again if it has crashed or no longer checks the streams for a minute;
- tells the *global recipients* from when to when nothing was monitored, or that LoudStream does not start. If it keeps crashing, the third email is the last until it has run for 15 minutes.

If you close LoudStream yourself, the watchdog closes too, and both stay closed until you open LoudStream or log in again. After an update, open LoudStream once: monitoring and the watchdog start again only then. For a PC that must recover from a power cut alone, also turn on automatic login in Windows, preferably for a user without administrator rights. No external service is involved.

### Without a window

`LoudStreamHeadless` (`LoudStreamHeadless.exe` on Windows) monitors and sends emails without a window and without Qt. It uses the settings and presets of the window. A window starts it if it does not run yet. To keep it running without one, turn on **Options → Go on without a window**, or start it directly; the steps are in the [guide](docs/GUIDE.md#5-without-a-window).

Windows connect to it and can be opened, closed or crash without interrupting the monitoring. Streams and options changed in one window appear in all others. Only programs of the same user on the same PC can connect.

| Situation | What you receive |
| :--- | :--- |
| Problem lasting 30 s without interruption | One "down" email with the reason |
| Stream keeps going up and down | One "unstable" email at the third drop |
| Good audio for 30 s after either of these | One "recovered" email with the duration |
| Still down after the repeat time (default 60 min) | A reminder |
| One stereo channel silent for 60 s while the other has sound | One "channel silent" email, and one when both are back for 30 s |
| Short glitches | Nothing; they are written to the log |

A problem is: disconnected, connected without audio data for 10 s, or below the silence threshold (default -45 LUFS) for 10 s. Shorter pauses and single clicks do not count. The 30 seconds are counted from the start of the problem and can be changed in Options.

- A channel counts as silent if it is at least 30 dB below the other one. Mono streams are not affected. If a station uses only one side on purpose, turn the check off in Options; it applies to all streams.
- Emails are stored on disk until the mail server accepts them, retried for up to 24 hours, and survive a restart.
- Streams that fail together share one email if they have the same recipients.
- If neither the streams nor the mail server can be reached, the monitoring PC is offline. The stations are not blamed: the global recipients get one email when the connection is back.
- If the mail server is in the local network, it also answers without internet. Then streams of at least two outside servers that disappear together, without any answer, mean the same. The global recipients are told at once, and stations still down afterwards get their own alert. Without global recipients every station is told directly.
- An outage shorter than the limit is not reported, even if it ended between two connection attempts.
- Servers are treated with care. A refused stream (wrong login, not found) is retried quickly at first, then at most every 5 minutes; a `Retry-After` request is followed for up to 5 minutes. So a corrected stream can take 5 minutes to be noticed.
- LoudStream identifies itself as `LoudStream/<version>`, so a station can leave it out of its audience figures. Each stream uses one listener connection and its full bitrate.
- The certificate of an HTTPS stream must be valid: an expired, self-signed or wrong one is reported as "disconnected", with the reason. A private certificate authority must be installed in the system. For HLS this covers the playlist, not the audio segments.
- With a full disk, alerts continue from memory and the window shows a warning.
- Several LoudStream instances on the same user account do not send the same alert twice.
- If emails cannot be delivered, the window says so in red.
- If the receiver of one stream or the email sender dies or hangs inside LoudStream, only that part is replaced. Streams are received in separate processes, up to 32 in each; one that crashes is replaced, and the window goes on. If the alert storage no longer answers, the window says so and the watchdog, if it is on, restarts LoudStream.
- If the monitoring program itself crashes, an open window starts it again within seconds, with the same streams. Meanwhile no stream is shown as green.

Choose the values for your programme: 30 seconds of very quiet music is reported as silence, and a stream that alternates 40 s down and 40 s up sends an email each time.

---

## Architecture

```text
stream_worker -> analyzer -> alerts -> notifier -> SMTP
                                 \        |
                                  \     store (SQLite)
                                   v
                 monitor (joins all of them, own thread)
                                   |
              service (in LoudStreamHeadless.py)
                                   |  local connection
             windows (LoudStream.py, PyQt6), any number
```

`receivers` runs the stream workers in child processes, so that all processor cores are used. The monitoring core in `src/loudstream_core/` does not depend on the window. Alerts keep working while the window is busy or minimised, and each module is tested on its own.

## Measured accuracy

`tests/test_analyzer.py` compares the meter with an independent calculation using the coefficients printed in ITU-R BS.1770. The tolerance is ±0.1 LU, as in EBU Tech 3341.

| Signal (stereo, 48 kHz) | ITU reference | LoudStream | Difference |
| :--- | :---: | :---: | :---: |
| 1 kHz sine, -23 dBFS | -22.99 | -23.04 | 0.04 LU |
| 1 kHz sine, -33 dBFS | -32.99 | -33.04 | 0.04 LU |
| 1 kHz, left and right in opposite phase, -20 dBFS | -19.99 | -20.04 | 0.04 LU |
| 100 Hz sine, -20 dBFS | -21.82 | -21.86 | 0.04 LU |
| 10 kHz sine, -20 dBFS | -16.65 | -16.69 | 0.04 LU |
| White noise | -19.89 | -19.93 | 0.04 LU |

LoudStream does not measure integrated loudness, loudness range or peaks, and is not a certified EBU Mode meter.

```bash
pip install --require-hashes -r requirements.lock
pytest
```

The tests also run the real window against a local radio station and a local mail server.

---

## Project Structure

```text
LoudStream/
├── AGENTS.md, .agents/skills/    # guidance for AI coding agents
├── src/
│   ├── LoudStream.py             # a window
│   ├── LoudStreamHeadless.py     # start here: the monitoring
│   ├── LoudStreamWatchdog.py     # starts LoudStream again if it stops
│   ├── loudstream_gui/           # PyQt6 widgets
│   ├── loudstream_core/          # monitoring core, no GUI
│   ├── requirements.txt
│   └── customization/            # shipped defaults: standards.json, Default.csv
├── requirements.lock             # exact versions for tests and builds, Python 3.12
├── tests/
└── Windows/                      # PyInstaller spec, Inno Setup script, ffmpeg_bin/
```

User data (presets, settings, unsent alerts, logs) is in `%LOCALAPPDATA%\LoudStream` on Windows and `~/.config/LoudStream` on Linux. Data from version 1.1 is copied there once at the first start. If you go back to an older version, it keeps the newer settings file as a `.bak` copy before it saves its own (from 1.2 on).

---

## Installation

### Option 1: Windows 10/11 Installer

The easiest way to install LoudStream on Windows.

1. Download the installer from Releases:
[LoudStream_installer.exe](https://github.com/Jasssbo/LoudStream/releases/)

2. Run the installer and follow the setup wizard.

3. The application will be installed with:
   - Bundled `ffplay.exe` (from FFmpeg) and Python with Qt6 libraries for GUI, numpy/pyqtgraph for waveform and spectrum rendering.
   - Desktop shortcut (optional).
   - Start Menu shortcut (optional).
   - Automatic uninstaller via `uninstall.exe` in folder: `C:\Program Files\LoudStream`

> **Note**: The installer requires administrator privileges and Windows 10 or later (64-bit).

---

### Option 2: Manual Build from Source

#### Prerequisites

- Python 3.12 or higher
- FFmpeg (download from [ffmpeg.org](https://ffmpeg.org/download.html), or via `sudo apt install ffmpeg` on Linux and `winget install ffmpeg` on Windows)

#### Procedure

##### 1. Clone or download the repository

```bash
git clone https://github.com/Jasssbo/LoudStream.git
cd LoudStream
```

##### 2. Create a virtual environment

```bash
# Create the venv
python -m venv .venv

# Activate the venv
# On Windows PowerShell:
.\.venv\Scripts\Activate.ps1

# On Linux/macOS:
source .venv/bin/activate
```

> For Windows Command Prompt: `.venv\Scripts\activate.bat`

##### 3. Install dependencies

```bash
pip install -r src/requirements.txt
```

##### 4. Install FFmpeg and system dependencies

```powershell
# On Windows PowerShell
winget install ffmpeg
```

```bash
# On Linux (Debian/Ubuntu)
sudo apt update && sudo apt install ffmpeg libxcb-cursor0
```

Core dependencies in [`src/requirements.txt`](src/requirements.txt):

- `PyQt6` - GUI Application Framework
- `pyqtgraph` - Hardware-accelerated real-time graphics
- `numpy` - Vectorized array calculations and ring buffers
- `scipy` - Digital signal processing and IIR K-weighting filtering
- `pyloudnorm` - Fallback K-weighting coefficients for sample rates other than 44.1/48 kHz (and reference checks in tests)
- `av` - PyAV C-bindings for FFmpeg demuxing and decoding
- `keyring` - SMTP password storage (Linux)

---

### Creating the Executable with PyInstaller (Optional)

From the repository root:

```powershell
# On Windows PowerShell
pip install --require-hashes -r requirements.lock
python Windows/prepare_build.py
pyinstaller --distpath Windows/dist --workpath Windows/build Windows/LoudStream.spec
```

`Windows/prepare_build.py` downloads `ffplay.exe` ([gyan.dev](https://www.gyan.dev/ffmpeg/builds/) build, fixed version and checksum) and collects the licenses. The executable will be generated in `Windows/dist/LoudStream/LoudStream.exe`.

---

### Creating the Windows Installer with Inno Setup (Optional)

1. Install [Inno Setup](https://jrsoftware.org/isinfo.php).
2. After the steps above, compile with:

```powershell
iscc Windows/installer.iss
```

The installer will be generated in `Windows/Output/`.

---

## System Requirements

| Requirement | Minimum | Recommended |
| :--- | :--- | :--- |
| **OS** | Windows 10 64-bit / Linux x86_64 | Windows 11 / Modern Linux |
| **Python** | 3.12+ (manual build only) | 3.12+ |
| **RAM** | 4 GB | 8 GB |
| **Processor** | 2 cores | 4 cores for more than 60 streams |
| **Disk Space** | ~200 MB | 500 MB |

Measured with 124 local MP3 streams of 128 kbps on a notebook processor of 2012 (Intel i5-3210M, 2 cores, Linux): about 1.3 of its 4 threads and 0.9 GB without a window, slightly more memory and about 0.1 threads with the overview, 1.8 threads and 1.1 GB with the meters, all in real time. HTTPS, AAC and higher bitrates need more. The network must carry the bitrate of all streams: 124 × 128 kbps are 16 Mbit/s without interruption.

---

## License

This project is distributed under the **GNU General Public License v3.0 (GPLv3)**. See the [LICENSE](LICENSE) file for details.  
Free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation.

The Windows installer also contains `ffplay` (GPLv3), Python, Qt and other libraries. Their licenses and sources are listed in the `licenses` folder of the installed program.

---

## Author

**Andrea Mazzurana** - [GitHub](https://github.com/Jasssbo)
