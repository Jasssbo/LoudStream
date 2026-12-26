"""Starts LoudStream as a program of its own, with or without a window. Loads neither Qt nor FFmpeg."""

import os
import subprocess
import sys
from pathlib import Path

from .presets import load_preset
from .settings import SESSION_FILE

_FROZEN = getattr(sys, "frozen", False)
_FOLDER = Path(sys.executable).resolve().parent if _FROZEN else Path(__file__).resolve().parents[1]
_SUFFIX = ".exe" if sys.platform == "win32" else ""
WINDOW, HEADLESS = "LoudStream", "LoudStreamHeadless"
EXE_NAMES = (WINDOW + _SUFFIX, HEADLESS + _SUFFIX)


def has_session(data_dir: Path) -> bool:
    """Also if the user has removed all streams. A damaged file does not look like that: it has no title."""
    path = data_dir / SESSION_FILE
    try:
        report = load_preset(path)
        return bool(report.streams) or (not report.problems and path.read_bytes().startswith(b"name,url"))
    except (OSError, ValueError):
        return False


def program(name: str, *arguments: str) -> list[str]:
    if _FROZEN:
        return [str(_FOLDER / (name + _SUFFIX)), *arguments]
    return [sys.executable, str(_FOLDER / f"{name}.py"), *arguments]


def command(data_dir: Path, headless: bool) -> list[str]:
    """With the streams that were open last; if that is not known, the program opens its default preset."""
    session = ["--preset", str(data_dir / SESSION_FILE)] if has_session(data_dir) else []
    return program(HEADLESS if headless else WINDOW, *session)


def service_for_window(data_dir: Path, preset: str | None, again: bool) -> list[str]:
    """``again``: with the streams that were monitored last, whatever the window was opened with."""
    if again:
        return [*command(data_dir, headless=True), "--for-window"]
    return program(HEADLESS, *(["--preset", preset] if preset else []), "--for-window")


def start(arguments: list[str]) -> subprocess.Popen:
    # The new process must not take over the unpacking state of this one
    env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
    if sys.platform != "win32":
        return subprocess.Popen(arguments, env=env, cwd=_FOLDER, start_new_session=True)
    try:    # it must go on if Windows ends the task that this process belongs to
        return subprocess.Popen(arguments, env=env, cwd=_FOLDER,
                                creationflags=subprocess.CREATE_BREAKAWAY_FROM_JOB)
    except PermissionError:
        return subprocess.Popen(arguments, env=env, cwd=_FOLDER)
