# LoudStream: guidance for coding agents

Desktop monitor for up to 16 HTTP audio streams. Broadcasters rely on its outage emails, so a
missed, false or duplicate alert is the worst kind of bug here.

## Architecture

```text
stream_worker -> analyzer -> alerts -> notifier -> SMTP
                                 \        |
                                  \     store (SQLite)
                                   v
                 monitor (joins all of them, own thread)
                                   |
                       PyQt6 GUI (LoudStream.py, loudstream_gui/)
```

Everything except the GUI is in `src/loudstream_core/`. Each module has one job and a test file of the same name.

| Module | Job |
|---|---|
| `stream_worker` | connect, decode, reconnect, waveform and spectrum |
| `privacy` | hides logins and tokens in addresses; use it for every text shown, logged or mailed |
| `tls` | verify the certificates of HTTPS streams, and explain a refusal |
| `retry_policy` | when to try a stream again, `Retry-After`, user agent |
| `analyzer` | loudness only |
| `alerts` | decide down / unstable / recovered; pure logic |
| `notifier` | build and deliver email, retries |
| `connectivity` | is this PC offline, or the stations? |
| `store` | incidents and outbox, shared between instances |
| `heartbeat` | sign of life for the watchdog, which is another process |
| `watchdog` | decide when LoudStream must be started again, and report it; pure logic |
| `autostart` | the Windows task that keeps the watchdog running |
| `store_queue` | writes to `store` in its own thread; monitor and window never wait for the disk |
| `settings`, `secrets`, `presets` | user files |
| `usage` | record memory, threads and handles, and judge such a record |
| `standards` | metering standards: good, borderline or bad values |
| `monitor` | the only module that knows the others |

The GUI is being moved from `src/LoudStream.py` into `src/loudstream_gui/`. New GUI code goes there.

| Module | Job |
|---|---|
| `options/` | the options dialog; each page only fills in and returns its own settings |
| `stream_card` | show the snapshot of one stream |
| `audio_player` | preview through ffplay |
| `theme` | colours |
| `platform_windows` | child process cleanup, screen unlock |
| `runtime` | bundled files, background pool |
| `src/LoudStream.py` | main window, startup (still to be moved) |
| `src/LoudStreamWatchdog.py` | the second program: starts and ends LoudStream. Loads neither Qt nor FFmpeg |

## Rules

1. `loudstream_core` never imports Qt. A terminal-only front end is planned. A test enforces this.
2. The GUI shows `StreamSnapshot` and sends commands. It takes no alert decision.
   Settings are never global: `MainWindow._on_config_changed` replaces them and tells every part that uses them.
3. An email leaves the outbox only after the server accepted it.
4. Time, network and storage are passed in. Alert tests use a fake clock, never `sleep`.
5. Every background thread is checked by `Monitor`: `StreamWorker.failure`, `keep_running()` of `Notifier` and
   `StoreQueue`. The monitor thread itself is checked by the watchdog. A new thread needs the same.
6. Intervals use `time.monotonic()`; wall-clock time is for text and for the store.
7. Every alert or email fix starts with a test that fails without it.
8. Never log or print passwords. Tests never touch the real keyring or user folder (`tests/conftest.py`).
9. A number or feature in the README needs a test or a source. Update `README_ita.md` as well.
   A change that users notice goes into `CHANGELOG.md`, a changed label also into `docs/GUIDE.md` and `GUIDE_ita.md`.
10. Code, comments and UI text are in English.
11. No third-party services: only the streams, the user's mail server and the user's own machines.
12. A release that adds, renames, removes or redefines a setting raises `settings.VERSION`. All but an added one need a conversion with a test.

## Commands

```bash
pip install -r requirements-dev.txt
ruff check .
pytest --ignore=tests/test_gui.py   # about 2 min; tests/test_field_failures.py is half of it
pytest tests/test_gui.py            # about 60 s, real window, stream and mail server
LOUDSTREAM_EXE=path/to/LoudStream pytest tests/test_packaged.py   # the built program; CI runs it on Windows
LOUDSTREAM_HOME=/tmp/ls python src/LoudStream.py   # run without touching your real settings
```

Detailed instructions per area are in `.agents/skills/`.
