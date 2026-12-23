"""
LoudStream v1.2 - desktop front end
Copyright (C) 2026 Andrea Mazzurana

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program.  If not, see <https://www.gnu.org/licenses/>.

====================
Shows up to 16 stereo HTTP audio streams: waveform, spectrum, short-term LUFS
and phase correlation. Decoding, alert rules and email live in the Qt-free package
loudstream_core; this file only displays its results and passes on commands.

Usage:
    python LoudStream.py [preset]
"""

import argparse
import atexit
import ctypes
import json
import logging
import logging.handlers
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Dict

import numpy as np
import pyqtgraph as pg

from loudstream_core import __version__
from loudstream_core.alerts import Problem, State
from loudstream_core.monitor import Monitor, fill_template, smtp_config
from loudstream_core.notifier import Notifier, SmtpConfig, deliver, describe_error, split_recipients
from loudstream_core.presets import MAX_STREAMS, PresetStream, is_valid_stream_url, load_preset, save_preset
from loudstream_core.settings import SECURITY_MODES, Settings, SettingsStore, migrate_v11, user_data_dir
from loudstream_core.store import AlertStore
from loudstream_core.stream_worker import WAVEFORM_HISTORY, DisplayData

log = logging.getLogger("loudstream")

# Disable antialiasing globally for performance
pg.setConfigOptions(antialias=False)

from PyQt6.QtWidgets import (QApplication, QMainWindow, QWidget, QGridLayout, QVBoxLayout,
    QHBoxLayout, QPushButton, QLineEdit, QLabel, QFrame, QScrollArea, QInputDialog,
    QMessageBox, QProgressBar, QTextEdit, QComboBox, QFileDialog, QDialog, QSlider,
    QGroupBox, QSpinBox, QCheckBox, QSizePolicy)
from PyQt6.QtCore import Qt, QTimer, pyqtSignal, QObject, QAbstractNativeEventFilter
from PyQt6.QtGui import QColor, QPalette, QFont, QIcon

# ── OS Detection ────────────────────────────────────────────────────────────
IS_WINDOWS = platform.system() == "Windows"

# ── Windows Job Object ──────────────────────────────────────────────────────
# All ffmpeg/ffplay processes are assigned to this Job Object:
#   - appear as children of LoudStream.exe in the process tree
#   - are killed automatically by the kernel if the parent app crashes
_win_job = None

if IS_WINDOWS:
    try:
        import ctypes.wintypes as _wt

        _KERNEL32 = ctypes.windll.kernel32

        # Win32 Constants
        _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
        _JobObjectExtendedLimitInformation   = 9

        class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit",     ctypes.c_int64),
                ("LimitFlags",             _wt.DWORD),
                ("MinimumWorkingSetSize",   ctypes.c_size_t),
                ("MaximumWorkingSetSize",   ctypes.c_size_t),
                ("ActiveProcessLimit",      _wt.DWORD),
                ("Affinity",               ctypes.c_size_t),
                ("PriorityClass",          _wt.DWORD),
                ("SchedulingClass",        _wt.DWORD),
            ]

        class _IO_COUNTERS(ctypes.Structure):
            _fields_ = [(f, ctypes.c_uint64) for f in (
                "ReadOperationCount","WriteOperationCount","OtherOperationCount",
                "ReadTransferCount","WriteTransferCount","OtherTransferCount")]

        class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo",                _IO_COUNTERS),
                ("ProcessMemoryLimit",    ctypes.c_size_t),
                ("JobMemoryLimit",        ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed",     ctypes.c_size_t),
            ]

        _job_handle = _KERNEL32.CreateJobObjectW(None, None)
        if _job_handle:
            _info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            _info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            _KERNEL32.SetInformationJobObject(
                _job_handle,
                _JobObjectExtendedLimitInformation,
                ctypes.byref(_info),
                ctypes.sizeof(_info)
            )
            _win_job = _job_handle

    except Exception as _e:
        log.warning("Windows Job Object not available: %s", _e)
        _win_job = None


def _assign_to_job(proc: "subprocess.Popen"):
    """Assign a child process to the App's Job Object (Windows only)."""
    if not IS_WINDOWS or _win_job is None:
        return
    try:
        ph = ctypes.windll.kernel32.OpenProcess(0x1F0FFF, False, proc.pid)
        if ph:
            ctypes.windll.kernel32.AssignProcessToJobObject(_win_job, ph)
            ctypes.windll.kernel32.CloseHandle(ph)
    except Exception:
        pass

# ── Base Directory & OS Helpers ─────────────────────────────────────────────
if getattr(sys, 'frozen', False):
    _BASE_DIR = Path(sys.executable).parent
else:
    _BASE_DIR = Path(__file__).parent


def _setup_logging(data_dir: Path):
    """Log to a rotating file, and make sure an unexpected error is recorded instead of fatal."""
    handlers = []
    try:
        (data_dir / "logs").mkdir(parents=True, exist_ok=True)
        handlers.append(logging.handlers.RotatingFileHandler(
            data_dir / "logs" / "loudstream.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"))
    except OSError:
        pass
    if sys.stderr is not None:  # None in the windowed Windows executable
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, handlers=handlers or [logging.NullHandler()],
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")

    # Without its own excepthook PyQt6 aborts the whole program, and with it all monitoring,
    # on any exception raised in a slot.
    def _hook(kind, value, trace):
        if issubclass(kind, KeyboardInterrupt):
            sys.__excepthook__(kind, value, trace)
        else:
            log.critical("Unexpected error", exc_info=(kind, value, trace))
    sys.excepthook = _hook
    threading.excepthook = lambda a: log.critical(
        "Unexpected error in thread %s", a.thread.name if a.thread else "?",
        exc_info=(a.exc_type, a.exc_value, a.exc_traceback))


def _find_binary(name: str) -> str | None:
    """Find bundled binary in _BASE_DIR first (for Windows installer), falling back to PATH."""
    exe_name = f"{name}.exe" if IS_WINDOWS else name
    bundled = _BASE_DIR / exe_name
    if bundled.is_file():
        return str(bundled)
    return shutil.which(name)

# ── Background Executor (player cleanup, SMTP test) ─────────────────────────
_BG_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="LoudStreamWorker")

def _shutdown_bg_executor():
    try:
        _BG_EXECUTOR.shutdown(wait=False, cancel_futures=True)
    except Exception:
        pass

atexit.register(_shutdown_bg_executor)


_WAVEFORM_X = np.arange(WAVEFORM_HISTORY, dtype=np.float32)  # shared X-axis

# Replaced as a whole, never modified, when options are applied
CONFIG = Settings()


# ── Metering Standard (LUFS / Phase Correlation coloring) ────────────────────
@dataclass
class MeteringStandard:
    name: str
    lufs_target: float
    lufs_tolerance: float      # Green zone: target ± tolerance (typically 2)
    lufs_warning: float        # Yellow extends this much beyond green (typically 3, so ±5 total)
    corr_warning: float        # Warning threshold for phase correlation (typically 0.3)
    corr_critical: float       # Critical threshold for phase correlation (typically 0.0)
    description: str
    
    def get_lufs_color(self, lufs: float) -> str:
        if lufs <= -60: return TEXT_DIM
        # Green zone: target ± tolerance
        green_min = self.lufs_target - self.lufs_tolerance
        green_max = self.lufs_target + self.lufs_tolerance
        # Yellow zone extends warning dB beyond green
        yellow_min = green_min - self.lufs_warning
        yellow_max = green_max + self.lufs_warning
        if green_min <= lufs <= green_max:
            return GREEN
        if yellow_min <= lufs <= yellow_max:
            return YELLOW
        return RED
    
    def get_corr_color(self, corr: float) -> str:
        """Color for stereo phase correlation: Green=healthy, Yellow=warning, Red=problem."""
        if corr >= self.corr_warning:
            return GREEN    # Healthy stereo or mono
        if corr >= self.corr_critical:
            return YELLOW   # Low correlation — warning
        return RED          # Out of phase — critical


# ── Metering standards ──────────────────────────────────────────────────────
def _bundled(*parts: str) -> Path:
    """Locate a file shipped with the application (source tree, installed, or PyInstaller)."""
    roots = (_BASE_DIR, _BASE_DIR / "_internal", Path(getattr(sys, "_MEIPASS", _BASE_DIR)))
    return next((r.joinpath(*parts) for r in roots if r.joinpath(*parts).exists()), _BASE_DIR.joinpath(*parts))

_METERING_STANDARDS_FILE = _bundled("customization", "metering_standards", "standards.json")

