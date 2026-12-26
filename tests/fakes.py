"""Local stand-ins for the outside world: a radio station and a mail server."""

import contextlib
import email
import http.server
import io
import socket
import ssl
import threading
import time
import wave
from email import policy
from pathlib import Path

import av
import numpy as np
import pytest
from aiosmtpd.controller import Controller
from aiosmtpd.smtp import AuthResult

from loudstream_core.notifier import SmtpConfig


def wav(level, seconds=600, rate=44100):
    """A WAV header announcing a long stream, and one second of tone."""
    t = np.arange(rate) / rate
    x = (level * 32767 * np.sin(2 * np.pi * 1000 * t)).astype("<i2")
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams((2, 2, rate, 0, "NONE", ""))
        w.writeframes(np.column_stack([x, x]).tobytes())
    data = bytearray(out.getvalue())
    data[4:8] = data[40:44] = (rate * 4 * seconds).to_bytes(4, "little")
    return bytes(data)


class Station:
    """A local radio station whose signal can be switched while it is being received."""

    def __init__(self):
        self.mode, self.connections = "tone", 0
        self.listeners = 0      # connected right now
        station = self
        head, tone, quiet = wav(0.1)[:44], wav(0.1)[44:], wav(0.0)[44:]

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                station.connections += 1
                if station.mode == "offline":
                    return self.send_error(503)
                self.send_response(200)
                self.send_header("Content-Type", "audio/wav")
                self.end_headers()
                step = 44100 * 4 // 20
                station.listeners += 1
                try:
                    self.wfile.write(head)
                    i = 0
                    while station.mode != "offline":
                        if station.mode != "stall":
                            source = tone if station.mode == "tone" else quiet
                            at = i % 20 * step
                            self.wfile.write(source[at:at + step])
                            i += 1
                        time.sleep(0.05 if i > 40 else 0)
                except OSError:
                    pass
                finally:
                    station.listeners -= 1

            def log_message(self, *args): pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}/live"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.mode = "offline"
        self.server.shutdown()
        self.server.server_close()


def wait_for(condition, timeout=12):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.05)
    return False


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


@contextlib.contextmanager
def mail_server(security="none"):
    """A mail server and the settings to reach it. Encrypted ones use CERTIFICATE."""
    box, context = Mailbox(), None
    if security != "none":
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(CERTIFICATE)
    controller = Controller(
        box, hostname="127.0.0.1", port=0, auth_require_tls=False,
        ssl_context=context if security == "ssl" else None,
        tls_context=context if security == "starttls" else None, require_starttls=security == "starttls",
        authenticator=lambda s, ses, env, mech, data: AuthResult(
            success=data.password == b"right", handled=False))
    # aiosmtpd needs a fixed port to probe itself; ask the system for a free one.
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        controller.port = s.getsockname()[1]
    controller.start()
    host = "127.0.0.1" if security == "none" else "localhost"       # the name in the certificate
    try:
        yield box, SmtpConfig(True, host, controller.port, security, sender="monitor@radio.it")
    finally:
        controller.stop()


@pytest.fixture
def server():
    with mail_server() as running:
        yield running


@pytest.fixture
def station():
    s = Station()
    yield s
    s.close()


RATE = 44100
CERTIFICATE = Path(__file__).with_name("localhost.pem")     # self-signed, for tests only


def encode(codec, container, loud, quiet=0.0, start=0):
    """A real encoded file: ``loud`` seconds of tone, then ``quiet`` seconds of digital silence."""
    count = int((loud + quiet) * RATE)
    x = (0.1 * np.sin(2 * np.pi * 1000 * np.arange(count) / RATE)).astype(np.float32)
    x[int(loud * RATE):] = 0
    frame = av.AudioFrame.from_ndarray(np.stack([x, x]), format="fltp", layout="stereo")
    frame.sample_rate, frame.pts = RATE, int(start * RATE)
    buffer = io.BytesIO()
    with av.open(buffer, "w", format=container) as out:
        stream = out.add_stream(codec, rate=RATE)
        stream.layout = "stereo"
        for packet in (*stream.encode(frame), *stream.encode(None)):
            out.mux(packet)
    return buffer.getvalue()


def send_with_titles(request, audio, title, station_name="Radio"):
    """Answer like an Icecast server. ``title()`` gives the bytes of the current song title."""
    request.send_response(200)
    request.send_header("Content-Type", "audio/mpeg")
    request.send_header("icy-metaint", "4000")
    request.send_header("icy-name", station_name)
    request.end_headers()
    for i in range(400):
        text = b"StreamTitle='" + title() + b"';"
        text += bytes(-len(text) % 16)
        at = i * 4000 % (len(audio) - 4000)
        request.wfile.write(audio[at:at + 4000] + bytes([len(text) // 16]) + text)
        time.sleep(0.05 if i < 100 else 0.2)


@pytest.fixture
def serve():
    """Start an HTTP(S) server from a function that answers one GET request."""
    servers = []

    def start(answer, https=False):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                try:
                    answer(self)
                except OSError:
                    pass  # the client went away

            def log_message(self, *args): pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        if https:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(CERTIFICATE)
            server.socket = context.wrap_socket(
                server.socket, server_side=True, do_handshake_on_connect=False)
        servers.append(server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return f"https://localhost:{server.server_port}" if https else f"http://127.0.0.1:{server.server_port}"
    yield start
    for server in servers:
        server.shutdown()
        server.server_close()
