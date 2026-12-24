"""Keeps secrets contained in stream addresses out of everything people read."""

import re

_ADDRESS = re.compile(r"\b\w+://\S+")
_LOGIN = re.compile(r"(?<=://)[^/?#\s]*@")
_PARAMETER = re.compile(r"([?&;])([^=&;#]*)(=?)([^&;#]*)")
_SECRET_NAME = re.compile(r"pass|pwd|token|secret|key|auth|sig|sess|sid|jwt|hash|hmac|cred|login|user|code|"
                          r"ticket|nonce|policy", re.IGNORECASE)
_LOOKS_RANDOM = re.compile(r"(?=.*\d)(?=.*[a-zA-Z]).{16,}")
_END_OF_TEXT = re.compile(r"['\"),.:\]>]*$")     # belongs to the sentence around the address


def hide_secrets(text: str) -> str:
    """Remove logins and mask parameters that are, or look like, a key; anywhere in a text.

    "http://user:password@host/live?token=abc" becomes "http://host/live?token=***".
    A secret that is part of the path cannot be recognised.
    """
    return _ADDRESS.sub(_clean, text)


def _clean(m: re.Match) -> str:
    path, mark, query = _LOGIN.sub("", m[0]).partition("?")
    return _PARAMETER.sub(_mask, path) + _PARAMETER.sub(_mask, mark + query)


def _mask(m: re.Match) -> str:
    before, name, equals, value = m.groups()
    secret = value if equals else name
    end = _END_OF_TEXT.search(secret)[0]
    if not secret.removesuffix(end):
        return m[0]
    if _LOOKS_RANDOM.match(secret) or (equals and _SECRET_NAME.search(name)):
        return f"{before}{name}=***{end}" if equals else f"{before}***{end}"
    return m[0]
