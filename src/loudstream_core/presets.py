"""CSV presets: ``name,url,email``. Nothing is skipped without saying so."""

import csv
import io
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from .notifier import split_recipients
from .privacy import hide_secrets
from .settings import write_atomic

MAX_STREAMS = 124
_FORMULA = ("=", "+", "-", "@", "\t", "\r")


@dataclass(frozen=True)
class PresetStream:
    name: str
    url: str
    email: str = ""


@dataclass
class PresetReport:
    streams: list[PresetStream] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def is_valid_stream_url(url: str) -> bool:
    if not isinstance(url, str) or any(c in url.strip() for c in "\r\n\t\0 "):
        return False
    try:
        parsed = urllib.parse.urlparse(url.strip())
        return parsed.scheme in ("http", "https") and bool(parsed.hostname)
    except ValueError:
        return False


def _escape(value: str) -> str:
    """Stop spreadsheets from running a cell as a formula."""
    value = (value or "").strip()
    return f"'{value}" if value.startswith(_FORMULA) else value


def _unescape(value: str) -> str:
    value = value.strip()
    return value[1:] if value[:1] == "'" and value[1:].startswith(_FORMULA) else value


def _rows(text: str) -> list[list[str]]:
    """Excel uses ';' in many European locales: take the delimiter that yields most URLs."""
    parsed = [list(csv.reader(io.StringIO(text, newline=""), delimiter=d)) for d in ",;\t"]
    return max(parsed, key=lambda rows: sum(len(r) > 1 and is_valid_stream_url(r[1]) for r in rows))


def load_preset(path: Path, limit: int = MAX_STREAMS, already: frozenset[str] = frozenset()) -> PresetReport:
    """Raises OSError if unreadable and ValueError if not text."""
    raw = Path(path).read_bytes()
    if b"\0" in raw:
        raise ValueError("This is not a CSV text file (save it from Excel as CSV).")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")

    try:
        rows = _rows(text)
    except csv.Error as exc:
        raise ValueError(f"This is not a valid CSV file ({exc}).") from exc
    report, seen = PresetReport(), set(already)
    for number, row in enumerate(rows, 1):
        cells = [_unescape(c) for c in row] + ["", "", ""]
        name, url, email = cells[:3]
        if not any((name, url, email)) or (number == 1 and url.lower() == "url"):
            continue
        label = f"Line {number} ({name or hide_secrets(url) or 'no name'})"
        if not is_valid_stream_url(url):
            report.problems.append(f"{label}: not a valid http/https address, not monitored")
        elif url in seen:
            report.problems.append(f"{label}: duplicate, skipped")
        elif len(report.streams) >= limit:
            report.problems.append(f"{label}: over the limit of {MAX_STREAMS} streams, not monitored")
        else:
            if bad := split_recipients(email)[1]:
                report.problems.append(f"{label}: invalid email {', '.join(bad)}")
            seen.add(url)
            report.streams.append(PresetStream(name, url, email))
    return report


def find_preset(folder: Path, name: str) -> Path | None:
    """Accept a file path or the name of a preset, ignoring case and extension."""
    if Path(name).is_file():
        return Path(name)
    wanted = name.lower().removesuffix(".csv")
    return next((f for f in sorted(folder.glob("*.csv")) if f.stem.lower() == wanted), None)


def save_preset(path: Path, streams: list[PresetStream]) -> None:
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(["name", "url", "email"])
    writer.writerows([_escape(s.name), _escape(s.url), _escape(s.email)] for s in streams)
    write_atomic(Path(path), out.getvalue(), newline="")
