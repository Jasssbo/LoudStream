import email
import smtplib
import socket
from email import policy

import pytest
from aiosmtpd.controller import Controller
from aiosmtpd.smtp import AuthResult

from loudstream_core.notifier import (
    Delivery,
    MailConfigError,
    Notifier,
    SmtpConfig,
    build_message,
    deliver,
    split_recipients,
)
from loudstream_core.store import AlertStore, NewMail


class Mailbox:
    def __init__(self):
        self.messages, self.refuse, self.drop_on_quit = [], {}, False

    async def handle_RCPT(self, server, session, envelope, address, options):
        if address in self.refuse:
            return self.refuse[address]
        envelope.rcpt_tos.append(address)
        return "250 OK"

    async def handle_DATA(self, server, session, envelope):
        message = email.message_from_bytes(envelope.content, policy=policy.default)
        self.messages.append((envelope.rcpt_tos, message))
        return "250 OK"

    async def handle_QUIT(self, server, session, envelope):
        if self.drop_on_quit:
            server.transport.abort()
        return "221 Bye"


@pytest.fixture
def server():
    box = Mailbox()
    controller = Controller(
        box, hostname="127.0.0.1", port=0, auth_require_tls=False,
        authenticator=lambda s, ses, env, mech, data: AuthResult(
            success=data.password == b"right", handled=False))
    # aiosmtpd needs a fixed port to probe itself; ask the system for a free one.
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        controller.port = s.getsockname()[1]
    controller.start()
    yield box, SmtpConfig(True, "127.0.0.1", controller.port, "none", sender="monitor@radio.it")
    controller.stop()


@pytest.fixture
def store(tmp_path, clock):
    return AlertStore(tmp_path / "a.db", clock)


def report(store, key="k", to="a@x.it", kind="down", name="Radio"):
    store.report_problem(key, kind, 3600, NewMail(name, to, f"{kind} {name}", f"body {kind} {name}"))


class FakeSend:
    def __init__(self, *outcomes):
        self.outcomes, self.sent = list(outcomes), []

    def __call__(self, cfg, recipients, subject, body):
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


def test_wrong_password_retries_slowly_but_new_settings_retry_now(store, clock):
    n = Notifier(store, ON, FakeSend(smtplib.SMTPAuthenticationError(535, b"no")))
    report(store)
    clock.now += 3
    n.process_once()
    clock.now += 600
    assert not n.process_once()
    n.configure(ON)
    assert n.process_once()


def test_recipient_parsing():
    assert split_recipients("a@x.it; b@y.it,a@x.it  o'neil@x.ie") == (["a@x.it", "b@y.it", "o'neil@x.ie"], [])
    assert split_recipients("nonsense, a@x") == ([], ["nonsense", "a@x"])
    assert split_recipients("") == ([], [])


def test_message_serialises_for_smtp():
    assert b"\r\n" in build_message("a@x.it", ["b@x.it"], "s", "b").as_bytes(policy=policy.SMTP)
