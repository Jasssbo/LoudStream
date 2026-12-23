"""Storage of the SMTP password: Windows DPAPI, or the system keyring elsewhere."""

import base64
import ctypes
import logging
import sys

log = logging.getLogger(__name__)

_DPAPI = "dpapi:"
_KEYRING = "keyring:stored"
_SERVICE, _ACCOUNT = "LoudStream", "smtp_pass"


class SecretUnavailable(Exception):
    """A password is stored, but this user or computer cannot read it."""


def _dpapi(data: bytes, protect: bool) -> bytes:
    import ctypes.wintypes as wt

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source, result = Blob(len(data), buffer), Blob()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    call = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    call.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                     ctypes.c_void_p, wt.DWORD, ctypes.POINTER(Blob)]
    call.restype = wt.BOOL
    if not call(ctypes.byref(source), None, None, None, None, 0, ctypes.byref(result)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(result.pbData, result.cbData)
    finally:
        free = ctypes.WinDLL("kernel32").LocalFree
        free.argtypes, free.restype = [ctypes.c_void_p], ctypes.c_void_p
        free(ctypes.cast(result.pbData, ctypes.c_void_p))


def _keyring_set(secret: str) -> bool:
    try:
        import keyring
        keyring.set_password(_SERVICE, _ACCOUNT, secret)
        return keyring.get_password(_SERVICE, _ACCOUNT) == secret
    except Exception as exc:  # backends raise many unrelated types
        log.warning("System keyring not usable: %s", exc)
        return False


def protect(secret: str) -> str | None:
    """Return the text to put in the settings file, or None if no secure storage works."""
    if not secret:
        return ""
    if sys.platform == "win32":
        try:
            return _DPAPI + base64.b64encode(_dpapi(secret.encode("utf-8"), True)).decode("ascii")
        except OSError as exc:
            log.error("Windows could not encrypt the password: %s", exc)
            return None
    return _KEYRING if _keyring_set(secret) else None


def reveal(stored: str) -> str:
    """Inverse of :func:`protect`. Plain text from older versions is returned unchanged."""
    if stored.startswith(_DPAPI):
        if sys.platform != "win32":
            raise SecretUnavailable("The saved SMTP password was encrypted on a Windows PC")
        try:
            return _dpapi(base64.b64decode(stored[len(_DPAPI):]), False).decode("utf-8")
        except (OSError, ValueError) as exc:
            raise SecretUnavailable(f"Windows could not decrypt the saved SMTP password: {exc}") from exc
    if stored == _KEYRING:
        try:
            import keyring
            secret = keyring.get_password(_SERVICE, _ACCOUNT)
        except Exception as exc:
            raise SecretUnavailable(f"The system keyring is not available: {exc}") from exc
        if not secret:
            raise SecretUnavailable("The SMTP password is missing from the system keyring")
        return secret
    return stored


def is_plaintext(stored: str) -> bool:
    return bool(stored) and stored != _KEYRING and not stored.startswith(_DPAPI)