def _load_metering_standards() -> Dict[str, MeteringStandard]:
    """Load metering standards from JSON file."""
    standards = {}
    try:
        with open(_METERING_STANDARDS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        for name, values in data.items():
            standards[name] = MeteringStandard(
                name=name,
                lufs_target=values["lufs_target"],
                lufs_tolerance=values.get("lufs_tolerance", 2.0),  # Default: ±2 LUFS for green
                lufs_warning=values.get("lufs_warning", 3.0),      # Default: additional ±3 for yellow
                corr_warning=values.get("corr_warning", 0.3),
                corr_critical=values.get("corr_critical", 0.0),
                description=values["description"]
            )
    except Exception as e:
        log.error("Could not load metering standards: %s", e)
        # Minimal fallback if file doesn't exist
        standards["EBU R128"] = MeteringStandard(
            name="EBU R128", lufs_target=-23.0, lufs_tolerance=2.0,
            lufs_warning=3.0, corr_warning=0.3, corr_critical=0.0,
            description="European broadcast standard"
        )
    return standards

METERING_STANDARDS: Dict[str, MeteringStandard] = _load_metering_standards()

def get_current_metering_standard() -> MeteringStandard:
    """Return the currently active metering standard."""
    return METERING_STANDARDS.get(CONFIG.metering_standard, next(iter(METERING_STANDARDS.values())))


# ── Colours ─────────────────────────────────────────────────────────────────
BG_DARK   = "#0d0f14"
BG_CARD   = "#13161e"
BG_CARD2  = "#1a1d26"
ACCENT    = "#00e5ff"
ACCENT2   = "#7b2fff"
GREEN     = "#00ff88"
YELLOW    = "#ffcc00"
RED       = "#ff3355"
GRAY      = "#3a3f52"
GRAY2     = "#5a6080"
TEXT      = "#e0e4f0"
TEXT_DIM  = "#7a80a0"
CLOSE_BTN = "#ffffff"

# ── Registry of running ffplay processes ─────────────────────────────────────────
_ffplay_procs: list[subprocess.Popen] = []
_ffplay_lock = threading.Lock()

def _register_proc(proc: subprocess.Popen):
    with _ffplay_lock: _ffplay_procs.append(proc)

def _unregister_proc(proc: subprocess.Popen):
    with _ffplay_lock:
        try: _ffplay_procs.remove(proc)
        except ValueError: pass

def kill_all_ffplay():
    with _ffplay_lock: procs = list(_ffplay_procs)
    for proc in procs:
        try:
            if proc.poll() is None: proc.kill()
            proc.wait(timeout=2)
        except Exception: pass
    with _ffplay_lock: _ffplay_procs.clear()

atexit.register(kill_all_ffplay)


# ── Audio preview thread ─────────────────────────────────────
class AudioPlayer(QObject):
    stopped = pyqtSignal()

    def __init__(self, url: str):
        super().__init__()
        self.url, self._stop_event = url, threading.Event()
        self._proc, self._lock, self._thread = None, threading.Lock(), None

    def start(self):
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop_event.set()
        # Kill the process at once to release the waiting thread
        with self._lock: proc = self._proc
        if proc:
            try:
                if proc.poll() is None: proc.kill()
            except Exception: pass
        thread_to_join = self._thread
        self._thread = None
        if thread_to_join and thread_to_join.is_alive():
            def _async_join():
                try:
                    thread_to_join.join(timeout=2.0)
                    if thread_to_join.is_alive():
                        with self._lock: p = self._proc
                        if p:
                            try: p.kill(); p.wait(timeout=1)
                            except Exception: pass
                except Exception: pass
            _BG_EXECUTOR.submit(_async_join)

    def _run(self):
        # Low-latency flags matching StreamWorker, using CONFIG settings
        ffplay_bin = _find_binary("ffplay") or "ffplay"
        cmd = [ffplay_bin, "-nodisp",
               "-protocol_whitelist", "http,https,tcp,tls,crypto,data",
               "-fflags", "+nobuffer+flush_packets", "-flags", "low_delay",
               "-probesize", str(CONFIG.probesize), "-analyzeduration", str(CONFIG.analyzeduration),
               "-timeout", "15000000", "-rw_timeout", "15000000",
               "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5",
               "-vn", self.url]
        popen_kw = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        if IS_WINDOWS: popen_kw["creationflags"] = subprocess.CREATE_NO_WINDOW
        proc = None
        try:
            proc = subprocess.Popen(cmd, **popen_kw)
            _assign_to_job(proc)
            _register_proc(proc)
            with self._lock: self._proc = proc
            if self._stop_event.is_set():
                proc.kill()
            else:
                while not self._stop_event.is_set():
                    if proc.poll() is not None: break
                    time.sleep(0.1)
                if proc.poll() is None: proc.kill()
        except Exception as exc:
            log.error("Audio preview failed (is ffplay installed?): %s", exc)
        finally:
            if proc:
                try: proc.wait(timeout=3)
                except Exception:
                    try: proc.kill(); proc.wait(timeout=1)
                    except Exception: pass
                _unregister_proc(proc)
            with self._lock: self._proc = None
            try: self.stopped.emit()
            except RuntimeError: pass


# ── Dialog Options ──────────────────────────────────────────────────────
class OptionsDialog(QDialog):
    """Edits a copy of the settings; nothing changes until Apply."""

    config_changed = pyqtSignal()
    _smtp_test_done_sig = pyqtSignal(bool, str, str)

    # ── shared slider style ───────────────────────────────────────────
    _SLIDER_STYLE = f"""
        QSlider {{
            min-height: 24px;
        }}
        QSlider::groove:horizontal {{
            height: 6px;
            background: {GRAY};
            border-radius: 3px;
            margin: 0 7px;
        }}
        QSlider::sub-page:horizontal {{
            height: 6px;
            background: {ACCENT};
            border-radius: 3px;
            margin: 0 7px;
        }}
        QSlider::handle:horizontal {{
            background: {ACCENT};
            width: 14px;
            height: 14px;
            border-radius: 7px;
            margin: -4px -7px;
        }}
    """

    def __init__(self, store: SettingsStore, parent=None):
        super().__init__(parent)
        self._store = store
        self.setWindowTitle("⚙ Options")
        self.setMinimumSize(820, 600)
        self.resize(820, 800)
        self.setStyleSheet(f"""
            QDialog {{ background: {BG_DARK}; color: {TEXT}; }}
            QGroupBox {{
                background: {BG_CARD};
                border: 1px solid {GRAY};
                border-radius: 6px;
                margin-top: 18px;
                padding: 16px 14px 12px 14px;
                font-family: 'Courier New';
                font-weight: bold;
                font-size: 15px;
                color: {ACCENT};
            }}
            QGroupBox::title {{
                subcontrol-origin: margin;
                left: 12px;
                padding: 0 8px;
            }}
            QLabel {{ color: {TEXT_DIM}; font-family: 'Courier New'; font-size: 14px; }}
            QPushButton {{
                background: {ACCENT2}; color: white; border: none;
                border-radius: 5px; padding: 12px 24px;
                font-weight: bold; font-size: 15px; font-family: 'Courier New';
            }}
            QPushButton:hover {{ background: #9040ff; }}
            QSpinBox {{
                background: {BG_CARD2}; color: {TEXT};
                border: 1px solid {GRAY}; border-radius: 4px;
                padding: 6px 10px; font-family: 'Courier New'; font-size: 15px;
            }}
            QSpinBox::up-button {{
                subcontrol-origin: border;
                subcontrol-position: top right;
                width: 20px;
                border-left: 1px solid {GRAY};
                border-bottom: 1px solid {GRAY};
                border-top-right-radius: 4px;
            }}
            QSpinBox::down-button {{
                subcontrol-origin: border;
                subcontrol-position: bottom right;
                width: 20px;
                border-left: 1px solid {GRAY};
                border-bottom-right-radius: 4px;
            }}
            QSpinBox::up-arrow {{
                image: url("data:image/svg+xml;charset=utf-8,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20viewBox%3D%220%200%2024%2024%22%3E%3Cpath%20fill%3D%22white%22%20d%3D%22M7%2014l5-5%205%205z%22%2F%3E%3C%2Fsvg%3E");
                width: 12px; height: 12px;
            }}
            QSpinBox::down-arrow {{
                image: url("data:image/svg+xml;charset=utf-8,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20viewBox%3D%220%200%2024%2024%22%3E%3Cpath%20fill%3D%22white%22%20d%3D%22M7%2010l5%205%205-5z%22%2F%3E%3C%2Fsvg%3E");
                width: 12px; height: 12px;
            }}
            QComboBox {{
                background: {BG_CARD2}; color: {TEXT};
                border: 1px solid {GRAY}; border-radius: 4px;
                padding: 6px 12px; font-family: 'Courier New'; font-size: 15px;
                min-height: 28px;
            }}
            QComboBox QAbstractItemView {{
                background: {BG_CARD2}; color: {TEXT};
                selection-background-color: {ACCENT2};
                font-family: 'Courier New'; font-size: 15px;
            }}
        """)
        self._build_ui()
        self._smtp_test_done_sig.connect(self._on_smtp_test_result)

    # ── helper: one row of label + slider + spinbox + info ─────────────
    def _make_slider_row(self, parent_layout, label: str, min_v: int, max_v: int,
                         value: int, fmt: str, tip: str = "") -> tuple:
        """
        Create label + slider + editable spinbox + info label in one row.
        Slider and spinbox follow each other.
        Returns (slider, spinbox, info_label).
        """
        row = QHBoxLayout()
        row.setSpacing(10)

        lbl = QLabel(label)
        lbl.setFixedWidth(180)
        lbl.setStyleSheet(f"color: {TEXT}; font-size: 14px; font-family: 'Courier New';")
        if tip:
            lbl.setToolTip(tip)

        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(min_v, max_v)
        slider.setValue(value)
        slider.setFixedHeight(28)
        slider.setFixedWidth(220)
        slider.setStyleSheet(self._SLIDER_STYLE)

        # Editable spinbox synchronised with the slider
        spinbox = QSpinBox()
        spinbox.setRange(min_v, max_v)
        spinbox.setValue(value)
        spinbox.setFixedWidth(80)
        spinbox.setFixedHeight(32)
        spinbox.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        spinbox.setStyleSheet(f"""
            QSpinBox {{
                background: {BG_CARD2}; color: {ACCENT};
                border: 1px solid {GRAY2}; border-radius: 4px;
                padding: 4px 8px;
                font-family: 'Courier New'; font-size: 14px;
            }}
            QSpinBox:focus {{
                border: 1px solid {ACCENT};
            }}
        """)
        if tip:
            spinbox.setToolTip(tip)

        # Extra information (unit, ms, FPS, ...)
        info_lbl = QLabel(fmt.format(value))
        info_lbl.setFixedWidth(100)
        info_lbl.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        info_lbl.setStyleSheet(f"color: {TEXT_DIM}; font-family: 'Courier New'; font-size: 13px;")

        # Two-way synchronisation slider ↔ spinbox
        slider.valueChanged.connect(spinbox.setValue)
        spinbox.valueChanged.connect(slider.setValue)

        row.addWidget(lbl)
        row.addWidget(slider)
        row.addWidget(spinbox)
        row.addWidget(info_lbl)
        parent_layout.addLayout(row)
        return slider, spinbox, info_lbl

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.setContentsMargins(20, 16, 20, 16)

        # ── Header row: Author + Title ─────────────────────────────────────
        header_row = QHBoxLayout()
        header_row.setSpacing(10)
        
        author_lbl = QLabel("Made by: Andrea Mazzurana")
        author_lbl.setStyleSheet(f"color: {TEXT_DIM}; font-size: 12px; font-family: 'Courier New'; font-style: italic;")
        author_lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header_row.addWidget(author_lbl)
        
        header_row.addStretch()
        
        title = QLabel("⚙ OPTIONS")
        title.setStyleSheet(
            f"color: {ACCENT}; font-size: 20px; font-weight: bold; font-family: 'Courier New';")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header_row.addWidget(title)
        
        header_row.addStretch()
        
        # Spacer to balance the author label width
        spacer_lbl = QLabel()
        spacer_lbl.setFixedWidth(150)
        header_row.addWidget(spacer_lbl)
        
        layout.addLayout(header_row)

        note = QLabel("Probing changes apply at the next connection, everything else immediately.")
        note.setStyleSheet(f"color: {TEXT_DIM}; font-size: 14px; font-family: 'Courier New';")
        note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(note)

        # ── Scroll area ────────────────────────────────────
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet(f"""
            QScrollArea {{ background: transparent; border: none; }}
            QScrollBar:vertical {{
                background: {BG_CARD}; width: 10px; border-radius: 5px;
            }}
            QScrollBar::handle:vertical {{
                background: {GRAY}; border-radius: 5px; min-height: 30px;
            }}
            QScrollBar::handle:vertical:hover {{
                background: {ACCENT};
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0px;
            }}
        """)
        
        scroll_content = QWidget()
        scroll_layout = QVBoxLayout(scroll_content)
        scroll_layout.setSpacing(12)
        scroll_layout.setContentsMargins(0, 0, 10, 0)

        # ════════════════════════════════════════════════════════════════
        # Group: stream probing
        # ════════════════════════════════════════════════════════════════
        grp_ff = QGroupBox("Stream Probing Parameters")
        ff_layout = QVBoxLayout(grp_ff)
        ff_layout.setSpacing(8)

        # Probesize
        self._probe_slider, self._probe_spin, self._probe_val = self._make_slider_row(
            ff_layout,
            "Probesize (KB)",
            min_v=8, max_v=200, value=CONFIG.probesize // 1000,
            fmt="KB",
            tip="Bytes analyzed on connection to detect stream codec. Less = faster, more = stable"
        )
        self._probe_slider.valueChanged.connect(
            lambda v: self._probe_val.setText("KB"))

        # Analyze duration
        self._analyze_slider, self._analyze_spin, self._analyze_val = self._make_slider_row(
            ff_layout,
            "Analyze duration (ms)",
            min_v=200, max_v=3000, value=CONFIG.analyzeduration // 1000,
            fmt="ms",
            tip="Initial stream analysis duration. Less = faster connection"
        )
        self._analyze_slider.valueChanged.connect(
            lambda v: self._analyze_val.setText("ms"))

        scroll_layout.addWidget(grp_ff)

        # ════════════════════════════════════════════════════════════════
        # Group: display
        # ════════════════════════════════════════════════════════════════
        grp_disp = QGroupBox("Display")
        disp_layout = QVBoxLayout(grp_disp)
        disp_layout.setSpacing(8)

        # Refresh rate
        self._refresh_slider, self._refresh_spin, self._refresh_val = self._make_slider_row(
            disp_layout,
            "Refresh UI (ms)",
            min_v=20, max_v=200, value=CONFIG.refresh_ms,
            fmt="ms",
            tip="UI refresh interval. 20ms=50FPS (smooth), 100ms=10FPS (light)"
        )
        self._refresh_slider.valueChanged.connect(
            lambda v: self._refresh_val.setText(f"ms ({1000//v} FPS)"))

        # Waveform smoothing
        self._smooth_slider, self._smooth_spin, self._smooth_val = self._make_slider_row(
            disp_layout,
            "Waveform smoothing",
            min_v=1, max_v=16, value=CONFIG.waveform_smooth,
            fmt="×",
            tip="Waveform decimation. 1=max detail/CPU, 16=very smooth/light"
        )
        self._smooth_slider.valueChanged.connect(
            lambda v: self._smooth_val.setText(
                f"{'Max detail' if v==1 else ('Max smooth' if v==16 else '×')}"))

        scroll_layout.addWidget(grp_disp)

        # ════════════════════════════════════════════════════════════════
        # Group: metering standard (LUFS / correlation colours)
        # ════════════════════════════════════════════════════════════════
        grp_meter = QGroupBox("Standard Metering (LUFS / Phase Coloring)")
        meter_layout = QVBoxLayout(grp_meter)
        meter_layout.setSpacing(8)

        # Combobox standard
        std_row = QHBoxLayout()
        std_row.setSpacing(12)
        std_lbl = QLabel("Standard")
        std_lbl.setFixedWidth(200)
        std_lbl.setStyleSheet(f"color: {TEXT}; font-size: 14px; font-family: 'Courier New';")
        std_lbl.setToolTip("Select the standard for LUFS and Phase Correlation meter coloring")
        
        self._metering_combo = QComboBox()
        self._metering_combo.setMinimumHeight(28)
        
        # All available standards
        for std_name in METERING_STANDARDS.keys():
            self._metering_combo.addItem(std_name, std_name)
        
        current_idx = max(0, self._metering_combo.findData(CONFIG.metering_standard))
        self._metering_combo.setCurrentIndex(current_idx)
        
        std_row.addWidget(std_lbl)
        std_row.addWidget(self._metering_combo, 1)
        meter_layout.addLayout(std_row)

        # Description of the standard
        self._std_desc = QLabel()
        self._std_desc.setWordWrap(True)
        self._std_desc.setStyleSheet(f"color: {TEXT_DIM}; font-size: 13px; font-family: 'Courier New'; padding: 6px;")
        self._std_desc.setMinimumHeight(42)
        meter_layout.addWidget(self._std_desc)

        # Info target values
        self._std_values = QLabel()
        self._std_values.setStyleSheet(f"color: {ACCENT}; font-size: 14px; font-family: 'Courier New'; font-weight: bold; padding: 6px; background: {BG_CARD2}; border-radius: 4px;")
        self._std_values.setAlignment(Qt.AlignmentFlag.AlignCenter)
        meter_layout.addWidget(self._std_values)

        # Update the description when the selection changes
        self._metering_combo.currentTextChanged.connect(self._update_metering_desc)
        self._update_metering_desc(self._metering_combo.currentText())

        scroll_layout.addWidget(grp_meter)

        # ════════════════════════════════════════════════════════════════
        # Group: email template
        # ════════════════════════════════════════════════════════════════
        grp_email = QGroupBox("Email Template")
        email_layout = QVBoxLayout(grp_email)
        email_layout.setSpacing(8)

        # Info label
        email_info = QLabel("Customize subject and body for the email button. Placeholders: {stream_name}, {stream_url}")
        email_info.setWordWrap(True)
        email_info.setStyleSheet(f"color: {TEXT_DIM}; font-size: 12px; font-family: 'Courier New';")
        email_layout.addWidget(email_info)

        # Subject
        subj_lbl = QLabel("Subject:")
        subj_lbl.setStyleSheet(f"color: {TEXT}; font-size: 14px; font-family: 'Courier New';")
        email_layout.addWidget(subj_lbl)

        self._email_subject = QLineEdit()
        self._email_subject.setText(CONFIG.email_subject)
        self._email_subject.setPlaceholderText("Email subject...")
        self._email_subject.setStyleSheet(f"""
            QLineEdit {{
                background: {BG_CARD2}; color: {TEXT};
                border: 1px solid {GRAY}; border-radius: 4px;
                padding: 8px 12px; font-family: 'Courier New'; font-size: 14px;
            }}
            QLineEdit:focus {{
                border: 1px solid {ACCENT};
            }}
        """)
        email_layout.addWidget(self._email_subject)

        # Body
        body_lbl = QLabel("Body:")
        body_lbl.setStyleSheet(f"color: {TEXT}; font-size: 14px; font-family: 'Courier New';")
        email_layout.addWidget(body_lbl)

        self._email_body = QTextEdit()
        self._email_body.setPlainText(CONFIG.email_body)
        self._email_body.setPlaceholderText("Email body...")
        self._email_body.setFixedHeight(80)
        self._email_body.setStyleSheet(f"""
            QTextEdit {{
                background: {BG_CARD2}; color: {TEXT};
                border: 1px solid {GRAY}; border-radius: 4px;
                padding: 8px 12px; font-family: 'Courier New'; font-size: 14px;
            }}
            QTextEdit:focus {{
                border: 1px solid {ACCENT};
            }}
        """)
        email_layout.addWidget(self._email_body)

        scroll_layout.addWidget(grp_email)

        # ════════════════════════════════════════════════════════════════
        # Group: alert emails (SMTP)
        # ════════════════════════════════════════════════════════════════
        grp_alert = QGroupBox("Silence & Stream-Down Alerts (SMTP)")
        alert_layout = QVBoxLayout(grp_alert)
        alert_layout.setSpacing(8)

        self._alerts_enabled_chk = QCheckBox("Enable alerts (LoudStream must stay open)")
        self._alerts_enabled_chk.setChecked(CONFIG.silence_alerts_enabled)
        self._alerts_enabled_chk.setStyleSheet(f"color: {TEXT}; font-size: 14px; font-family: 'Courier New'; font-weight: bold;")
        alert_layout.addWidget(self._alerts_enabled_chk)

        # Silence threshold
        vol_row = QHBoxLayout()
        vol_lbl = QLabel("Silence threshold (LUFS):")
        self._silence_thresh_spin = QSpinBox()
        self._silence_thresh_spin.setRange(-69, -20)
        self._silence_thresh_spin.setValue(int(CONFIG.silence_threshold_lufs))
        self._silence_thresh_spin.setFixedWidth(90)
        vol_row.addWidget(vol_lbl)
        vol_row.addStretch()
        vol_row.addWidget(self._silence_thresh_spin)
        alert_layout.addLayout(vol_row)

        # Confirmation time
        thresh_row = QHBoxLayout()
        thresh_lbl = QLabel("Report after a continuous problem of (seconds):")
        self._confirm_spin = QSpinBox()
        self._confirm_spin.setRange(10, 3600)
        self._confirm_spin.setValue(CONFIG.alert_confirm_seconds)
        self._confirm_spin.setFixedWidth(90)
        thresh_row.addWidget(thresh_lbl)
        thresh_row.addStretch()
        thresh_row.addWidget(self._confirm_spin)
        alert_layout.addLayout(thresh_row)

        # Cooldown (mins)
        cool_row = QHBoxLayout()
        cool_lbl = QLabel("Repeat while still down every (mins):")
        self._cooldown_mins_spin = QSpinBox()
        self._cooldown_mins_spin.setRange(5, 1440)
        self._cooldown_mins_spin.setValue(int(CONFIG.alert_cooldown_mins))
        self._cooldown_mins_spin.setFixedWidth(90)
        cool_row.addWidget(cool_lbl)
        cool_row.addStretch()
        cool_row.addWidget(self._cooldown_mins_spin)
        alert_layout.addLayout(cool_row)

        # Global alert recipient email
        dest_lbl = QLabel("Global recipients (separate several with a comma):")
        alert_layout.addWidget(dest_lbl)
        self._global_email_edit = QLineEdit(CONFIG.global_alert_email)
        self._global_email_edit.setPlaceholderText("e.g. alerts@myradio.com")
        self._global_email_edit.setStyleSheet(f"""
            QLineEdit {{
                background: {BG_CARD2}; color: {TEXT};
                border: 1px solid {GRAY}; border-radius: 4px;
                padding: 6px 10px; font-family: 'Courier New'; font-size: 14px;
            }}
        """)
        alert_layout.addWidget(self._global_email_edit)

        # SMTP settings
        self._smtp_enabled_chk = QCheckBox("Send alerts by email")
        self._smtp_enabled_chk.setChecked(CONFIG.smtp_enabled)
        self._smtp_enabled_chk.setStyleSheet(f"color: {ACCENT}; font-size: 14px; font-family: 'Courier New'; font-weight: bold;")
        alert_layout.addWidget(self._smtp_enabled_chk)

        smtp_grid = QGridLayout()
        smtp_grid.setSpacing(8)

        smtp_grid.addWidget(QLabel("SMTP Host:"), 0, 0)
        self._smtp_host_edit = QLineEdit(CONFIG.smtp_host)
        self._smtp_host_edit.setPlaceholderText("e.g. smtp.gmail.com")
        smtp_grid.addWidget(self._smtp_host_edit, 0, 1)

        smtp_grid.addWidget(QLabel("Port:"), 0, 2)
        self._smtp_port_spin = QSpinBox()
        self._smtp_port_spin.setRange(1, 65535)
        self._smtp_port_spin.setValue(CONFIG.smtp_port)
        smtp_grid.addWidget(self._smtp_port_spin, 0, 3)

        smtp_grid.addWidget(QLabel("Username:"), 1, 0)
        self._smtp_user_edit = QLineEdit(CONFIG.smtp_user)
        self._smtp_user_edit.setPlaceholderText("e.g. myuser@gmail.com")
        smtp_grid.addWidget(self._smtp_user_edit, 1, 1)

        smtp_grid.addWidget(QLabel("Password:"), 1, 2)
        self._smtp_pass_edit = QLineEdit(CONFIG.smtp_pass)
        self._smtp_pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        smtp_grid.addWidget(self._smtp_pass_edit, 1, 3)

        smtp_grid.addWidget(QLabel("From address:"), 2, 0)
        self._smtp_from_edit = QLineEdit(CONFIG.smtp_from)
        self._smtp_from_edit.setPlaceholderText("only if different from the username")
        smtp_grid.addWidget(self._smtp_from_edit, 2, 1)

        smtp_grid.addWidget(QLabel("Security:"), 2, 2)
        self._smtp_security_combo = QComboBox()
        for mode, text in zip(SECURITY_MODES, ("SSL/TLS (465)", "STARTTLS (587)", "None - not encrypted")):
            self._smtp_security_combo.addItem(text, mode)
        self._smtp_security_combo.setCurrentIndex(SECURITY_MODES.index(CONFIG.smtp_security))
        self._smtp_security_combo.currentIndexChanged.connect(self._suggest_port)
        smtp_grid.addWidget(self._smtp_security_combo, 2, 3)

        alert_layout.addLayout(smtp_grid)

        smtp_btn_row = QHBoxLayout()
        self._test_smtp_btn = QPushButton("✉ Send test email")
        self._test_smtp_btn.setFixedHeight(34)
        self._test_smtp_btn.setStyleSheet(f"""
            QPushButton {{
                background: {BG_CARD2}; color: {GREEN};
                border: 1px solid {GRAY}; border-radius: 4px;
                padding: 4px 12px; font-size: 13px; font-family: 'Courier New';
            }}
            QPushButton:hover {{ background: {GREEN}; color: #000; }}
        """)
        self._test_smtp_btn.clicked.connect(self._test_smtp_connection)
        smtp_btn_row.addWidget(self._test_smtp_btn)
        alert_layout.addLayout(smtp_btn_row)

        scroll_layout.addWidget(grp_alert)

        scroll_layout.addStretch()
        
        # Finalize scroll area
        scroll.setWidget(scroll_content)
        layout.addWidget(scroll, 1)

        # ── Buttons ─────────────────────────────────────────────────────
        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        reset_btn = QPushButton("↺ Reset")
        reset_btn.setFixedHeight(40)
        reset_btn.setStyleSheet(f"""
            QPushButton {{
                background: {BG_CARD2}; color: {TEXT_DIM};
                border: 1px solid {GRAY}; border-radius: 5px;
                padding: 10px 18px; font-size: 15px; font-family: 'Courier New';
            }}
            QPushButton:hover {{ background: {GRAY}; color: {TEXT}; }}
        """)
        reset_btn.clicked.connect(self._reset_defaults)

        cancel_btn = QPushButton("Cancel")
        cancel_btn.setFixedHeight(40)
        cancel_btn.setStyleSheet(f"""
            QPushButton {{
                background: {BG_CARD2}; color: {TEXT_DIM};
                border: 1px solid {GRAY}; border-radius: 5px;
                padding: 10px 18px; font-size: 15px; font-family: 'Courier New';
            }}
            QPushButton:hover {{ background: {GRAY}; color: {TEXT}; }}
        """)
        cancel_btn.clicked.connect(self.reject)

        apply_btn = QPushButton("✓ Apply")
        apply_btn.setFixedHeight(40)
        apply_btn.clicked.connect(self._apply)

        btn_row.addWidget(reset_btn)
        btn_row.addStretch()
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(apply_btn)
        layout.addLayout(btn_row)

    def _suggest_port(self):
        """Follow the security mode, but keep a port the user chose deliberately."""
        if self._smtp_port_spin.value() in (25, 465, 587):
            self._smtp_port_spin.setValue({"ssl": 465, "starttls": 587, "none": 25}[
                self._smtp_security_combo.currentData()])

    def _update_metering_desc(self, std_name: str):
        """Updates the description and target values for the selected standard."""
        if std_name in METERING_STANDARDS:
            std = METERING_STANDARDS[std_name]
            self._std_desc.setText(std.description)
            self._std_values.setText(
                f"Target: {std.lufs_target:+.0f} LUFS (±{std.lufs_tolerance:.0f} dB)  |  "
                f"Φ warning: < {std.corr_warning:.1f}"
            )
        else:
            self._std_desc.setText("")
            self._std_values.setText("")

    def _reset_defaults(self):
        """Restore factory values, except for the mail server and the recipients."""
        d = Settings()
        self._probe_slider.setValue(d.probesize // 1000)
        self._analyze_slider.setValue(d.analyzeduration // 1000)
        self._refresh_slider.setValue(d.refresh_ms)
        self._smooth_slider.setValue(d.waveform_smooth)
        self._metering_combo.setCurrentIndex(max(0, self._metering_combo.findData(d.metering_standard)))
        self._email_subject.setText(d.email_subject)
        self._email_body.setPlainText(d.email_body)
        self._alerts_enabled_chk.setChecked(d.silence_alerts_enabled)
        self._silence_thresh_spin.setValue(int(d.silence_threshold_lufs))
        self._confirm_spin.setValue(d.alert_confirm_seconds)
        self._cooldown_mins_spin.setValue(d.alert_cooldown_mins)

    def _on_smtp_test_result(self, success: bool, msg: str, to_email: str):
        self._test_smtp_btn.setEnabled(True)
        if success:
            QMessageBox.information(self, "SMTP Test Success", f"✓ Test email sent successfully to:\n{to_email}")
        else:
            QMessageBox.critical(self, "SMTP Test Failure", f"✗ Could not send test email:\n{msg}")

    def _edited_settings(self) -> Settings:
        return replace(
            CONFIG,
            probesize=self._probe_slider.value() * 1000,
            analyzeduration=self._analyze_slider.value() * 1000,
            refresh_ms=self._refresh_slider.value(),
            waveform_smooth=self._smooth_slider.value(),
            metering_standard=self._metering_combo.currentData(),
            email_subject=self._email_subject.text(),
            email_body=self._email_body.toPlainText(),
            silence_alerts_enabled=self._alerts_enabled_chk.isChecked(),
            silence_threshold_lufs=float(self._silence_thresh_spin.value()),
            alert_confirm_seconds=self._confirm_spin.value(),
            alert_cooldown_mins=self._cooldown_mins_spin.value(),
            global_alert_email=self._global_email_edit.text().strip(),
            smtp_enabled=self._smtp_enabled_chk.isChecked(),
            smtp_host=self._smtp_host_edit.text().strip(),
            smtp_port=self._smtp_port_spin.value(),
            smtp_security=self._smtp_security_combo.currentData(),
            smtp_user=self._smtp_user_edit.text().strip(),
            smtp_from=self._smtp_from_edit.text().strip(),
            smtp_pass=self._smtp_pass_edit.text(),
        )

    def _test_smtp_connection(self):
        valid, invalid = split_recipients(self._global_email_edit.text())
        if invalid or not valid:
            QMessageBox.warning(self, "SMTP Test", "Not a valid address: " + ", ".join(invalid)
                                if invalid else "Please enter a global recipient first.")
            return
        cfg = smtp_config(self._edited_settings())
        self._test_smtp_btn.setEnabled(False)
        _BG_EXECUTOR.submit(self._run_smtp_test, cfg, valid)

    def _run_smtp_test(self, cfg: SmtpConfig, recipients: list[str]):
        """Runs in the background, through exactly the same code as real alerts."""
        try:
            result = deliver(cfg, recipients, "[LoudStream Test] Email alerts are working",
                             "This is a test from LoudStream.\nAlert emails will arrive like this one.\n")
            ok, msg = not result.refused, result.describe()
        except Exception as exc:
            ok, msg = False, describe_error(exc)
        try:
            self._smtp_test_done_sig.emit(ok, msg, ", ".join(recipients))
        except RuntimeError:
            pass  # dialog closed meanwhile

    def _apply(self):
        global CONFIG
        new = self._edited_settings()
        _, invalid = split_recipients(new.global_alert_email)
        problems = [f"Invalid recipient: {a}" for a in invalid]
        if new.smtp_enabled:
            try:
                smtp_config(new).check()
            except Exception as exc:
                problems.append(str(exc))
        if problems:
            QMessageBox.warning(self, "Email settings", "\n".join(problems))
            return
        try:
            if self._store.needs_plaintext(new):
                answer = QMessageBox.question(
                    self, "Password storage",
                    "No secure password storage is available on this computer.\n\n"
                    "Save the SMTP password unencrypted, readable only by your user account?\n"
                    "Choose No to go back; you can use the LOUDSTREAM_SMTP_PASS environment variable instead.")
                if answer != QMessageBox.StandardButton.Yes:
                    return
            self._store.save(new)
        except OSError as exc:
            QMessageBox.critical(self, "Settings not saved",
                                 f"{exc}\n\nThe changes apply until LoudStream is closed.")
        CONFIG = new
        self.config_changed.emit()
        self.accept()


# ── One stream ─────────────────────────────────────────────────────
class StreamCard(QFrame):
    remove_requested = pyqtSignal(object)
    listen_requested = pyqtSignal(object)   # emitted to start or stop listening

    def __init__(self, monitor: Monitor, stream: PresetStream, index: int, parent=None, delay_ms: int = 0):
        super().__init__(parent)
        self._monitor = monitor
        self.url = stream.url
        self.index = index
        self._custom_name = stream.name.strip()  # from the user or the CSV
        self._email = stream.email

        self._state = State.CHECKING
        self._problem: Problem | None = None
        self._in_error = False
        self._listening = False
        self._last_border = None
        self._curves_shown = False
        self._display = DisplayData.empty()

        self._build_ui()
        # Staggered start reduces network contention when loading many streams
        self.stream_id = monitor.add(self.url, self._custom_name, self._email, delay_ms / 1000)

    @property
    def stream(self) -> PresetStream:
        return PresetStream(self._custom_name, self.url, self._email)

    # ── UI ────────────────────────────────────────────────────────────────────
    def _build_ui(self):
        self.setObjectName("StreamCard")
        self.setStyleSheet(f"""
            QFrame#StreamCard {{
                background: {BG_CARD};
                border: 1px solid {GRAY};
                border-radius: 8px;
            }}
        """)
        # Allow cards to shrink to fit 4x4 grid (16 streams) on 700px height window
        # Calculation: (700 - ~120 toolbar) / 4 rows - 4 spacing = ~140px per card
        self.setMinimumHeight(145)  # Compact height for 4x4 grid
        self.setMinimumWidth(300)   # Minimum width to fit 4 columns
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 4, 6, 4)  # Tighter margins for compact fit
        root.setSpacing(3)  # Minimal spacing

        # ── Header ──────────────────────────────────────────────────────────
        header = QHBoxLayout()
        header.setSpacing(4)  # Compact header spacing

        # Status dot
        self._status_dot = QLabel("●")
        self._status_dot.setFont(QFont("Courier", 10))
        self._status_dot.setStyleSheet(f"color: {YELLOW};")
        self._status_dot.setFixedWidth(14)

        # Index number
        self._index_label = QLabel(f"#{self.index + 1}")
        self._index_label.setStyleSheet(f"color: {TEXT_DIM}; font-size: 10px; font-family: 'Courier New';")
        self._index_label.setFixedWidth(22)

        # Editable name — shows URL as dark tooltip
        default_name = self._custom_name or self._short_url()
        self._name_edit = QLineEdit(default_name)
        self._name_edit.setPlaceholderText("Stream…")
        self._name_edit.setToolTip(self.url)
        self._name_edit.setFixedHeight(22)  # Compact header
        self._name_edit.setStyleSheet(self._name_style(TEXT))
        self._name_edit.editingFinished.connect(self._on_name_changed)

        # Email button (visible only if email is set)
        self._email_btn = QPushButton("✉")
        self._email_btn.setFixedSize(20, 20)
        self._email_btn.setToolTip(f"Contact: {self._email}" if self._email else "No email")
        self._email_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent;
                color: {TEXT if self._email else GRAY};
                border: none;
                font-size: 22px;
                padding: 0px;
            }}
            QPushButton:hover {{
                color: {GREEN if self._email else GRAY};
            }}
            QPushButton:disabled {{
                color: {GRAY};
            }}
        """)
        self._email_btn.setEnabled(bool(self._email))
        self._email_btn.clicked.connect(self._send_email)

        # Listen button
        self._listen_btn = QPushButton("▶")
        self._listen_btn.setFixedSize(22, 20)  # Compact square button
        self._listen_btn.setToolTip("Listen to stream")
        self._listen_btn.setStyleSheet(self._listen_btn_style(False))
        self._listen_btn.clicked.connect(lambda: self.listen_requested.emit(self))

        # Remove button
        remove_btn = QPushButton("✕")
        remove_btn.setObjectName("closeBtn")
        remove_btn.setFixedSize(20, 20)
        remove_btn.setStyleSheet(f"""
            QPushButton#closeBtn {{
                background: transparent;
                color: {CLOSE_BTN};
                border: none;
                font-size: 13px;
                font-weight: bold;
                padding: 0px;
            }}
            QPushButton#closeBtn:hover {{
                color: {RED};
                background: transparent;
            }}
        """)
        remove_btn.clicked.connect(lambda: self.remove_requested.emit(self))

        header.addWidget(self._status_dot)
        header.addWidget(self._index_label)
        header.addWidget(self._name_edit, 1)
        header.addWidget(self._email_btn)
        header.addWidget(self._listen_btn)
        header.addWidget(remove_btn)
        root.addLayout(header)

        # ── Waveform Stereo: L top (cyan), R bottom (magenta) ──────────
        self._plot = pg.PlotWidget(background=BG_CARD2)
        self._plot.disableAutoRange()
        self._plot.setMinimumHeight(36)  # Compact mode for 4x4 grid
        self._plot.hideAxis("left")
        self._plot.hideAxis("bottom")
        self._plot.setMouseEnabled(x=False, y=False)
        self._plot.setXRange(0, WAVEFORM_HISTORY, padding=0)
        self._plot.setYRange(-1.05, 1.05, padding=0)
        self._plot.getPlotItem().setContentsMargins(0, 0, 0, 0)
        # Disable right-click context menu (removes irrelevant pyqtgraph options)
        self._plot.getPlotItem().getViewBox().setMenuEnabled(False)
        # Set tick font on hidden axes to prevent QFont warning
        self._plot.getPlotItem().getAxis('left').setStyle(tickFont=QFont("Courier New", 9))
        self._plot.getPlotItem().getAxis('bottom').setStyle(tickFont=QFont("Courier New", 9))
        
        # Center separator line L/R
        center_line = pg.InfiniteLine(pos=0, angle=0, pen=pg.mkPen(color=GRAY, width=1, style=Qt.PenStyle.DotLine))
        self._plot.addItem(center_line)

        pen_l = pg.mkPen(color=ACCENT, width=1)     # L = cyan (top)
        pen_r = pg.mkPen(color="#ff40ff", width=1)  # R = magenta (bottom)
        self._curve_l = self._plot.plot([], [], pen=pen_l)
        self._curve_r = self._plot.plot([], [], pen=pen_r)
        root.addWidget(self._plot, 1)

        # ── Spectrum Analyzer ─────────────────────────────────────────────────
        self._spectrum_plot = pg.PlotWidget(background=BG_CARD2)
        self._spectrum_plot.disableAutoRange()
        self._spectrum_plot.setMinimumHeight(26)  # Compact for 4x4 grid
        self._spectrum_plot.setMaximumHeight(45)   # Limit growth
        self._spectrum_plot.setMouseEnabled(x=False, y=False)
        self._spectrum_plot.setYRange(-80, 0, padding=0.05)
        # Logarithmic X axis: 20Hz to 20kHz
        self._spectrum_plot.setXRange(np.log10(20), np.log10(20000), padding=0)
        self._spectrum_plot.getPlotItem().setContentsMargins(0, 0, 0, 0)
        # Disable right-click context menu (removes irrelevant pyqtgraph options)
        self._spectrum_plot.getPlotItem().getViewBox().setMenuEnabled(False)
        
        # Configure left axis with dB labels
        left_axis = self._spectrum_plot.getPlotItem().getAxis('left')
        left_axis.setStyle(tickLength=-5, tickTextOffset=2, tickFont=QFont("Courier New", 8))
        left_axis.setPen(pg.mkPen(color=GRAY, width=1))
        left_axis.setTextPen(pg.mkPen(color=TEXT_DIM))
        left_axis.setWidth(30)
        db_ticks = [(-60, "-60"), (-10, "-10")]
        left_axis.setTicks([db_ticks])
        
        # Configure bottom axis with frequency labels
        bottom_axis = self._spectrum_plot.getPlotItem().getAxis('bottom')
        bottom_axis.setStyle(tickLength=-5, tickTextOffset=2, tickFont=QFont("Courier New", 9))
        bottom_axis.setPen(pg.mkPen(color=GRAY, width=1))
        bottom_axis.setTextPen(pg.mkPen(color=TEXT_DIM))
        # Custom ticks at 20Hz, 100Hz, 1kHz, 10kHz, 20kHz
        freq_ticks = [(np.log10(20), "20"), (np.log10(100), "100"),
                      (np.log10(1000), "1k"), (np.log10(10000), "10k"), (np.log10(20000), "20k")]
        bottom_axis.setTicks([freq_ticks])
        
        # Add grid
        self._spectrum_plot.showGrid(x=True, y=False, alpha=0.3)
        
        # Spectrum curves (same colours as waveform)
        pen_spec_l = pg.mkPen(color=ACCENT, width=1.5)
        pen_spec_r = pg.mkPen(color="#ff40ff", width=1.5)
        self._spectrum_curve_l = self._spectrum_plot.plot([], [], pen=pen_spec_l)
        self._spectrum_curve_r = self._spectrum_plot.plot([], [], pen=pen_spec_r)
        root.addWidget(self._spectrum_plot)

        # ── LUFS + TP Meter ───────────────────────────────────────────────────
        meter_row = QHBoxLayout()
        meter_row.setSpacing(8)

        self._lufs_label = QLabel("LUFS —.—")
        self._lufs_label.setStyleSheet(
            f"color: {ACCENT}; font-size: 10px; font-family: 'Courier New'; font-weight: bold;")

        self._corr_label = QLabel("Φ ——")
        self._corr_label.setStyleSheet(
            f"color: {TEXT_DIM}; font-size: 10px; font-family: 'Courier New'; font-weight: bold;")
        self._corr_label.setToolTip("Stereo Correlation Index\nRange: -1.0 to +1.0\n+1 = Mono, +0.5 = Stereo, 0 = Unrelated, -1 = Out of phase")

        self._lufs_bar = QProgressBar()
        self._lufs_bar.setRange(0, 100)
        self._lufs_bar.setValue(0)
        self._lufs_bar.setTextVisible(False)
        self._lufs_bar.setFixedHeight(8)  # Compact bar
        self._lufs_bar.setStyleSheet(f"""
            QProgressBar {{
                background: {BG_CARD};
                border: 1px solid {GRAY};
                border-radius: 5px;
            }}
            QProgressBar::chunk {{
                background: qlineargradient(x1:0,y1:0,x2:1,y2:0,
                    stop:0 {GREEN}, stop:0.6 {YELLOW}, stop:1 {RED});
                border-radius: 4px;
            }}
        """)

        meter_row.addWidget(self._lufs_label)
        meter_row.addWidget(self._lufs_bar, 1)
        meter_row.addWidget(self._corr_label)
        root.addLayout(meter_row)

    @staticmethod
    def _name_style(color: str) -> str:
        return f"""
            QLineEdit {{
                background: transparent;
                color: {color};
                border: none;
                border-bottom: 1px solid transparent;
                font-size: 12px;
                font-family: 'Courier New';
                font-weight: bold;
                padding: 2px 4px;
            }}
            QLineEdit:hover {{
                border-bottom: 1px solid {GRAY2};
            }}
            QLineEdit:focus {{
                background: {BG_CARD2};
                border: 1px solid {ACCENT};
                border-radius: 3px;
            }}
            QToolTip {{
                background-color: #000000;
                color: #ffffff;
                border: 1px solid #3a3f52;
                padding: 4px 6px;
                font-family: 'Courier New';
                font-size: 11px;
            }}
        """

    # ── Helpers ───────────────────────────────────────────────────────────────
    def _short_url(self, max_len: int = 42) -> str:
        return self.url if len(self.url) <= max_len else self.url[:max_len - 1] + "…"

    @staticmethod
    def _listen_btn_style(active: bool) -> str:
        if active:
            return f"""
                QPushButton {{
                    background: {GREEN};
                    color: #000;
                    border: none;
                    border-radius: 3px;
                    font-size: 11px;
                    font-weight: bold;
                    padding: 0;
                }}
                QPushButton:hover {{ background: #00cc70; }}
            """
        return f"""
            QPushButton {{
                background: {BG_CARD2};
                color: {TEXT_DIM};
                border: 1px solid {GRAY};
                border-radius: 3px;
                font-size: 11px;
                padding: 0;
            }}
            QPushButton:hover {{ color: {TEXT}; border-color: {GRAY2}; }}
        """

    def _refresh_name_display(self):
        base_name = self._custom_name or self._short_url()
        self._name_edit.setText(f"⚠ {base_name}" if self._in_error else base_name)

    def update_index(self, new_index: int):
        self.index = new_index
        self._index_label.setText(f"#{new_index + 1}")
        if not self._custom_name:
            self._refresh_name_display()

    def set_listening(self, active: bool):
        self._listening = active
        self._listen_btn.setText("||" if active else "▶")
        self._listen_btn.setStyleSheet(self._listen_btn_style(active))
        self._update_border()

    def _on_name_changed(self):
        txt = self._name_edit.text().strip()
        if txt.startswith("⚠"):
            txt = txt.lstrip("⚠").strip()
        if not txt or txt == self._short_url():
            self._custom_name = ""
        else:
            self._custom_name = txt
        self._monitor.rename(self.stream_id, self._custom_name)
        self._refresh_name_display()

    def _send_email(self):
        """Opens default email client with pre-filled subject about this stream."""
        if not self._email:
            return
        stream_name = self._custom_name or self._short_url()
        # Use configurable email template with safe placeholder substitution
        subject = fill_template(CONFIG.email_subject, stream_name=stream_name, stream_url=self.url)
        body = fill_template(CONFIG.email_body, stream_name=stream_name, stream_url=self.url)
        mailto_url = f"mailto:{self._email}?subject={urllib.parse.quote(subject)}&body={urllib.parse.quote(body)}"
        try:
            webbrowser.open(mailto_url)
        except Exception as e:
            QMessageBox.warning(self, "Email Error", f"Could not open email client:\n{e}")

    # ── Monitoring ────────────────────────────────────────────────────────────
    def stop_stream(self):
        self._monitor.remove(self.stream_id)

    def _set_border(self, color: str, width: int):
        if (color, width) == self._last_border:
            return
        self._last_border = (color, width)
        self.setStyleSheet(f"""
            QFrame#StreamCard {{
                background: {BG_CARD};
                border: {width}px solid {color};
                border-radius: 8px;
            }}
        """)

    def _update_border(self):
        if self._state in (State.DOWN, State.UNSTABLE):
            self._set_border(RED, 2)
        elif self._problem is not None:
            self._set_border(YELLOW, 2)
        else:
            self._set_border(GREEN if self._listening else GRAY, 1)

    def _set_error(self, in_error: bool, message: str):
        """Mark the name in red, unless the user is editing it."""
        self._name_edit.setToolTip(f"{self.url}\n⚠ {message}" if in_error else self.url)
        if in_error != self._in_error and not self._name_edit.hasFocus():
            self._in_error = in_error
            self._name_edit.setStyleSheet(self._name_style(RED if in_error else TEXT))
            self._refresh_name_display()

    @staticmethod
    def _set_label(label: QLabel, text: str, color: str):
        """Touch the widget only on change: restyling is expensive at 10 frames per second."""
        if label.text() != text:
            label.setText(text)
        if label.property("shown_color") != color:
            label.setProperty("shown_color", color)
            label.setStyleSheet(
                f"color: {color}; font-size: 10px; font-family: 'Courier New'; font-weight: bold;")

    def _clear_curves(self):
        for curve in (self._curve_l, self._curve_r, self._spectrum_curve_l, self._spectrum_curve_r):
            curve.setData([], [], skipFiniteCheck=True)

    def refresh_display(self, metering_std: "MeteringStandard"):
        """Show the latest snapshot. All decisions were already taken by the monitor."""
        snap = self._monitor.snapshot(self.stream_id)
        if snap is None:
            return
        self._state, self._problem = snap.state, snap.problem
        self._update_border()
        no_signal = snap.problem in (Problem.DISCONNECTED, Problem.STALLED)
        self._set_error(snap.problem is Problem.DISCONNECTED and bool(snap.error), snap.error)

        if snap.problem is None:
            dot = RED if snap.state is State.UNSTABLE else GREEN
        else:
            dot = RED if snap.state is State.DOWN else YELLOW
        self._set_label(self._status_dot, "●", dot)

        if snap.problem is not None:
            minutes, seconds = divmod(int(snap.problem_for), 60)
            word = {Problem.STALLED: "STALL", Problem.SILENCE: "SILENCE"}.get(
                snap.problem, "DOWN" if snap.ever_connected or snap.state is State.DOWN else "CONN…")
            color = RED if snap.state in (State.DOWN, State.UNSTABLE) else YELLOW
            self._set_label(self._lufs_label, f"{word} {minutes:02d}:{seconds:02d}", color)
            self._set_label(self._corr_label, "Φ ——", TEXT_DIM)
            self._lufs_bar.setValue(0)
            self._lufs_label.setToolTip(
                f"{snap.problem.value}\nReported after {CONFIG.alert_confirm_seconds} s without interruption")
        else:
            lufs, corr = snap.levels.short_term_lufs, snap.levels.correlation
            self._set_label(self._lufs_label, f"LUFS {lufs:+.1f}", metering_std.get_lufs_color(lufs))
            self._set_label(self._corr_label, f"Φ {corr:+.2f}", metering_std.get_corr_color(corr))
            self._lufs_bar.setValue(int(max(0, min(100, (lufs + 60) / 54 * 100))))
            self._lufs_label.setToolTip(
                "Unstable: this stream keeps going up and down" if snap.state is State.UNSTABLE else
                f"Short-term loudness (3 s)\nSilence threshold: {CONFIG.silence_threshold_lufs:.0f} LUFS")

        if no_signal:
            if self._curves_shown:
                self._curves_shown = False
                self._clear_curves()
        elif self._monitor.copy_display(self.stream_id, self._display):
            self._curves_shown = True
            d = self._display
            self._curve_l.setData(_WAVEFORM_X, d.waveform[0], skipFiniteCheck=True)
            self._curve_r.setData(_WAVEFORM_X, d.waveform[1], skipFiniteCheck=True)
            self._spectrum_curve_l.setData(d.spectrum_x, d.spectrum[0], skipFiniteCheck=True)
            self._spectrum_curve_r.setData(d.spectrum_x, d.spectrum[1], skipFiniteCheck=True)


# ── Windows event filter: session unlock ───────────────────────
WM_WTSSESSION_CHANGE, WTS_SESSION_UNLOCK, WTS_SESSION_LOCK = 0x02B1, 0x8, 0x7
NOTIFY_FOR_THIS_SESSION = 0

class SessionNotificationFilter(QAbstractNativeEventFilter):
    def __init__(self, callback):
        super().__init__()
        self._callback = callback
    
    def nativeEventFilter(self, eventType, message):
        if eventType == b'windows_generic_MSG':
            try:
                msg_ptr = int(message)
                msg_id = ctypes.c_uint.from_address(msg_ptr + ctypes.sizeof(ctypes.c_void_p)).value
                if msg_id == WM_WTSSESSION_CHANGE:
                    wparam_offset = 2 * ctypes.sizeof(ctypes.c_void_p)
                    wparam = ctypes.c_size_t.from_address(msg_ptr + wparam_offset).value
                    if wparam == WTS_SESSION_UNLOCK and self._callback:
                        self._callback()
            except Exception:
                pass
        return False, 0


# ── Main window ───────────────────────────────────────────────────────
class MainWindow(QMainWindow):
    MAX_STREAMS = MAX_STREAMS

    def __init__(self, monitor: Monitor, settings_store: SettingsStore, data_dir: Path,
                 preset_name: str | None = None):
        super().__init__()
        self.setWindowTitle("LoudStream")
        self.setMinimumSize(1100, 700)
        self._cards: list[StreamCard] = []
        self._active_player: AudioPlayer | None = None
        self._active_card:  StreamCard  | None = None

        self._monitor = monitor
        self._settings_store = settings_store
        self._preset_dir = data_dir / "presets"
        self._preset_dir.mkdir(parents=True, exist_ok=True)
        self._next_health_check = 0.0

        self._build_ui()
        self._refresh_preset_list()

        self._timer = QTimer()
        self._timer.timeout.connect(self._refresh_all)
        self._timer.start(CONFIG.refresh_ms)

        # ── Windows session notifications ──────────────────────
        # Redraw waveforms after unlocking the screen or waking up
        self._session_filter = None
        self._wts_registered = False
        if IS_WINDOWS:
            try:
                # Install the native event filter
                self._session_filter = SessionNotificationFilter(self._on_session_unlock)
                QApplication.instance().installNativeEventFilter(self._session_filter)
                
                # Register the window for WM_WTSSESSION_CHANGE
                hwnd = int(self.winId())
                wtsapi32 = ctypes.windll.wtsapi32
                if wtsapi32.WTSRegisterSessionNotification(hwnd, NOTIFY_FOR_THIS_SESSION):
                    self._wts_registered = True
            except Exception:
                pass  # Not critical: only redrawing is affected

        self._startup_messages = list(settings_store.warnings)
        path = self._find_preset(preset_name) if preset_name else None
        if preset_name and path is None:
            self._startup_messages.append(f"Preset '{preset_name}' was not found; the default was loaded.")
        path = path or self._find_preset("default")
        if path:
            self._load_preset_file(path, startup=True)
        if self._startup_messages:
            # Shown after start: monitoring is already running and does not wait for the answer
            QTimer.singleShot(0, lambda: QMessageBox.warning(
                self, "LoudStream", "\n\n".join(self._startup_messages)))

    def _find_preset(self, name: str) -> Path | None:
        """Accept a file path or the name of a preset, ignoring case and extension."""
        if Path(name).is_file():
            return Path(name)
        wanted = name.lower().removesuffix(".csv")
        return next((f for f in self._preset_files() if f.stem.lower() == wanted), None)

    def _build_ui(self):
        self.setStyleSheet(f"""
            QMainWindow, QWidget {{ background: {BG_DARK}; color: {TEXT}; }}
            QScrollArea {{ border: none; }}
            QToolTip {{
                background-color: #000000;
                color: #ffffff;
                border: 1px solid {GRAY};
                padding: 6px 8px;
                font-family: 'Courier New';
                font-size: 13px;
            }}
            QLineEdit {{
                background: {BG_CARD2};
                color: {TEXT};
                border: 1px solid {GRAY};
                border-radius: 5px;
                padding: 6px 10px;
                font-family: 'Courier New';
                font-size: 15px;
            }}
            QLineEdit:focus {{ border-color: {ACCENT}; }}
            QPushButton {{
                background: {ACCENT2};
                color: white;
                border: none;
                border-radius: 5px;
                padding: 8px 16px;
                font-weight: bold;
                font-size: 15px;
            }}
            QPushButton:hover {{ background: #9040ff; }}
            QPushButton:disabled {{ background: {GRAY}; color: {GRAY2}; }}
        """)

        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(12, 10, 12, 10)
        main_layout.setSpacing(10)

        # ── Top bar ──
        top = QHBoxLayout()
        top.setSpacing(10)
        top.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        # ── Left column: title + indicators ──
        left_col = QVBoxLayout()
        left_col.setSpacing(1)

        title = QLabel(f"LoudStream v{__version__.rpartition('.')[0]}")
        title.setStyleSheet(f"color: {ACCENT}; font-size: 16px; font-family: 'Courier New'; font-weight: bold; letter-spacing: 2px;")

        # Author attribution
        author_label = QLabel("Made by: Andrea Mazzurana")
        author_label.setStyleSheet(f"color: {TEXT_DIM}; font-size: 14px; font-family: 'Courier New'; font-style: italic;")

        # Metering standard indicator
        self._metering_std_label = QLabel(f"📊 {get_current_metering_standard().name}")
        std = get_current_metering_standard()
        self._metering_std_label.setToolTip(
            f"Active Metering Standard: {std.name}\n"
            f"Target LUFS: {std.lufs_target:+.0f} (±{std.lufs_tolerance:.0f} dB)\n"
            f"Phase warning: < {std.corr_warning:.1f}\n\n"
            "Change in ⚙ Options"
        )
        self._metering_std_label.setStyleSheet(f"color: {ACCENT}; font-size: 14px; font-family: 'Courier New';")

        left_col.addWidget(title)
        left_col.addWidget(author_label)
        left_col.addWidget(self._metering_std_label)

        # Multi-URL text area
        self._url_input = QTextEdit()
        self._url_input.setPlaceholderText(
            "Paste one or more URLs…"
            "\n(one per line, or separated by space/comma)"
        )
        self._url_input.setMinimumWidth(350)
        self._url_input.setFixedHeight(54)  # Compact height
        self._url_input.setStyleSheet(f"""
            QTextEdit {{
                background: {BG_CARD2};
                color: {TEXT};
                border: 1px solid {GRAY};
                border-radius: 5px;
                padding: 6px 10px;
                font-family: 'Courier New';
                font-size: 14px;
            }}
            QTextEdit:focus {{ border-color: {ACCENT}; }}
        """)

        # Add button + counter
        add_col = QVBoxLayout()
        add_col.setSpacing(2)

        self._add_btn = QPushButton("+ Add Stream")
        self._add_btn.setFixedHeight(36)  # Compact button
        self._add_btn.setFixedWidth(180)
        self._add_btn.clicked.connect(self._add_streams)

        self._count_label = QLabel("0 / 16")
        self._count_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._count_label.setStyleSheet(f"color: {TEXT_DIM}; font-size: 15px; font-family: 'Courier New'; font-weight: bold;")
        
        add_col.addWidget(self._add_btn)
        add_col.addWidget(self._count_label)

        # Options button
        options_btn = QPushButton("⚙")
        options_btn.setFixedHeight(54)  # Match URL input
        options_btn.setFixedWidth(70)
        options_btn.setToolTip("Configure ffmpeg decoding and UI parameters, choose audio level Standards.")
        options_btn.setStyleSheet(f"""
            QPushButton {{
                background: {BG_CARD2};
                color: {TEXT_DIM};
                border: 1px solid {GRAY};
                border-radius: 5px;
                font-size: 22px;
                font-weight: bold;
                font-family: 'Courier New';
            }}
            QPushButton:hover {{
                background: {ACCENT2};
                color: white;
                border-color: {ACCENT2};
            }}
        """)
        options_btn.clicked.connect(self._show_options)

        quit_btn = QPushButton("Exit") #⏻
        quit_btn.setFixedHeight(54)  # Match URL input
        quit_btn.setFixedWidth(80)
        quit_btn.setToolTip("Stop all streams and close the program")
        quit_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent;
                color: {GRAY2};
                border: 1px solid {GRAY};
                border-radius: 5px;
                font-size: 15px;
                font-weight: bold;
                font-family: 'Courier New';
            }}
            QPushButton:hover {{
                background: {RED};
                color: white;
                border-color: {RED};
            }}
        """)
        quit_btn.clicked.connect(self.close)

        top.addLayout(left_col)
        top.addWidget(self._url_input, 1)
        top.addLayout(add_col)
        top.addWidget(options_btn)
        top.addWidget(quit_btn)
        main_layout.addLayout(top)

        # ── Separator ──
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {GRAY};")
        main_layout.addWidget(sep)

        # ── Preset bar ─────────────────────────────────────────────────────
        preset_bar = QHBoxLayout()
        preset_bar.setSpacing(6)

        preset_icon = QLabel("◧ Preset:")
        preset_icon.setStyleSheet(f"color: {TEXT_DIM}; font-size: 14px; font-family: 'Courier New';")

        self._preset_combo = QComboBox()
        self._preset_combo.setMinimumWidth(180)
        self._preset_combo.setFixedHeight(32)
        self._preset_combo.setStyleSheet(f"""
            QComboBox {{
                background: {BG_CARD2};
                color: {TEXT};
                border: 1px solid {GRAY};
                border-radius: 4px;
                padding: 4px 10px;
                font-family: 'Courier New';
                font-size: 14px;
            }}
            QComboBox:hover {{ border-color: {GRAY2}; }}
            QComboBox::drop-down {{ border: none; width: 24px; }}
            QComboBox QAbstractItemView {{
                background: {BG_CARD2};
                color: {TEXT};
                selection-background-color: {ACCENT2};
                border: 1px solid {GRAY};
                font-family: 'Courier New';
                font-size: 14px;
            }}
        """)

        def _small_btn(text, tooltip, color=None):
            b = QPushButton(text)
            b.setFixedHeight(32)
            b.setToolTip(tooltip)
            c = color or ACCENT2
            b.setStyleSheet(f"""
                QPushButton {{
                    background: {BG_CARD2};
                    color: {TEXT_DIM};
                    border: 1px solid {GRAY};
                    border-radius: 4px;
                    font-size: 14px;
                    font-family: 'Courier New';
                    padding: 0 12px;
                }}
                QPushButton:hover {{
                    background: {c};
                    color: white;
                    border-color: {c};
                }}
            """)
            return b

        load_btn   = _small_btn("▶ Load",   "Load selected preset (replaces if streams are active)")
        save_btn   = _small_btn("💾 Overwrite",    "Save active streams as preset", GREEN)
        saveas_btn = _small_btn("💾 Save as…", "Save with a new name", GREEN)
        del_btn    = _small_btn("🗑 Delete",  "Delete selected preset", RED)
        browse_btn = _small_btn("📂 Open file…", "Load a CSV file from any location")

        load_btn.clicked.connect(self._preset_load)
        save_btn.clicked.connect(self._preset_save)
        saveas_btn.clicked.connect(self._preset_save_as)
        del_btn.clicked.connect(self._preset_delete)
        browse_btn.clicked.connect(self._preset_browse)

        preset_bar.addWidget(preset_icon)
        preset_bar.addWidget(self._preset_combo, 1)
        preset_bar.addWidget(load_btn)
        preset_bar.addWidget(save_btn)
        preset_bar.addWidget(saveas_btn)
        preset_bar.addWidget(del_btn)
        preset_bar.addWidget(browse_btn)
        preset_bar.addStretch()
        main_layout.addLayout(preset_bar)

        # ── Email alert status ──
        self._mail_status = QLabel()
        self._mail_status.setWordWrap(True)
        main_layout.addWidget(self._mail_status)

        # ── Scroll area with grid ──
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._grid_container = QWidget()
        self._grid = QGridLayout(self._grid_container)
        self._grid.setSpacing(4)  # Minimal grid spacing
        self._scroll.setWidget(self._grid_container)

        main_layout.addWidget(self._scroll, 1)

        # ── Initial hint ──
        self._hint = QLabel(
            "No active streams.\n"
            "Paste URLs above or load a CSV preset."
        )
        self._hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._hint.setStyleSheet(f"color: {TEXT_DIM}; font-size: 16px; line-height: 1.8;")
        self._grid.addWidget(self._hint, 0, 0, 1, 4)

    # ── Presets: CSV helpers ───────────────────────────────────────────────────
    def _preset_files(self) -> list[Path]:
        """CSV files in the presets folder, sorted by name."""
        return sorted(self._preset_dir.glob("*.csv"))

    def _refresh_preset_list(self):
        """Refill the preset list from the presets folder."""
        self._preset_combo.clear()
        files = self._preset_files()
        if not files:
            self._preset_combo.addItem("— no presets —")
            self._preset_combo.setEnabled(False)
        else:
            self._preset_combo.setEnabled(True)
            for f in files:
                self._preset_combo.addItem(f.stem, userData=f)

    def _selected_preset_path(self) -> Path | None:
        idx = self._preset_combo.currentIndex()
        if idx < 0:
            return None
        return self._preset_combo.itemData(idx)

    def _load_preset_file(self, path: Path, replace: bool = False, startup: bool = False):
        """Add the streams of a CSV file, or replace the current ones."""
        already = frozenset() if replace else frozenset(c.url for c in self._cards)
        try:
            report = load_preset(path, self.MAX_STREAMS - len(already), already)
        except (OSError, ValueError) as e:
            if startup:
                self._startup_messages.append(f"Preset '{path.name}' could not be read: {e}")
            else:
                QMessageBox.critical(self, "Preset read error", str(e))
            return

        if replace and report.streams:
            self._close_all_streams()
        self._add_cards(report.streams)
        self._preset_combo.setCurrentIndex(max(0, self._preset_combo.findText(path.stem)))

        problems = report.problems
        if not report.streams and not problems and not startup:
            problems = ["No streams found. Expected columns: name, url, email."]
        if problems:
            text = f"{path.name}: {len(report.streams)} streams loaded.\n\n" + "\n".join(problems[:20])
            if len(problems) > 20:
                text += f"\n… and {len(problems) - 20} more"
            if startup:
                self._startup_messages.append(text)
            else:
                QMessageBox.warning(self, "Preset loaded with problems", text)

    def _add_cards(self, streams: list[PresetStream]):
        for n, stream in enumerate(streams):
            card = StreamCard(self._monitor, stream, len(self._cards), self._grid_container, delay_ms=n * 250)
            card.remove_requested.connect(self._remove_card)
            card.listen_requested.connect(self._on_listen_requested)
            self._cards.append(card)
        if streams:
            self._hint.hide()
            self._relayout()
            self._update_count()

    def _close_all_streams(self):
        """Stop and remove all streams."""
        self._stop_listening()
        for card in self._cards:
            card.stop_stream()
            card.setParent(None)
            card.deleteLater()
        self._cards.clear()
        self._hint.show()
        self._relayout()
        self._update_count()

    def _save_preset_to(self, path: Path):
        """Save name, url and email of all streams."""
        if not self._cards:
            QMessageBox.warning(self, "No streams", "There are no active streams to save.")
            return
        try:
            save_preset(path, [card.stream for card in self._cards])
            self._refresh_preset_list()
            self._preset_combo.setCurrentIndex(max(0, self._preset_combo.findText(path.stem)))
        except Exception as e:
            QMessageBox.critical(self, "Save error", str(e))

    # ── Presets: button actions ────────────────────────────────────────────────
    def _preset_load(self):
        path = self._selected_preset_path()
        if not path:
            return
        # Ask before replacing active streams
        if self._cards:
            reply = QMessageBox.question(
                self, "Confirm",
                f"Close all active streams and load «{path.stem}»?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
            )
            if reply == QMessageBox.StandardButton.Yes:
                self._load_preset_file(path, replace=True)
        else:
            # Nothing to replace, load directly
            self._load_preset_file(path, replace=False)

    def _preset_save(self):
        """Overwrite the selected preset, or ask for a name."""
        path = self._selected_preset_path()
        if path:
            self._save_preset_to(path)
        else:
            self._preset_save_as()

    def _preset_save_as(self):
        name, ok = QInputDialog.getText(
            self, "Save preset as",
            "Preset name (without extension):",
            text="my_preset"
        )
        if not ok or not name.strip():
            return
        # Make a safe file name that cannot leave the presets folder
        safe = re.sub(r"[^\w\-. ]", "_", name.strip()).lstrip(". ")
        if not safe:
            safe = "preset"
        path = self._preset_dir / f"{safe}.csv"
        try:
            path.resolve().relative_to(self._preset_dir.resolve())
        except ValueError:
            path = self._preset_dir / "preset.csv"
        self._save_preset_to(path)

    def _preset_delete(self):
        path = self._selected_preset_path()
        if not path:
            return
        reply = QMessageBox.question(
            self, "Confirm deletion",
            f"Delete preset «{path.stem}»?\nThe file will be removed from disk.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        if reply == QMessageBox.StandardButton.Yes:
            try:
                path.unlink()
                self._refresh_preset_list()
            except Exception as e:
                QMessageBox.critical(self, "Error", str(e))

    def _preset_browse(self):
        """Opens a CSV file from any path (outside the presets/ folder)."""
        path_str, _ = QFileDialog.getOpenFileName(
            self, "Open CSV preset file",
            str(self._preset_dir),
            "CSV files (*.csv);;All files (*)"
        )
        if path_str:
            self._load_preset_file(Path(path_str), replace=False)

    def _add_streams(self):
        """Add the URLs from the text area (separated by newline, comma or space)."""
        raw = self._url_input.toPlainText().strip()
        if not raw:
            return

        # Split on newline, comma or space and validate
        candidates = re.split(r"[\n,\s]+", raw)
        urls = [u.strip() for u in candidates if is_valid_stream_url(u)]

        if not urls:
            QMessageBox.warning(self, "Invalid URLs", "No HTTP/HTTPS URL detected.")
            return

        accepted = []
        skipped_dup = []
        skipped_limit = []

        for url in urls:
            if any(c.url == url for c in self._cards) or url in accepted:
                skipped_dup.append(url)
            elif len(self._cards) + len(accepted) >= self.MAX_STREAMS:
                skipped_limit.append(url)
            else:
                accepted.append(url)

        added = len(accepted)
        if added:
            self._url_input.clear()
            self._add_cards([PresetStream("", url) for url in accepted])

        # Short feedback
        msgs = []
        if added:
            msgs.append(f"✓ {added} streams added.")
        if skipped_dup:
            msgs.append(f"⚠ {len(skipped_dup)} already present (skipped).")
        if skipped_limit:
            msgs.append(f"✗ {len(skipped_limit)} not added: limit {self.MAX_STREAMS} reached.")
        if msgs and (skipped_dup or skipped_limit):
            QMessageBox.information(self, "Result", "\n".join(msgs))

    def _remove_card(self, card: StreamCard):
        if card not in self._cards:
            return
        # Stop the preview if it belongs to this card
        if card is self._active_card:
            self._stop_listening()
        card.stop_stream()
        self._cards.remove(card)
        card.setParent(None)
        card.deleteLater()

        for i, c in enumerate(self._cards):
            c.update_index(i)

        if not self._cards:
            self._hint.show()

        self._relayout()
        self._update_count()

    def _on_listen_requested(self, card: StreamCard):
        if card is self._active_card: self._stop_listening(); return
        self._stop_listening()
        self._active_card = card
        self._active_player = AudioPlayer(card.url)
        self._active_player.stopped.connect(self._on_player_stopped)
        card.set_listening(True)
        self._active_player.start()

    def _stop_listening(self):
        card, player = self._active_card, self._active_player
        self._active_card = self._active_player = None
        if card: card.set_listening(False)
        if player:
            try: player.stopped.disconnect()
            except RuntimeError: pass
            player.stop()

    def _on_player_stopped(self):
        if self._active_card: self._active_card.set_listening(False)
        self._active_card = self._active_player = None

    @staticmethod
    def _compute_row_sizes(n: int) -> list[int]:
        """Compute balanced row sizes (3 or 4 items per row) for n streams."""
        # Predefined layouts for optimal visual balance
        layouts = {
            1: [1],
            2: [2],
            3: [3],
            4: [2, 2],
            5: [3, 2],
            6: [3, 3],
            7: [4, 3],
            8: [4, 4],
            9: [3, 3, 3],
            10: [3, 4, 3],      # Balanced 3-4-3
            11: [4, 4, 3],
            12: [4, 4, 4],
            13: [4, 3, 3, 3],
            14: [3, 4, 3, 4],   # Alternating 3-4-3-4
            15: [4, 4, 4, 3],
            16: [4, 4, 4, 4],
        }
        return layouts.get(n, [4] * (n // 4) + ([n % 4] if n % 4 else []))

    def _relayout(self):
        while self._grid.count():
            item = self._grid.takeAt(0)
            if item and item.widget(): item.widget().setParent(None)
        n = len(self._cards)
        if n == 0:
            self._grid.addWidget(self._hint, 0, 0, 1, 12); self._hint.show(); return
        
        # Compute balanced row sizes
        row_sizes = self._compute_row_sizes(n)
        
        # Use 12-column grid (LCM of 1,2,3,4) for flexible spanning
        # Cards in smaller rows span more columns to fill the same width
        GRID_COLS = 12
        
        # Reset column stretches
        for c in range(GRID_COLS): self._grid.setColumnStretch(c, 1)
        
        # Place cards with column spanning based on row size
        card_idx = 0
        for row_idx, row_size in enumerate(row_sizes):
            col_span = GRID_COLS // row_size  # 12/4=3, 12/3=4, 12/2=6, 12/1=12
            for item_idx in range(row_size):
                if card_idx < len(self._cards):
                    card = self._cards[card_idx]
                    col_start = item_idx * col_span
                    self._grid.addWidget(card, row_idx, col_start, 1, col_span)
                    card.show()
                    card_idx += 1

    def _update_count(self):
        n = len(self._cards)
        self._count_label.setText(f"{n} / {self.MAX_STREAMS}")
        self._add_btn.setEnabled(n < self.MAX_STREAMS)

    def _refresh_all(self):
        now = time.monotonic()
        if now >= self._next_health_check:
            self._next_health_check = now + 1.0
            self._show_mail_status()
        if self.isMinimized():
            return  # monitoring runs in its own thread and is not affected
        std = get_current_metering_standard()
        for card in self._cards:
            try:
                card.refresh_display(std)
            except Exception:
                log.exception("Could not refresh the card of '%s'", card.url)

    def _show_mail_status(self):
        health = self._monitor.health
        if health.error:
            waiting = f" ({health.pending} waiting, retried automatically)" if health.pending else ""
            text, color = f"⚠ ALERT EMAILS ARE FAILING: {health.error}{waiting}", RED
        elif CONFIG.smtp_enabled and CONFIG.silence_alerts_enabled:
            text, color = "✉ Email alerts: ON while LoudStream is open", TEXT_DIM
        else:
            text, color = "✉ Email alerts: OFF", TEXT_DIM
        if self._mail_status.text() != text:
            self._mail_status.setText(text)
            self._mail_status.setStyleSheet(f"color: {color}; font-size: 13px; font-family: 'Courier New';")

    def _show_options(self):
        """Show the options dialog."""
        dialog = OptionsDialog(self._settings_store, self)
        dialog.config_changed.connect(self._on_config_changed)
        dialog.exec()
    
    def _on_config_changed(self):
        """Called when configuration is changed."""
        self._timer.setInterval(CONFIG.refresh_ms)
        self._monitor.configure(CONFIG)
        metering_std = get_current_metering_standard()
        
        # Update the metering standard label in the UI
        self._metering_std_label.setText(f"📊 {metering_std.name}")
        self._metering_std_label.setToolTip(
            f"Active Metering Standard: {metering_std.name}\n"
            f"Target LUFS: {metering_std.lufs_target:+.0f} (±{metering_std.lufs_tolerance:.0f} dB)\n"
            f"Phase warning: < {metering_std.corr_warning:.1f}\n"
            "Change in ⚙ Options"
        )
        
        QMessageBox.information(
            self,
            "Configuration Applied",
            f"Settings updated.\n\n"
            f"Probesize: {CONFIG.probesize // 1000} KB  |  "
            f"Analyze: {CONFIG.analyzeduration // 1000} ms\n"
            f"Refresh: {CONFIG.refresh_ms} ms ({CONFIG.fps:.0f} FPS)  |  "
            f"Smooth: {CONFIG.waveform_smooth}×\n\n"
            f"Standard Metering: {metering_std.name}\n"
            f"Target LUFS: {metering_std.lufs_target:+.0f}  |  "
            f"Φ warning: < {metering_std.corr_warning:.1f}\n\n"
            f"Problems are reported after {CONFIG.alert_confirm_seconds} s."
        )

    def _on_session_unlock(self):
        QTimer.singleShot(200, self._force_refresh_waveforms)
    
    def _force_refresh_waveforms(self):
        for card in self._cards:
            card._plot.repaint()
        self._refresh_all()

    def closeEvent(self, event):
        # ── Unregister Windows session notifications ─────────────────────────
        if IS_WINDOWS and self._wts_registered:
            try:
                hwnd = int(self.winId())
                ctypes.windll.wtsapi32.WTSUnRegisterSessionNotification(hwnd)
            except Exception:
                pass
        
        if self._session_filter:
            try:
                QApplication.instance().removeNativeEventFilter(self._session_filter)
            except Exception:
                pass
        
        self._timer.stop()
        self._stop_listening()
        self._monitor.stop()
        # Last safety net: no ffplay may outlive the window
        kill_all_ffplay()
        event.accept()


# ── Entry point ───────────────────────────────────────────────────────────────
def _log_system_info():
    log.info("LoudStream %s, Python %s, %s %s %s", __version__, platform.python_version(),
             platform.system(), platform.release(), platform.machine())
    if not _find_binary("ffplay"):
        log.warning("ffplay not found: audio preview will not work")


def _open_alert_store(data_dir: Path, messages: list[str]) -> AlertStore:
    try:
        return AlertStore(data_dir / "alerts.db")
    except Exception as exc:
        log.exception("Alert storage not usable")
        messages.append(f"The alert storage in {data_dir} cannot be used ({exc}).\n"
                        "Alerts work, but unsent emails will be lost when LoudStream closes.")
        return AlertStore(Path(tempfile.mkdtemp(prefix="loudstream-")) / "alerts.db")


def main():
    parser = argparse.ArgumentParser(description="LoudStream - Stream Audio Monitor")
    parser.add_argument(
        "-p", "--preset",
        dest="preset",
        help="Name of the preset (saved in LoudStream, with or without .csv extension) or path to a CSV file to load on startup"
    )
    parser.add_argument(
        "preset_pos",
        nargs="?",
        default=None,
        help="Name of the preset or path to a CSV file (positional fallback)"
    )
    args, unknown = parser.parse_known_args()
    preset_arg = args.preset or args.preset_pos

    global CONFIG
    data_dir = user_data_dir()
    _setup_logging(data_dir)
    _log_system_info()
    if IS_WINDOWS:
        # Lets the installer detect a running LoudStream. Freed by Windows when the process ends.
        ctypes.windll.kernel32.CreateMutexW(None, False, "LoudStreamMutex")
    try:
        # v1.1 kept user data next to the program, or in a "customization" subfolder if read-only
        migrate_v11(data_dir, [data_dir / "customization", _bundled("customization")])
    except OSError:
        log.exception("Could not copy the data of version 1.1")
    settings_store = SettingsStore(data_dir / "settings.json")
    CONFIG = settings_store.load()
    store = _open_alert_store(data_dir, settings_store.warnings)
    monitor = Monitor(CONFIG, store, Notifier(store, smtp_config(CONFIG)))

    app = QApplication(sys.argv)
    app.setApplicationName("LoudStream")

    for icon_candidate in (
        _BASE_DIR / "icons" / "LoudStream.ico",
        _BASE_DIR / "_internal" / "icons" / "LoudStream.ico",
        _BASE_DIR / "LoudStream.ico",
        _BASE_DIR.parent / "LoudStream.ico",
    ):
        if icon_candidate.is_file():
            app.setWindowIcon(QIcon(str(icon_candidate)))
            break

    # Global dark palette
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(BG_DARK))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Base, QColor(BG_CARD))
    palette.setColor(QPalette.ColorRole.Text, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Button, QColor(BG_CARD2))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(ACCENT2))
    app.setPalette(palette)

    monitor.start()
    win = MainWindow(monitor, settings_store, data_dir, preset_name=preset_arg)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()