# LoudStream: guidance for coding agents

Desktop and headless monitor for up to 124 HTTP audio streams. Broadcasters rely on its outage emails, so a
missed, false or duplicate alert is the worst kind of bug here.

## Read first

Read the skill of an area before changing it. It lists mistakes that were already made there.

| Before you change | Read |
|---|---|
| `alerts`, `monitor`, `connectivity`, `retry_policy`, timings, silence detection | `.agents/skills/alert-engine/SKILL.md` |
| `notifier`, `store`, `store_queue`, `secrets`, SMTP settings | `.agents/skills/smtp-delivery/SKILL.md` |
| `analyzer`, the DSP part of `stream_worker`, `standards.json`, accuracy claims | `.agents/skills/dsp-metering/SKILL.md` |
| `Windows/`, dependencies, a release | `.agents/skills/windows-release/SKILL.md` |
| anything, before you finish; tests | `.agents/skills/test-and-verify/SKILL.md` |

`.claude/skills/` only links to these folders, so that Claude Code finds them. Edit the files in `.agents/skills/`.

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
                 client (in each window: LoudStream.py, loudstream_gui/)
```

Everything except the GUI is in `src/loudstream_core/`. The first line of each module says what it does:
`grep -m1 '"""' src/*.py src/loudstream_*/*.py src/loudstream_gui/options/*.py`

What that does not tell:

- Three programs. `LoudStreamHeadless.py` monitors, `LoudStream.py` is a window and monitors nothing, `LoudStreamWatchdog.py`
  starts and ends them. The watchdog loads neither Qt nor FFmpeg. The newest entry in `heartbeat.json` decides who monitors.
- `monitor` is the only place that acts on alert decisions. `alerts` and `watchdog` only decide.
- `receivers` runs the stream workers in child processes, up to 32 in each. To `monitor` they look like a `StreamWorker`.
- `monitor` writes to `store` only through `store_queue`: neither it nor a window ever waits for the disk.
- The GUI is being moved from `src/LoudStream.py` into `src/loudstream_gui/`. New GUI code goes there. A page in `options/`
  only fills in and returns its own settings.

## Rules

1. `loudstream_core` never imports Qt. `LoudStreamHeadless` runs on servers without it. A test enforces this.
2. Only the service monitors. The GUI shows `StreamSnapshot` and sends commands through `ServiceClient`. It takes no alert
   decision, never waits for the service, and shows nothing as good while it is not connected.
   Settings are never global: `Service.configure` tells the monitor and every window, `MainWindow._use_settings` its parts.
3. An email leaves the outbox only after the server accepted it.
4. Time, network and storage are passed in. Alert tests use a fake clock, never `sleep`.
5. Every background thread is checked by `Monitor`: `StreamWorker.failure`, `keep_running()` of `Notifier` and
   `StoreQueue`. A receiver process and its thread are checked by `RemoteWorker.failure`. The thread that accepts windows is checked by
   `Service.keep_running()`. The monitor thread itself is checked by the watchdog. A new thread needs the same.
6. Intervals use `time.monotonic()`; wall-clock time is for text and for the store.
7. Every alert or email fix starts with a test that fails without it.
8. Never log or print passwords. Every address that is shown, logged or mailed goes through `privacy.hide_secrets`. Tests never touch the real keyring or user folder (`tests/conftest.py`).
9. A number or feature in the README needs a test or a source. Update `README_ita.md` as well.
   A change that users notice goes into `CHANGELOG.md`, a changed label also into `docs/GUIDE.md` and `GUIDE_ita.md`.
10. Code, comments and UI text are in English.
11. No third-party services: only the streams, the user's mail server and the user's own machines.
12. A release that adds, renames, removes or redefines a setting raises `settings.VERSION`. All but an added one need a conversion with a test.
13. An unusable `settings.json` never turns the emails off silently: `SettingsStore` falls back on `settings.last-good.json`. Only the
    window repairs the file. The headless program ends with an error if there is no usable copy either.
14. Do not commit, push, or create or switch branches unless the user asks for exactly that. One request covers one action.
    Otherwise leave the changes in the working tree and suggest a commit message.

## Commands

```bash
pip install --require-hashes -r requirements.lock   # exact versions; to change one see the skill windows-release
ruff check .
pytest --ignore=tests/test_gui.py   # about 2 min; tests/test_field_failures.py is half of it
pytest tests/test_gui.py            # about 60 s, real window, stream and mail server
LOUDSTREAM_EXE=path/to/LoudStream pytest tests/test_packaged.py   # the built program; CI runs it on Windows
LOUDSTREAM_HOME=/tmp/ls python src/LoudStream.py   # run without touching your real settings
```
