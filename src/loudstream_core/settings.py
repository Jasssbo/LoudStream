"""User settings: defaults, validation, storage and migration from version 1.1."""

import json
import logging
import math
import os
import shutil
import sys
import tempfile
import time
from dataclasses import dataclass, field, fields
from pathlib import Path

from . import secrets
from .alerts import AlertPolicy

log = logging.getLogger(__name__)

SESSION_FILE = "last_session.csv"     # the open streams, for a restart by the watchdog

# Version of settings.json. Raise it in every release that adds, renames, removes or redefines a setting:
# an older LoudStream then keeps a copy of the file before it drops what it does not know.
# Older files are converted in SettingsStore.load; a new setting with a default needs no conversion.
VERSION = 2     # 1: LoudStream 1.1, which wrote no version

_READ_TRIES, _READ_AGAIN_SEC = 5, 0.2

_PASSWORD_VARIABLE = "LOUDSTREAM_SMTP_PASS"
SECURITY_MODES = ("ssl", "starttls", "none")
_RANGES = {
    "probesize": (8000, 200000), "analyzeduration": (200000, 3000000), "refresh_ms": (20, 200),
    "waveform_smooth": (1, 16), "silence_threshold_lufs": (-69.0, -20.0),
    "alert_confirm_seconds": (10, 3600), "alert_cooldown_mins": (5, 1440), "smtp_port": (1, 65535),
}
_OLD_KEYS = {"subject": "email_subject", "body": "email_body"}
_V11_RECOVERY_BODY = ("Stream Recovery Notification\n\nStream Name: {stream_name}\nStream URL: {stream_url}\n"
                      "Status: Live & Audio Restored\nTime: {time}\n")


@dataclass
class Settings:
    probesize: int = 150000          # bytes read to recognise the codec
    analyzeduration: int = 1000000   # µs of audio read to recognise the codec
    refresh_ms: int = 100
    waveform_smooth: int = 4
    metering_standard: str = "EBU R128"

    email_subject: str = "[LoudStream] Issue with stream: {stream_name}"
    email_body: str = "Stream URL: {stream_url}\nStream Name: {stream_name}\n\nIssue description:\n"

    silence_alerts_enabled: bool = True
    silence_threshold_lufs: float = -45.0
    alert_confirm_seconds: int = 30
    alert_cooldown_mins: int = 60
    channel_alerts_enabled: bool = True     # one side of a stereo stream is silent
    global_alert_email: str = ""
    keep_running: bool = False      # the watchdog starts LoudStream after a login or a crash

    without_window: bool = False    # closing the window leaves LoudStreamHeadless running

    smtp_enabled: bool = False
    smtp_host: str = ""
    smtp_port: int = 465
    smtp_security: str = "ssl"
    smtp_user: str = ""
    smtp_from: str = ""
    smtp_pass: str = field(default="", repr=False)

    alert_subject: str = "[LoudStream ALERT] Stream DOWN / SILENT: {stream_name}"
    alert_body: str = ("Stream Alert Notification\n\nStream Name: {stream_name}\nStream URL: {stream_url}\n"
                       "Reason: {reason}\nDown Duration: {down_duration}\nTime: {time}\n")
    unstable_subject: str = "[LoudStream WARNING] Stream UNSTABLE: {stream_name}"
    unstable_body: str = ("Stream Stability Warning\n\nStream Name: {stream_name}\nStream URL: {stream_url}\n"
                          "The stream keeps going up and down.\nLatest problem: {reason}\n"
                          "Unstable for: {down_duration}\nTime: {time}\n\n"
                          "The next email follows when it is stable, or down for good.\n")
    recovery_subject: str = "[LoudStream RECOVERY] Stream RECOVERED: {stream_name}"
    recovery_body: str = ("Stream Recovery Notification\n\nStream Name: {stream_name}\n"
                          "Stream URL: {stream_url}\nStatus: Live & Audio Restored\n"
                          "Problem lasted: {down_duration}\nTime: {time}\n")

    @property
    def fps(self) -> float:
        return 1000 / self.refresh_ms

    @property
    def password(self) -> str:
        """The environment variable wins, and is never written to disk."""
        return os.environ.get(_PASSWORD_VARIABLE, self.smtp_pass)

    def alert_policy(self) -> AlertPolicy:
        return AlertPolicy(confirm_sec=float(self.alert_confirm_seconds),
                           reminder_sec=self.alert_cooldown_mins * 60.0)


