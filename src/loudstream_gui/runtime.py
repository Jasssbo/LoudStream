"""Where the program's own files are, and a small pool for background work."""

import atexit
import gc
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PyQt6.QtCore import QObject, QTimer

from .platform_windows import IS_WINDOWS

# Folder of the executable when packaged, otherwise src/
BASE_DIR = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parents[1]

BACKGROUND = ThreadPoolExecutor(max_workers=4, thread_name_prefix="LoudStreamWorker")
atexit.register(BACKGROUND.shutdown, wait=False, cancel_futures=True)


def bundled(*parts: str) -> Path:
    """Locate a file shipped with the application (source tree, installed, or PyInstaller)."""
    if getattr(sys, "frozen", False):
        roots = (BASE_DIR, BASE_DIR / "_internal", Path(getattr(sys, "_MEIPASS", BASE_DIR)))
    else:
        roots = (BASE_DIR, BASE_DIR.parent / "Windows")     # the icon is there
    return next((r.joinpath(*parts) for r in roots if r.joinpath(*parts).exists()), BASE_DIR.joinpath(*parts))


def find_binary(name: str) -> str | None:
    """Prefer the copy shipped by the Windows installer, then PATH."""
    shipped = BASE_DIR / (f"{name}.exe" if IS_WINDOWS else name)
    return str(shipped) if shipped.is_file() else shutil.which(name)


def collect_garbage_here(parent: QObject, every_ms: int = 5000) -> QTimer:
    """Python collects in whatever thread happens to run, but parts of Qt must be destroyed in this one."""
    gc.disable()
    timer = QTimer(parent)
    timer.timeout.connect(lambda: gc.collect())
    timer.start(every_ms)
    return timer
