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
                       src/LoudStream.py (PyQt6 GUI)
```

Everything except the GUI is in `src/loudstream_core/`. Each module has one job and a test file of the same name.

| Module | Job |
|---|---|
| `stream_worker` | connect, decode, reconnect, waveform and spectrum |
| `analyzer` | loudness only |
| `alerts` | decide down / unstable / recovered; pure logic |
| `notifier` | build and deliver email, retries |
| `store` | incidents and outbox, shared between instances |
| `settings`, `secrets`, `presets` | user files |
| `monitor` | the only module that knows the others |

## Rules

1. `loudstream_core` never imports Qt. A terminal-only front end is planned. A test enforces this.
2. The GUI shows `StreamSnapshot` and sends commands. It takes no alert decision.
3. An email leaves the outbox only after the server accepted it.
4. Time, network and storage are passed in. Alert tests use a fake clock, never `sleep`.
5. Intervals use `time.monotonic()`; wall-clock time is for text and for the store.
6. Every alert or email fix starts with a test that fails without it.
7. Never log or print passwords. Tests never touch the real keyring or user folder (`tests/conftest.py`).
8. A number or feature in the README needs a test or a source. Update `README_ita.md` as well.
9. Code, comments and UI text are in English.

## Commands

```bash
pip install -r requirements-dev.txt
ruff check .
pytest --ignore=tests/test_gui.py   # about 30 s
pytest tests/test_gui.py            # about 60 s, real window, stream and mail server
LOUDSTREAM_HOME=/tmp/ls python src/LoudStream.py   # run without touching your real settings
```

Detailed instructions per area are in `.agents/skills/`.
