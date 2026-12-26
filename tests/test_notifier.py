import smtplib
import ssl
import threading
from dataclasses import replace
from email import policy

import pytest
from fakes import CERTIFICATE, mail_server, wait_for

from loudstream_core.notifier import (
    Delivery,
    MailConfigError,
    Notifier,
    OutcomeUnknownError,
    SmtpConfig,
    build_message,
    deliver,
    retry_delay,
    split_recipients,
)
from loudstream_core.store import AlertStore, NewMail


@pytest.fixture
def store(tmp_path, clock):
    return AlertStore(tmp_path / "a.db", clock)


def report(store, key="k", to="a@x.it", kind="down", name="Radio"):
    store.report_problem(key, kind, 3600, NewMail(name, to, f"{kind} {name}", f"body {kind} {name}"))


class FakeSend:
    def __init__(self, *outcomes):
        self.outcomes, self.sent, self.identities = list(outcomes), [], []

    def __call__(self, cfg, recipients, subject, body, identity):
        self.identities.append(identity)
        outcome = self.outcomes.pop(0) if self.outcomes else Delivery()
        if isinstance(outcome, Exception):
            raise outcome
        self.sent.append((recipients, subject, body))
        return outcome


ON = SmtpConfig(True, "h", sender="m@radio.it")


def test_real_smtp_message_is_complete(server):
    box, cfg = server
    assert deliver(cfg, ["a@x.it", "b@x.it"], "Città \r\nBcc: evil@x.it", "però").refused == {}
    [(rcpts, msg)] = box.messages
    assert rcpts == ["a@x.it", "b@x.it"]
    assert msg["From"] == "monitor@radio.it"
    assert msg["Date"] and msg["Message-ID"].endswith("@radio.it>")
    assert msg["Subject"] == "Città Bcc: evil@x.it" and msg["Bcc"] is None
    assert msg.get_content().strip() == "però"


def test_partly_refused_recipient_is_not_success(server):
    box, cfg = server
    box.refuse["bad@x.it"] = "550 no such user"
    result = deliver(cfg, ["good@x.it", "bad@x.it"], "s", "b")
    assert list(result.refused) == ["bad@x.it"] and result.retry == []
    box.refuse = {"good@x.it": "451 later", "bad@x.it": "550 no such user"}
    assert deliver(cfg, ["good@x.it", "bad@x.it"], "s", "b").retry == ["good@x.it"]


def test_connection_lost_after_acceptance_is_success(server):
    box, cfg = server
    box.drop_on_quit = True
    assert deliver(cfg, ["a@x.it"], "s", "b") == Delivery()
    assert len(box.messages) == 1


def test_wrong_password_is_an_error(server):
    _, cfg = server
    bad = SmtpConfig(True, cfg.host, cfg.port, "none", "user", "m@radio.it", "wrong")
    with pytest.raises(smtplib.SMTPAuthenticationError):
        deliver(bad, ["a@x.it"], "s", "b")
    good = SmtpConfig(True, cfg.host, cfg.port, "none", "user", "m@radio.it", "right")
    assert deliver(good, ["a@x.it"], "s", "b") == Delivery()


@pytest.mark.parametrize("security", ["ssl", "starttls"])
def test_encrypted_mail_with_a_login(monkeypatch, security):
    with mail_server(security) as (box, cfg):
        cfg = replace(cfg, user="me", password="right")
        with pytest.raises(ssl.SSLCertVerificationError):       # nobody vouches for this server
            deliver(cfg, ["a@x.it"], "s", "b")
        monkeypatch.setenv("SSL_CERT_FILE", str(CERTIFICATE))
        assert deliver(cfg, ["a@x.it"], "s", "b").refused == {}
        with pytest.raises(smtplib.SMTPAuthenticationError):
            deliver(replace(cfg, password="wrong"), ["a@x.it"], "s", "b")
    assert len(box.messages) == 1


def test_username_that_is_no_address_needs_a_from():
    with pytest.raises(MailConfigError):
        _ = SmtpConfig(True, "h", user="apikey").from_address
    assert SmtpConfig(True, "h", user="apikey", sender="m@x.it").from_address == "m@x.it"
    assert SmtpConfig(True, "h", user="me@gmail.com").from_address == "me@gmail.com"


