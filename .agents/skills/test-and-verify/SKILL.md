---
name: test-and-verify
description: How to test LoudStream and what proves that a change works. Use before finishing any change, when adding tests, or when a test is flaky.
---

# Test and verify

| Changed | Run |
|---|---|
| one core module | its `tests/test_<module>.py` and `tests/test_monitor.py` |
| GUI or `monitor.py` | everything |
| `Windows/` | see the `windows-release` skill |

`ruff check .` must be clean. The two test groups in `AGENTS.md` are independent and can run in parallel.

- Rules and retries: fake clock (`clock` fixture). `sleep` only where a real socket is involved, with `wait_for`.
- `tests/fakes.py`: `Station` is an HTTP radio with `mode` = `tone`, `silence`, `stall` or `offline`; `server` is an SMTP mailbox that can refuse.
- Test the real code. An earlier suite checked a copy of the recovery logic, so it passed while alerts were broken.
- Undo a fix once to see its test fail.
- The race test in `test_store.py` starts real processes. If it fails even once, it found a bug: do not retry it away.

Automated tests do not cover real Windows password encryption, the installer, a commercial mail provider, or days of running. Say so when reporting.
