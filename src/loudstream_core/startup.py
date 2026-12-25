"""What LoudStream does at its start, with or without a window."""

import logging
import logging.handlers
import platform
import sys
import tempfile
import threading
from pathlib import Path

from . import __version__
from .monitor import Monitor, smtp_config
from .notifier import Notifier
from .receivers import ReceiverPool
from .settings import Settings
from .store import AlertStore

log = logging.getLogger("loudstream")


def setup_logging(data_dir: Path, file_name: str = "loudstream.log") -> None:
    """Log to a rotating file, and make sure an unexpected error is recorded instead of fatal.

    Each program needs a file of its own: two of them cannot rotate the same one.
    """
    handlers = []
    try:
        (data_dir / "logs").mkdir(parents=True, exist_ok=True)
        handlers.append(logging.handlers.RotatingFileHandler(
            data_dir / "logs" / file_name, maxBytes=2_000_000, backupCount=3, encoding="utf-8"))
    except OSError:
        pass
    if sys.stderr is not None:  # None in the windowed Windows executable
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, handlers=handlers or [logging.NullHandler()],
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")

    # Without its own excepthook PyQt6 aborts the whole program, and with it all monitoring,
    # on any exception raised in a slot.
    def hook(kind, value, trace):
        if issubclass(kind, KeyboardInterrupt):
            sys.__excepthook__(kind, value, trace)
        else:
            log.critical("Unexpected error", exc_info=(kind, value, trace))
    sys.excepthook = hook
    threading.excepthook = lambda a: log.critical(
        "Unexpected error in thread %s", a.thread.name if a.thread else "?",
        exc_info=(a.exc_type, a.exc_value, a.exc_traceback))
    log.info("LoudStream %s, Python %s, %s %s %s", __version__, platform.python_version(),
             platform.system(), platform.release(), platform.machine())


def hold_mutex() -> None:
    """Lets the installer detect a running LoudStream. Freed by Windows when the process ends."""
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.kernel32.CreateMutexW(None, False, "LoudStreamMutex")


def open_alert_store(data_dir: Path, messages: list[str]) -> AlertStore:
    try:
        return AlertStore(data_dir / "alerts.db")
    except Exception as exc:
        log.exception("Alert storage not usable")
        messages.append(f"The alert storage in {data_dir} cannot be used ({exc}).\n"
                        "Alerts work, but unsent emails will be lost when LoudStream closes.")
        return AlertStore(Path(tempfile.mkdtemp(prefix="loudstream-")) / "alerts.db")


def create_monitor(settings: Settings, store: AlertStore) -> tuple[Monitor, ReceiverPool]:
    pool = ReceiverPool()
    return Monitor(settings, store, Notifier(store, smtp_config(settings)), worker_factory=pool.worker), pool