def test_failed_mail_is_retried_until_accepted(store, clock):
    """A failed alert used to be lost for the whole cooldown."""
    send = FakeSend(OSError("network unreachable"), OSError("network unreachable"))
    n = Notifier(store, ON, send)
    report(store)
    clock.now += 3
    assert n.process_once() and "unreachable" in n.health.error and n.health.pending == 1
    assert not n.process_once()  # waits before retrying
    clock.now += 15
    assert n.process_once()
    clock.now += 30
    assert n.process_once()
    assert len(send.sent) == 1
    assert n.health.error == "" and n.health.pending == 0


def test_unsent_mail_survives_a_restart(store, clock):
    n = Notifier(store, ON, FakeSend(OSError("x")))
    report(store)
    clock.now += 3
    n.process_once()
    clock.now += 60
    send = FakeSend()
    Notifier(AlertStore(store.path, clock), ON, send).process_once()
    assert len(send.sent) == 1


def test_outage_and_recovery_during_mail_failure_become_one_mail(store, clock):
    send = FakeSend(OSError("x"))
    n = Notifier(store, ON, send)
    report(store)
    clock.now += 3
    n.process_once()
    store.report_recovery("k", NewMail("Radio", "a@x.it", "recovered Radio", "body recovered"))
    clock.now += 20
    n.process_once()
    [(_, subject, body)] = send.sent
    assert "now recovered" in subject
    assert body.index("body down") < body.index("body recovered")


def test_sixteen_streams_failing_together_send_one_mail(store, clock):
    send = FakeSend()
    n = Notifier(store, ON, send)
    for i in range(16):
        report(store, key=str(i), name=f"R{i}")
    clock.now += 3
    n.process_once()
    assert not n.process_once()
    [(_, subject, body)] = send.sent
    assert "16 streams, 16 with problems" in subject and body.count("body down") == 16


def test_different_recipients_get_their_own_mail(store, clock):
    send = FakeSend()
    n = Notifier(store, ON, send)
    report(store, "1", "a@x.it")
    report(store, "2", "b@x.it")
    clock.now += 3
    while n.process_once():
        pass
    assert [r for r, _, _ in send.sent] == [["a@x.it"], ["b@x.it"]]


def test_only_temporarily_refused_recipients_are_retried(store, clock):
    send = FakeSend(Delivery({"b@x.it": (451, "later"), "c@x.it": (550, "unknown")}))
    n = Notifier(store, ON, send)
    report(store, to="a@x.it, b@x.it, c@x.it")
    clock.now += 3
    n.process_once()
    assert "c@x.it" in n.health.error
    clock.now += 20
    n.process_once()
    assert send.sent[1][0] == ["b@x.it"]


def test_mail_that_nobody_accepted_is_kept_and_retried_slowly(clock, tmp_path):
    """A final refusal can be the server's own fault, e.g. "relaying denied" while it is set up."""
    store = AlertStore(tmp_path / "a.db", clock)
    with mail_server() as (box, cfg):
        n = Notifier(store, cfg)
        box.refuse = {"a@x.it": "550 relaying denied", "b@x.it": "550 relaying denied"}
        report(store, to="a@x.it, b@x.it")
        clock.now += 3
        n.process_once()
        assert store.pending() == 1 and "relaying denied" in n.health.error
        clock.now += 890
        assert not n.process_once()     # not quickly: the provider may block the account
        box.refuse = {}
        clock.now += 20
        assert n.process_once()
        assert box.messages[0][0] == ["a@x.it", "b@x.it"]
        assert store.pending() == 0 and not n.health.error


def test_wrong_address_beside_a_good_one_is_not_retried(store, clock):
    n = Notifier(store, ON, FakeSend(Delivery({"b@x.it": (550, "unknown")})))
    report(store, to="a@x.it, b@x.it")
    clock.now += 3
    n.process_once()
    assert store.pending() == 0 and "b@x.it" in n.health.error


def test_wrong_password_retries_slowly_but_new_settings_retry_now(store, clock):
    n = Notifier(store, ON, FakeSend(smtplib.SMTPAuthenticationError(535, b"no")))
    report(store)
    clock.now += 3
    n.process_once()
    clock.now += 600
    assert not n.process_once()
    n.configure(ON)
    assert n.process_once()


