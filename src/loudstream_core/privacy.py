"""Keeps logins contained in stream addresses out of everything people read."""

import re

_LOGIN = re.compile(r"(?<=://)[^/?#\s'\"]*@")


def hide_login(text: str) -> str:
    """"http://user:password@host/live" becomes "http://host/live", anywhere in a text."""
    return _LOGIN.sub("", text)