def _coerce(name: str, value, default):
    """Return a valid value of the type of ``default`` or raise ValueError."""
    if isinstance(default, bool):
        if not isinstance(value, bool):
            raise ValueError("must be true or false")
        return value
    if isinstance(default, str):
        if not isinstance(value, str):
            raise ValueError("must be text")
        if name == "smtp_security" and value not in SECURITY_MODES:
            raise ValueError(f"must be one of {', '.join(SECURITY_MODES)}")
        return value
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("must be a number")
    low, high = _RANGES[name]
    if not low <= value <= high:
        raise ValueError(f"must be between {low} and {high}")
    return type(default)(value)


def _from_v11(data: dict) -> dict:
    data = {_OLD_KEYS.get(k, k): v for k, v in data.items()}
    if "smtp_tls" in data and "smtp_security" not in data:
        tls = data.pop("smtp_tls")
        data["smtp_security"] = "ssl" if data.get("smtp_port") == 465 else "starttls" if tls else "none"
    if data.get("recovery_body") == _V11_RECOVERY_BODY:
        del data["recovery_body"]
    data.pop("silence_alert_mins", None)  # replaced by alert_confirm_seconds, deliberately not converted
    return data


def _version(data: dict) -> int:
    version = data.get("version")
    return version if type(version) is int and version > 0 else 1


