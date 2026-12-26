"""The song title a station sends beside the audio, read from the connection that is already open.

PyAV gives only the title from the moment of connecting. FFmpeg keeps it current, and its description
of the connection contains it. Asking the station again would be simpler, but counts as a listener:
some stations answer each new one with an advertisement.
"""

import logging
import re
import threading

import av
import av.logging

from .privacy import hide_secrets

_CUT_AT = 255          # bytes: FFmpeg describes no more of a line
# A line break inside the title continues on a line without a name
_TITLE = re.compile(r"^ +StreamTitle *: (.*(?:\n {16,}: .*)*)", re.MULTILINE | re.IGNORECASE)
_NEXT_LINE = re.compile(r"\n {16,}: ")
_ESCAPED = re.compile(rb"\\x([0-9a-f]{2})")     # how PyAV writes a byte that is not UTF-8

# FFmpeg describes the connection in its log. The log is on only for that moment, for all threads at
# once, and whatever others say meanwhile is dropped: it could contain an address with a login.
# Very rarely PyAV prints a harmless "exception while handling" of a message from that moment.
_log_is_on = threading.Lock()
logging.getLogger("libav").setLevel(logging.CRITICAL + 1)
av.logging.set_skip_repeated(False)


def read_title(container) -> str:
    """Call this in the thread that reads the stream. Empty if the station sends no title."""
    with _log_is_on:
        av.logging.set_level(av.logging.INFO)
        try:
            description = container.dumps_format()
        finally:
            av.logging.set_level(None)
    return find_title(description)


def find_title(description: str) -> str:
    found = _TITLE.search(description)
    if not found:
        return ""
    raw = _ESCAPED.sub(lambda m: bytes.fromhex(m[1].decode()), _NEXT_LINE.sub(" ", found[1]).encode())
    cut = len(raw) >= _CUT_AT
    try:
        title = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        half_a_letter = cut and exc.reason == "unexpected end of data"
        title = raw[:exc.start].decode("utf-8") if half_a_letter else raw.decode("cp1252", "replace")
    title = "".join(c if c.isprintable() else " " for c in title)
    return hide_secrets(" ".join(title.split())) + "…" * cut
