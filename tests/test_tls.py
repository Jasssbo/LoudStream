import sys

import pytest
from fakes import CERTIFICATE, encode, wait_for

from loudstream_core import stream_worker, tls
from loudstream_core.settings import Settings
from loudstream_core.stream_worker import StreamWorker

# Windows uses its own certificate store, where a test must not install anything
trusting = pytest.mark.skipif(sys.platform == "win32", reason="SSL_CERT_FILE is not used on Windows")


@pytest.fixture
def radio():
    mp3 = encode("libmp3lame", "mp3", 20)

    def answer(request):
        request.send_response(200)
        request.end_headers()
        request.wfile.write(mp3)
    return answer


def result(url):
    """Connect once. Returns (audio was received, error)."""
    worker = StreamWorker(url, Settings())
    worker.start()
    try:
        assert wait_for(lambda: worker.reading().last_audio or worker.error)
        return worker.reading().last_audio is not None, worker.error
    finally:
        worker.stop()


def test_untrusted_certificate_is_refused_with_a_clear_reason(serve, radio):
    """Any certificate used to be accepted, so a stream could be replaced unnoticed."""
    received, error = result(serve(radio, https=True))
    assert not received and "certificate" in error and "self" in error


@trusting
def test_trusted_certificate_is_accepted(serve, radio, monkeypatch):
    monkeypatch.setenv("SSL_CERT_FILE", str(CERTIFICATE))
    assert result(serve(radio, https=True))[0]


@trusting
def test_certificate_of_another_host_is_refused(serve, radio, monkeypatch):
    monkeypatch.setenv("SSL_CERT_FILE", str(CERTIFICATE))
    received, error = result(serve(radio, https=True).replace("localhost", "127.0.0.1"))
    assert not received and "certificate" in error and "127.0.0.1" in error


def test_redirect_to_an_untrusted_server_is_refused(serve, radio):
    target = serve(radio, https=True)

    def answer(request):
        request.send_response(302)
        request.send_header("Location", target)
        request.send_header("Content-Length", "0")
        request.end_headers()
    assert not result(serve(answer))[0]


def test_a_server_is_asked_about_its_certificate_once_per_error(monkeypatch):
    """It may be unreachable first, and return with an expired certificate."""
    asked, attempts = [], []

    def explain(url):
        asked.append(len(attempts))
        return "expired" if len(attempts) > 3 else ""

    def refuse(*args, **kwargs):
        attempts.append(1)
        raise OSError("refused" if len(attempts) <= 3 else "Input/output error")
    monkeypatch.setattr(stream_worker, "certificate_problem", explain)
    worker = StreamWorker("https://x.test/", Settings(), open_stream=refuse)
    worker._retry.wait_after = lambda *args: 0.01
    worker.start()
    try:
        assert wait_for(lambda: len(attempts) > 6)
    finally:
        worker.stop()
        worker.join(5)
    assert worker.error == "expired" and asked == [1, 4]


def test_only_certificates_are_explained():
    assert tls.certificate_problem("https://localhost:1/") == ""
    assert tls.certificate_problem("https://localhost:99999/") == ""