def test_new_settings_are_used_at_once_even_if_the_store_was_busy(store, clock, monkeypatch):
    n = Notifier(store, ON, FakeSend(smtplib.SMTPAuthenticationError(535, b"no")))
    report(store)
    clock.now += 3
    n.process_once()

    def locked():
        raise OSError("database is locked")
    with monkeypatch.context() as broken:
        broken.setattr(store, "retry_now", locked)
        n.configure(ON)         # called by the window: must neither fail nor wait
        with pytest.raises(OSError):
            n.process_once()
    assert n.process_once()


def test_recipient_parsing():
    assert split_recipients("a@x.it; b@y.it,a@x.it  o'neil@x.ie") == (["a@x.it", "b@y.it", "o'neil@x.ie"], [])
    assert split_recipients("nonsense, a@x") == ([], ["nonsense", "a@x"])
    assert split_recipients("") == ([], [])


def test_message_serialises_for_smtp():
    assert b"\r\n" in build_message("a@x.it", ["b@x.it"], "s", "b").as_bytes(policy=policy.SMTP)


def test_unknown_outcome_is_repeated_rarely_and_recognisably(store, clock):
    lost = OutcomeUnknownError("no answer")
    send = FakeSend(lost, lost, lost)
    n = Notifier(store, ON, send)
    report(store)
    clock.now += 3
    n.process_once()
    clock.now += 600
    assert not n.process_once()
    clock.now += 80000
    n.process_once()
    assert len(send.identities) == 2 and len(set(send.identities)) == 1
    assert build_message("a@x.it", ["b@x.it"], "s", "b", "id1")["Message-ID"] == "<id1@x.it>"


@pytest.mark.parametrize("error, seconds", [
    (OSError("network"), 15), (smtplib.SMTPDataError(451, b"later"), 15),
    (smtplib.SMTPDataError(554, b"spam"), 900), (smtplib.SMTPSenderRefused(550, b"no", "a@x.it"), 900),
    (smtplib.SMTPAuthenticationError(535, b"no"), 900), (smtplib.SMTPAuthenticationError(454, b"busy"), 15),
    (MailConfigError("no host"), 900), (OutcomeUnknownError(), 900)])
def test_retry_speed_depends_on_the_error(error, seconds):
    assert retry_delay(error, 0) == seconds


def test_notice_about_this_pc_is_not_counted_as_a_stream(store, clock):
    send = FakeSend()
    n = Notifier(store, ON, send)
    store.notify("this-pc", NewMail("This PC", "a@x.it", "PC was offline", "body info"))
    report(store)
    clock.now += 3
    n.process_once()
    [(_, subject, body)] = send.sent
    assert "Radio: 2 notifications, now still down" in subject and "body info" in body


def test_hanging_sender_is_replaced(store, clock):
    """A mail server that never finishes would have ended all alerts until a restart."""
    release, sent = threading.Event(), []

    def send(cfg, recipients, subject, body, identity):
        if not sent and not release.is_set():
            sent.append("stuck")
            release.wait(20)
            raise OSError("late")
        sent.append(subject)
        return Delivery()
    config = SmtpConfig(True, "h", sender="m@radio.it")
    notifier = Notifier(store, config, send, poll_sec=0.02, settle_sec=0, clock=clock)
    report(store)
    notifier.start()
    try:
        assert wait_for(lambda: sent == ["stuck"], 3)
        first = notifier._thread
        notifier.keep_running()
        assert notifier._thread is first        # slow is not stuck
        clock.now += 3600
        notifier.keep_running()
        assert wait_for(lambda: sent[1:] == ["down Radio"], 3)
        release.set()
        first.join(3)
        assert not first.is_alive() and notifier.health.error == ""     # its late failure does not count
    finally:
        release.set()
        notifier.stop()


def test_dead_sender_is_started_again(store, clock):
    sent = FakeSend()
    notifier = Notifier(store, SmtpConfig(True, "h", sender="m@radio.it"), sent, 0.02, 0, clock=clock)
    notifier.keep_running()
    assert notifier._thread is None             # never started
    notifier.start()
    notifier._stop.set()
    notifier._thread.join(3)
    notifier._stop.clear()                      # stands for an error that ended it
    report(store)
    notifier.keep_running()
    try:
        assert wait_for(lambda: store.pending() == 0, 3)
    finally:
        notifier.stop()