class SettingsStore:
    """Reads and writes ``settings.json``. ``warnings`` collects what the user must be told."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._good_path = self.path.with_name("settings.last-good.json")
        self.usable = True      # False: neither the file nor its copy; then the emails are off
        self.warnings: list[str] = []
        self._newer: tuple[Path, str] | None = None     # file of a newer LoudStream: where to keep it
        self._stored_pass = ""      # exactly as in the file
        self._revealed_pass = ""    # what it decrypted to

    def load(self, repair: bool = True) -> Settings:
        """If the file cannot be used, the last good settings are. ``repair``: put them in its place.

        Only the window repairs, because it tells the user. Every other program leaves the file alone
        and finds the problem again, until somebody has seen it.
        """
        settings = Settings()
        self.usable = True
        try:
            text = self._read()
            data = self._parse(text)
        except FileNotFoundError:
            good = self._last_good()
            if good is None:
                return settings         # a new installation
            if repair:
                self._restore(good)
            self._warn("The settings file is missing. The last good settings are in use. Please check them.")
            text, data = good, self._parse(good)
        except (OSError, ValueError) as exc:
            fault = (f"The settings could not be read ({exc})" if isinstance(exc, OSError)
                     else f"The settings file is damaged ({exc})")
            good = self._last_good()
            if repair and not isinstance(exc, OSError):
                fault += self._put_aside(good)
            if good is None:
                self.usable = False
                self._warn(f"{fault}. Defaults are in use: alert emails are OFF until you configure them "
                           "again.")
                return settings
            self._warn(f"{fault}. The last good settings are in use. Please check them.")
            text, data = good, self._parse(good)
        else:
            self._keep_good(text)
        version = _version(data)
        if version > VERSION:
            backup = self.path.with_name(f"{self.path.name}.v{version}.bak")
            self._newer = backup, text
            self._warn("The settings were saved by a newer version of LoudStream. Options unknown to this "
                       f"version are ignored. If you save, the newer file is kept as {backup.name}.")
        self._apply(settings, _from_v11(data) if version == 1 else data)
        return settings

    def _read(self) -> str:
        """Another program, e.g. a virus scanner, can hold the file for a moment."""
        for _ in range(_READ_TRIES - 1):
            try:
                return self.path.read_text(encoding="utf-8")
            except FileNotFoundError:
                raise
            except OSError:
                time.sleep(_READ_AGAIN_SEC)
        return self.path.read_text(encoding="utf-8")

    @staticmethod
    def _parse(text: str) -> dict:
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError("not a settings file")
        return data

    def _last_good(self) -> str | None:
        try:
            text = self._good_path.read_text(encoding="utf-8")
            self._parse(text)
            return text
        except (OSError, ValueError):
            return None

    def _keep_good(self, text: str) -> None:
        try:
            if self._last_good() != text:
                write_atomic(self._good_path, text)
        except OSError as exc:
            log.warning("Could not keep a copy of the settings: %s", exc)

    def _put_aside(self, good: str | None) -> str:
        """Keep the damaged file under another name. Returns what to add to the message."""
        backup = self.path.with_name(f"{self.path.name}.{int(time.time())}.bak")
        try:
            os.replace(self.path, backup)
        except OSError as exc:
            log.error("The damaged settings file could not be moved away: %s", exc)
            return ""
        if good is not None:
            self._restore(good)
        return f" and has been kept as {backup.name}"

    def _restore(self, good: str) -> None:
        """If this fails, e.g. on a full disk, the next start finds the file missing and tries again."""
        try:
            write_atomic(self.path, good)
        except OSError as exc:
            log.error("The settings file could not be repaired: %s", exc)

    def _apply(self, settings: Settings, data: dict) -> None:
        for f in fields(Settings):
            if f.name not in data or f.name == "smtp_pass":
                continue
            default = getattr(settings, f.name)
            try:
                setattr(settings, f.name, _coerce(f.name, data[f.name], default))
            except ValueError as exc:
                self._warn(f"Setting '{f.name}' {exc}; using {default!r}.")
        stored = data.get("smtp_pass", "")
        self._stored_pass = stored if isinstance(stored, str) else ""
        try:
            settings.smtp_pass = self._revealed_pass = secrets.reveal(self._stored_pass)
        except secrets.SecretUnavailable as exc:
            if _PASSWORD_VARIABLE in os.environ:
                return      # it is not needed
            self._warn(f"{exc}. Enter the password again in Options, or alert emails will fail.")

    def _warn(self, text: str) -> None:
        log.warning(text)
        self.warnings.append(text)

    def needs_plaintext(self, settings: Settings) -> bool:
        """True if saving would write the password unencrypted, so the user can be asked first."""
        return secrets.is_plaintext(self._protected(settings))

    def _protected(self, settings: Settings) -> str:
        unchanged = settings.smtp_pass == self._revealed_pass
        if unchanged and not secrets.is_plaintext(self._stored_pass):
            return self._stored_pass  # also keeps a password that is only unreadable right now
        protected = secrets.protect(settings.smtp_pass)
        return settings.smtp_pass if protected is None else protected

    def save(self, settings: Settings) -> None:
        """Write atomically: after a crash the file is either the old or the new version."""
        if self._newer:
            write_atomic(*self._newer)
            self._newer = None
        data = {"version": VERSION} | {f.name: getattr(settings, f.name) for f in fields(Settings)}
        data["smtp_pass"] = self._protected(settings)
        text = json.dumps(data, indent=2, ensure_ascii=False)
        write_atomic(self.path, text)
        self._keep_good(text)
        self._stored_pass, self._revealed_pass = data["smtp_pass"], settings.smtp_pass


def write_atomic(path: Path, text: str, newline: str | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")  # created with mode 0600
    try:
        with open(fd, "w", encoding="utf-8", newline=newline) as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def user_data_dir() -> Path:
    if override := os.environ.get("LOUDSTREAM_HOME"):
        return Path(override)
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "LoudStream"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "LoudStream"


def migrate_v11(data_dir: Path, old_dirs: list[Path]) -> None:
    """Copy presets and settings of version 1.1 once. The old files are never modified."""
    marker = data_dir / ".migrated"
    if marker.exists():
        return
    presets = data_dir / "presets"
    presets.mkdir(parents=True, exist_ok=True)
    for old in old_dirs:
        for source in sorted((old / "presets").glob("*.csv")):
            if not (presets / source.name).exists():
                shutil.copyfile(source, presets / source.name)
        source = old / "email_template.json"
        if source.is_file() and not (data_dir / "settings.json").exists():
            try:
                write_atomic(data_dir / "settings.json", source.read_text(encoding="utf-8"))
                log.info("Settings copied from %s", source)
            except (OSError, ValueError) as exc:
                log.error("Could not copy old settings from %s: %s", source, exc)
                return  # no marker: try again next time
    marker.touch()
