import logging

import pytest
from fakes import encode, send_with_titles, wait_for

from loudstream_core import stream_worker
from loudstream_core.settings import Settings
from loudstream_core.song_title import find_title
from loudstream_core.stream_worker import StreamWorker


@pytest.fixture
def radio(serve):
    """A receiver of a station whose song can be changed: ``radio.song = b"..."``."""
    audio = encode("libmp3lame", "mp3", 3)
    worker = StreamWorker(serve(lambda request: send_with_titles(request, audio, lambda: worker.song)),
                          Settings())
    worker.song = b"POP"
    worker.start()
    yield worker
    worker.stop()


def test_title_follows_the_songs_on_one_connection(radio, monkeypatch, caplog):
    monkeypatch.setattr(stream_worker, "_TITLE_EVERY_SEC", 0.1)
    caplog.set_level(logging.DEBUG)
    for sent, shown in [
        (b"POP", "POP"), (b"CAFFE\xb4 PERCH\xc9", "CAFFE´ PERCHÉ"), ("Mimì sarà".encode(), "Mimì sarà"),
        (b"L'ESTATE; x: y\r\n", "L'ESTATE; x: y"), (b"A\nStreamTitle : B", "A StreamTitle : B"),
        (b"", ""), (b"\xe8" * 280, "è" * 255 + "…"), (b"\xc3\xa8" * 280, "è" * 127 + "…"),
        (b"http://me:secret@x.test/", "http://x.test/")]:
        radio.song = sent
        assert wait_for(lambda s=shown: radio.title == s), (sent, radio.title)
    assert radio.reading().connected and radio.reading().silent_sec == 0 and not radio.error
    assert not caplog.records       # FFmpeg's own log stays out of the log file


def test_title_is_forgotten_when_nobody_looks_or_the_stream_ends(radio):
    assert wait_for(lambda: radio.title == "POP")
    radio.shown = False
    assert wait_for(lambda: radio.title is None)
    radio.song, radio.shown = b"NEW", True
    assert wait_for(lambda: radio.title == "NEW")


def test_failure_to_read_the_title_does_not_touch_the_audio(serve, monkeypatch):
    def fail(container):
        raise RuntimeError
    monkeypatch.setattr(stream_worker, "read_title", fail)
    audio = encode("libmp3lame", "mp3", 3)
    worker = StreamWorker(serve(lambda request: send_with_titles(request, audio, lambda: b"POP")), Settings())
    worker.start()
    try:
        assert wait_for(lambda: worker.reading().loud_total > 1)
        assert worker.title is None and not worker.error
    finally:
        worker.stop()


def test_station_without_titles(station):
    worker = StreamWorker(station.url, Settings())
    worker.start()
    try:
        assert wait_for(lambda: worker.title == "")
        station.mode = "offline"
        assert wait_for(lambda: worker.title is None)
    finally:
        worker.stop()


def test_only_the_title_itself_is_found():
    assert find_title("  Metadata:\n    icy-name        : StreamTitle : x\n  Duration: N/A\n") == ""
    assert find_title("    StreamTitle     : A\n    StreamUrl       : B\n") == "A"
