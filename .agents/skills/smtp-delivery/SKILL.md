---
name: smtp-delivery
description: Email alert delivery, retries, outbox, SMTP settings and password storage. Use when changing notifier.py, store.py or secrets.py, or when an email was lost, duplicated, refused or marked as spam.
---

# Email delivery

`Monitor` -> `StoreQueue` -> `AlertStore.report_problem/report_recovery` (one transaction: incident + outbox) -> `Notifier` thread -> `deliver()`.

Two others put mail into the same outbox: `LoudStreamHeadless` reports problems of its start (`report_problem` with a cooldown, or systemd's restarts would send one each time), and `watchdog` reports restarts (`AlertStore.notify`).

## Guarantees to keep
- **Not lost**: mail stays in SQLite until accepted. Retry 15 s to 5 min, 15 min after a rejected login, dropped after 24 h with a log entry.
- **Not repeated**: `incidents` is shared by all instances and survives restarts. Read the time *inside* the transaction; reading it before waiting for the lock caused duplicates.
- **At least once**: a crash between acceptance and `delivered()` can repeat one email. That is preferred to losing it. Repeats keep the same `Message-ID`.
- **Patient**: wait `CONFIRMATION_TIMEOUT_SEC` after handing over the message. Giving up after 15 s sent 16 copies in an hour. The lease in `claim_due` must stay longer.
- **Restrained**: final rejections (5xx) and unknown outcomes are retried slowly (`retry_delay`), or the provider may block the account.
- **Never waited for**: the database can block for 10 s per call. `Monitor` reaches it only through `StoreQueue`, the window never.
- **Works without a disk**: `AlertStore` continues in memory and tries the disk again every minute.
- **In order**: everything waiting for the same recipients is sent as one email, oldest first.
- An error during `QUIT` is not a failure: the message was already accepted.

## Checks
- `sendmail()` returns refused recipients instead of raising. 4xx is retried, 5xx is shown to the user. If everyone was refused with 5xx, nobody has the mail: it stays and is retried slowly.
- `From` needs a real address; logins such as `apikey` do not work as one.
- Strip line breaks from headers. Never build addresses without `split_recipients`.
- TLS certificates are always verified. Do not add an option to turn that off.
- Every failure must appear in `MailHealth.error`, which the window shows in red.
- Passwords: DPAPI on Windows, keyring elsewhere, plaintext only after the user agreed. If decryption fails, never use or overwrite the stored value.

## Test
`tests/test_notifier.py` has a scripted `FakeSend` for retry logic; `tests/fakes.py` has a real local server. "Send test email" in Options uses the same `deliver()` as alerts; keep it that way.
