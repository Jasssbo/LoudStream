---
name: test-and-verify
description: How to test LoudStream and what proves that a change works. Use before finishing any change, when adding tests, or when a test is flaky.
---

# Test and verify

| Changed | Run |
|---|---|
| any other core module | its `tests/test_<module>.py` and `tests/test_monitor.py` |
| `client` | `test_service.py`, `test_headless.py`, `test_gui.py` |
| `launch`, `startup` | `test_headless.py`, `test_gui.py` |
| `secrets` | `test_settings.py` |
| GUI or `monitor.py` | everything |
| `Windows/` | see the `windows-release` skill |

`ruff check .` must be clean. The two test groups in `AGENTS.md` are independent and can run in parallel.

- The fake clock is the `clock` fixture. Where a real socket is involved, use `wait_for`.
- `tests/fakes.py`: `Station` is an HTTP radio with `mode` = `tone`, `silence`, `stall` or `offline`; `server` is an SMTP mailbox that can refuse.
- Test the real code. An earlier suite checked a copy of the recovery logic, so it passed while alerts were broken.
- Undo a fix once to see its test fail.
- The race test in `test_store.py` starts real processes. If it fails even once, it found a bug: do not retry it away.

On Windows, CI installs the program and runs `test_packaged.py`: DPAPI password, outage email, watchdog. These tests are skipped on your PC unless `LOUDSTREAM_EXE` is set, so do not count them as passed before CI has run.

No automated test covers an upgrade or uninstall, a restart of Windows, a commercial mail provider, or days of running. Say so when reporting.
