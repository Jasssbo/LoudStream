"""Verification of the certificates of HTTPS streams, which FFmpeg leaves off by default."""

import socket
import ssl
import sys
import urllib.parse

_TIMEOUT_SEC = 10


def ffmpeg_options() -> dict[str, str]:
    """On Windows FFmpeg uses the certificates of the system. The Linux build of PyAV does not find
    them and would refuse every server, so it is told where they are."""
    options = {"tls_verify": "1"}
    if sys.platform != "win32" and (file := ssl.get_default_verify_paths().cafile):
        options["ca_file"] = file
    return options


def certificate_problem(url: str) -> str:
    """FFmpeg only says "Input/output error": ask the server again to find out. Empty if it is fine."""
    try:
        parts = urllib.parse.urlsplit(url)
        address = (parts.hostname, parts.port or 443)
        with socket.create_connection(address, timeout=_TIMEOUT_SEC) as plain:
            with ssl.create_default_context().wrap_socket(plain, server_hostname=parts.hostname):
                return ""
    except ssl.SSLCertVerificationError as exc:
        return f"The server's certificate is not valid: {exc.verify_message}"
    except (OSError, ValueError, OverflowError):
        return ""
