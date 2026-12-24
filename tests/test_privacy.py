import pytest

from loudstream_core.presets import load_preset
from loudstream_core.privacy import hide_secrets


@pytest.mark.parametrize("url, shown", [
    ("http://me:hunter2@h/live", "http://h/live"),
    ("http://me:hun'ter2@h/live", "http://h/live"),             # used to be shown in full
    ('http://me:hun"ter@2@h/live', "http://h/live"),
    ("http://h/live?token=hunter2", "http://h/live?token=***"),
    ("http://h/live?id=7&Password=hunter2&bitrate=128", "http://h/live?id=7&Password=***&bitrate=128"),
    ("http://h/live?auth_key=hunter2#x", "http://h/live?auth_key=***#x"),
    ("http://h/live;jsessionid=hunter2?a=1", "http://h/live;jsessionid=***?a=1"),
    ("http://h/live?x=9f8a7b6c5d4e3f2a1b0c", "http://h/live?x=***"),        # looks random
    ("http://h/live?9f8a7b6c5d4e3f2a1b0c", "http://h/live?***"),
    ("http://h/live?u=http%3A%2F%2Fme%3Ahunter2%40x", "http://h/live?u=***"),
    ("http://h/live?token=ab?hunter2", "http://h/live?token=***"),
    ("http://h/live?mount=/radio-one&type=mp3", "http://h/live?mount=/radio-one&type=mp3"),
    ("http://h/live.mp3", "http://h/live.mp3"),
])
def test_addresses(url, shown):
    assert hide_secrets(url) == shown
    assert hide_secrets(shown) == shown


@pytest.mark.parametrize("text, shown", [
    ("[Errno 111] refused: 'http://h/a?token=hunter2'; retrying",
     "[Errno 111] refused: 'http://h/a?token=***'; retrying"),
    ("'http://me:hunter2@h/a' and http://h/b?key=hunter2, twice",
     "'http://h/a' and http://h/b?key=***, twice"),
    ("Is this ok? a=b; mail me@radio.it", "Is this ok? a=b; mail me@radio.it"),
])
def test_addresses_inside_a_message(text, shown):
    assert hide_secrets(text) == shown


def test_a_rejected_preset_row_does_not_show_its_secrets(tmp_path):
    path = tmp_path / "p.csv"
    path.write_text("name,url\n,ftp://me:hunter2@h/a\n,http://h/a?token=hunter2\n,http://h/a?token=hunter2\n")
    problems = load_preset(path).problems
    assert len(problems) == 2 and "hunter2" not in " ".join(problems)
