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
One window of LoudStream. The streams are received and watched by the service, LoudStreamHeadless,
which goes on without any window; this program shows them and sends commands. It may be open several
times: 16 streams at a time with waveform, spectrum, short-term LUFS and phase correlation, or an
overview of all of them. This file still holds the main window and the startup code, until they move
to loudstream_gui as well.

Usage:
    python LoudStream.py [--overview] [preset]
"""

import argparse
import ctypes
import functools
import logging
import re
import sys
import time
from pathlib import Path

from loudstream_core import __version__, autostart, launch, usage
from loudstream_core.client import ServiceClient
from loudstream_core.presets import MAX_STREAMS, PresetStream, find_preset, is_valid_stream_url, load_preset, save_preset
from loudstream_core.settings import Settings, SettingsStore, migrate_v11, user_data_dir
from loudstream_core.standards import MeteringStandard, load_standards, pick_standard
from loudstream_core.startup import hold_mutex, setup_logging
from loudstream_gui.audio_player import AudioPlayer, kill_all_ffplay
from loudstream_gui.options import OptionsDialog
from loudstream_gui.overview import Overview
from loudstream_gui.page_bar import PAGE_SIZE, PageBar, severity
from loudstream_gui.platform_windows import IS_WINDOWS, NOTIFY_FOR_THIS_SESSION, SessionNotificationFilter
from loudstream_gui.runtime import BACKGROUND, BASE_DIR, bundled, collect_garbage_here, find_binary
from loudstream_gui.stream_card import StreamCard
from loudstream_gui.theme import ACCENT, ACCENT2, BG_CARD, BG_CARD2, BG_DARK, GRAY, GRAY2, GREEN, RED, TEXT, TEXT_DIM

log = logging.getLogger("loudstream")

from PyQt6.QtWidgets import (QApplication, QMainWindow, QWidget, QGridLayout, QVBoxLayout,
    QHBoxLayout, QPushButton, QLabel, QFrame, QScrollArea, QInputDialog,
    QMessageBox, QTextEdit, QComboBox, QFileDialog)
from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QPalette, QIcon


# ── Main window ───────────────────────────────────────────────────────
class MainWindow(QMainWindow):
    MAX_STREAMS = MAX_STREAMS
    _keep_running_failed = pyqtSignal(str)

    def __init__(self, client: ServiceClient, settings: Settings, settings_store: SettingsStore,
                 data_dir: Path, preset_name: str | None = None, overview: bool = False):
        super().__init__()
        self.setWindowTitle("LoudStream")
        self.setMinimumSize(1100, 700)
        self._client = client
        self._streams: dict[int, PresetStream] = {}     # as told by the service
        self._cards: dict[int, StreamCard] = {}         # made when they are first seen
        self._preset = ""                               # the one the service has loaded last
        self._active_player: AudioPlayer | None = None
        self._active_card:  StreamCard  | None = None

        self._settings = settings       # replaced as a whole, never modified, by _on_config_changed
        self._standards = load_standards(bundled("customization", "metering_standards", "standards.json"))
        self._settings_store = settings_store
        self._preset_dir = data_dir / "presets"
        self._preset_dir.mkdir(parents=True, exist_ok=True)
        self._next_health_check = 0.0
        self._wanted_preset = preset_name
        self._session_ending = False
        self._settings_known: Settings | None = None
        self._drawn: set[int] | None = None     # the streams whose curves are calculated
        QApplication.instance().commitDataRequest.connect(self._on_session_ending)
        self._keep_running_failed.connect(
            lambda text: QMessageBox.warning(self, "Keep LoudStream running", text))
        if settings.keep_running and autostart.is_supported():
            BACKGROUND.submit(self._apply_keep_running, True)   # an update of LoudStream removes the task

        self._build_ui()
        self._refresh_preset_list()
        self._preset_combo.setCurrentIndex(-1)      # until it is known: "Overwrite" must hit the right one
        self._switch_view(overview)

        self._timer = QTimer()
        self._timer.timeout.connect(self._refresh_all)
        self._timer.start(self._settings.refresh_ms)

        # From the window on purpose: missing rows then show that it did not react
        self._usage_log = usage.UsageLog(data_dir / "logs" / "usage-window.csv")
        self._recording = None
        self._usage_timer = QTimer()
        self._usage_timer.timeout.connect(self._record_usage)
        self._usage_timer.start(usage.EVERY_SEC * 1000)
        QTimer.singleShot(0, self._record_usage)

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

        if settings_store.warnings:
            self._tell_later("LoudStream", "\n\n".join(settings_store.warnings))

    def _tell_later(self, title: str, text: str):
        """Shown on its own: the window goes on and does not wait for the answer."""
        QTimer.singleShot(0, lambda: QMessageBox.warning(self, title, text))

    @property
    def _standard(self) -> MeteringStandard:
        return pick_standard(self._standards, self._settings.metering_standard)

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
        self._metering_std_label = QLabel(f"📊 {self._standard.name}")
        std = self._standard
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

        self._count_label = QLabel(f"0 / {self.MAX_STREAMS}")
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
        quit_btn.setToolTip("Close this window")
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

        self._view_btn = _small_btn("", "Switch between all streams at a glance and their meters")
        self._view_btn.clicked.connect(lambda: self._switch_view(not self._in_overview))
        window_btn = _small_btn("⧉ New window", "Open another window, e.g. for a second page or screen")
        window_btn.clicked.connect(self._open_window)
        preset_bar.addWidget(self._view_btn)
        preset_bar.addWidget(window_btn)
        main_layout.addLayout(preset_bar)

        # ── Email alert status ──
        self._mail_status = QLabel()
        self._mail_status.setWordWrap(True)
        main_layout.addWidget(self._mail_status)

        # ── Overview of all streams, or pages with meters ──
        self._overview = Overview(self._make_card, self._drop_card)
        main_layout.addWidget(self._overview, 1)
        self._meters = QWidget()
        meters_layout = QVBoxLayout(self._meters)
        meters_layout.setContentsMargins(0, 0, 0, 0)
        meters_layout.setSpacing(10)
        main_layout.addWidget(self._meters, 1)

        # ── Pages ──
        self._pages = PageBar()
        self._pages.page_changed.connect(self._on_page_changed)
        meters_layout.addWidget(self._pages)

        # ── Scroll area with grid ──
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._grid_container = QWidget()
        self._grid = QGridLayout(self._grid_container)
        self._grid.setSpacing(4)  # Minimal grid spacing
        self._scroll.setWidget(self._grid_container)

        meters_layout.addWidget(self._scroll, 1)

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

    def _load_preset_file(self, path: Path, replace: bool = False):
        """Add the streams of a CSV file, or replace the current ones."""
        already = frozenset() if replace else frozenset(s.url for s in self._streams.values())
        try:
            report = load_preset(path, self.MAX_STREAMS - len(already), already)
        except (OSError, ValueError) as e:
            QMessageBox.critical(self, "Preset read error", str(e))
            return

        # A file from another folder is no preset: "Overwrite" must not hit another one with its streams
        preset = path.stem if path.parent == self._preset_dir else ""
        if replace and report.streams:
            self._client.replace(report.streams, preset)
        else:
            self._client.add(report.streams, preset)

        problems = report.problems
        if not report.streams and not problems:
            problems = ["No streams found. Expected columns: name, url, email."]
        if problems:
            self._show_preset_problems(f"{path.name}: {len(report.streams)} streams loaded.", problems)

    def _show_preset_problems(self, title: str, problems: list[str]):
        text = f"{title}\n\n" + "\n".join(problems[:20])
        if len(problems) > 20:
            text += f"\n… and {len(problems) - 20} more"
        self._tell_later("Preset loaded with problems", text)

    # ── What the service says ──────────────────────────────────────────────────
    def _follow_service(self):
        """Take over what has changed, here or in another window."""
        client = self._client
        if client.settings is not None and client.settings != self._settings and client.settings is not \
                self._settings_known:
            self._use_settings(client.settings)
        self._settings_known = client.settings
        if client.streams is not self._streams:
            self._take_streams(client.streams)
        if client.connected and client.preset != self._preset:
            self._preset = client.preset
            self._preset_combo.setCurrentIndex(self._preset_combo.findText(self._preset))
        if client.problems:
            problems, client.problems = client.problems, []
            self._show_preset_problems("Problems at the start:", problems)
        if client.connected and self._wanted_preset:
            wanted, self._wanted_preset = self._wanted_preset, None
            if not client.started_service:
                QTimer.singleShot(0, functools.partial(self._offer_preset, wanted))
        self._hint.setText("No active streams.\nPaste URLs above or load a CSV preset." if client.connected
                           else "Waiting for the monitoring…")

    def _offer_preset(self, name: str):
        """This window was opened with a preset, but other streams are being monitored already."""
        path = find_preset(self._preset_dir, name)
        if path is None:
            QMessageBox.warning(self, "LoudStream", f"Preset '{name}' was not found.")
            return
        try:
            wanted = {s.url for s in load_preset(path).streams}
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, "Preset read error", str(e))
            return
        current = {s.url for s in self._streams.values()}
        if wanted <= current:
            return
        if not current or QMessageBox.question(
                self, "Confirm", f"LoudStream is already monitoring {len(current)} other stream(s).\n\n"
                f"Replace them with «{path.stem}»?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            self._load_preset_file(path, replace=True)

    def _take_streams(self, streams: dict[int, PresetStream]):
        # After a restart of the service the same number may mean another stream
        for stream_id in [i for i, c in self._cards.items() if i not in streams or streams[i].url != c.url]:
            card = self._cards.pop(stream_id)
            self._grid.removeWidget(card)
            self._drop_card(card)
        if self._overview.card and streams.get(self._overview.chosen, PresetStream("", "")).url \
                != self._overview.card.url:
            self._overview.choose(None)
        same_list = list(streams) == list(self._streams)
        self._streams = streams
        for card in self._all_cards():
            card.set_name(streams[card.stream_id].name)
        if not same_list:
            for number, stream_id in enumerate(streams):
                if card := self._cards.get(stream_id):
                    card.update_index(number)
            self._overview.set_streams(list(streams))
            self._relayout()
            self._update_count()

    def _all_cards(self) -> list[StreamCard]:
        return [*self._cards.values(), *([self._overview.card] if self._overview.card else [])]

    def _make_card(self, stream_id: int) -> StreamCard:
        card = StreamCard(self._client, stream_id, self._streams[stream_id], list(self._streams).index(stream_id),
                          self._settings, self._standard)
        card.listen_requested.connect(self._on_listen_requested)
        return card

    def _drop_card(self, card: StreamCard):
        if card is self._active_card:
            self._stop_listening()
        card.hide()
        card.deleteLater()

    def _visible_ids(self) -> list[int]:
        """The streams of the current page."""
        ids = list(self._streams)
        return [ids[i] for i in self._pages.visible_range if i < len(ids)]

    # ── Views ──────────────────────────────────────────────────────────────────
    @property
    def _in_overview(self) -> bool:
        return self._meters.isHidden()

    def _switch_view(self, overview: bool):
        self._meters.setVisible(not overview)
        self._overview.setVisible(overview)
        self._view_btn.setText("▤ Meters" if overview else "▦ Overview")
        self._relayout()
        self._refresh_all()

    def _open_window(self):
        try:
            launch.start(launch.program(launch.WINDOW, *([] if self._in_overview else ["--overview"])))
        except OSError as exc:
            QMessageBox.critical(self, "New window", str(exc))

    def _save_preset_to(self, path: Path):
        """Save name, url and email of all streams."""
        if not self._streams:
            QMessageBox.warning(self, "No streams", "There are no active streams to save.")
            return
        try:
            save_preset(path, list(self._streams.values()))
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
        if self._streams:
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
                self._preset_combo.setCurrentIndex(self._preset_combo.findText(self._preset))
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
            if any(s.url == url for s in self._streams.values()) or url in accepted:
                skipped_dup.append(url)
            elif len(self._streams) + len(accepted) >= self.MAX_STREAMS:
                skipped_limit.append(url)
            else:
                accepted.append(url)

        added = len(accepted)
        if added:
            self._url_input.clear()
            self._client.add([PresetStream("", url) for url in accepted])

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

    def _on_listen_requested(self, card: StreamCard):
        if card is self._active_card: self._stop_listening(); return
        self._stop_listening()
        self._active_card = card
        self._active_player = AudioPlayer(card.url, self._settings.probesize, self._settings.analyzeduration)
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
        self._pages.set_count(len(self._streams))
        for card in self._cards.values():
            card.hide()
        if self._in_overview:
            return      # laid out when it is shown
        for stream_id in self._visible_ids():
            if stream_id not in self._cards:
                card = self._cards[stream_id] = self._make_card(stream_id)
                card.remove_requested.connect(lambda card: self._client.remove(card.stream_id))
        cards = [self._cards[i] for i in self._visible_ids()]
        n = len(cards)
        if n == 0:
            self._grid.addWidget(self._hint, 0, 0, 1, 12); self._hint.show(); return
        self._hint.hide()
        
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
                if card_idx < n:
                    card = cards[card_idx]
                    col_start = item_idx * col_span
                    self._grid.addWidget(card, row_idx, col_start, 1, col_span)
                    card.show()
                    card_idx += 1

        self._draw_visible()

    def _on_page_changed(self, _page: int):
        self._relayout()
        self._show_pages()
        self._refresh_all()

    def _draw_visible(self):
        """Curves are calculated only for cards that can be seen."""
        if self.isMinimized():
            wanted = set()
        elif self._in_overview:
            wanted = {self._overview.chosen} - {None}
        else:
            wanted = set(self._visible_ids())
        if wanted != self._drawn:
            self._drawn = wanted
            self._client.show(wanted)

    def _show_pages(self):
        """The page buttons tell about problems of streams that are not visible."""
        snapshots = [self._client.snapshot(i) for i in self._streams]
        self._pages.show_severity([severity(snapshots[i:i + PAGE_SIZE])
                                   for i in range(0, max(1, len(snapshots)), PAGE_SIZE)])

    def _update_count(self):
        n = len(self._streams)
        self._count_label.setText(f"{n} / {self.MAX_STREAMS}")
        self._add_btn.setEnabled(n < self.MAX_STREAMS)

    def _refresh_all(self):
        self._follow_service()
        now = time.monotonic()
        if now >= self._next_health_check:
            self._next_health_check = now + 1.0
            self._show_mail_status()
            self._show_pages()
        self._draw_visible()
        if self.isMinimized():
            return  # monitoring runs in its own thread and is not affected
        if self._in_overview:
            self._overview.refresh(self._streams, self._client.snapshot)
            return
        for card in [self._cards[i] for i in self._visible_ids()]:
            try:
                card.refresh_display()
            except Exception:
                log.exception("Could not refresh card %d", card.index + 1)

    def _apply_keep_running(self, wanted: bool):
        """In the background: Windows may take a few seconds."""
        watchdog = BASE_DIR / autostart.WATCHDOG_EXE
        try:
            if not wanted:
                autostart.disable()
            elif not autostart.is_enabled(watchdog):
                autostart.enable(watchdog)
        except Exception as exc:
            log.error("Could not change the watchdog: %s", exc)
            self._keep_running_failed.emit(f"Windows did not accept the change:\n{exc}")

    def _on_session_ending(self, *_):
        """Windows is shutting down: not a decision of the user, so LoudStream comes back after login."""
        self._session_ending = True
        QTimer.singleShot(60_000, self._on_session_kept)

    def _on_session_kept(self):
        self._session_ending = False    # another program prevented the shutdown

    def _record_usage(self):
        if self._recording and not self._recording.done():
            return      # the disk does not answer; do not occupy another thread
        snapshots = [self._client.snapshot(i) for i in self._streams]
        fine = sum(s is not None and s.problem is None for s in snapshots)
        health = self._client.health
        self._recording = BACKGROUND.submit(
            self._usage_log.write, len(snapshots), fine, health.pending, not health.error)

    def _show_mail_status(self):
        health = self._client.health
        if not self._client.connected:
            text, color = f"⚠ {health.error}", RED if self._client.was_connected else TEXT_DIM
        elif health.error:
            waiting = f" ({health.pending} waiting, retried automatically)" if health.pending else ""
            text, color = f"⚠ ALERT EMAILS ARE FAILING: {health.error}{waiting}", RED
        elif self._settings.smtp_enabled and self._settings.silence_alerts_enabled:
            text, color = "✉ Email alerts: ON while LoudStream is open", TEXT_DIM
        else:
            text, color = "✉ Email alerts: OFF", TEXT_DIM
        if self._mail_status.text() != text:
            self._mail_status.setText(text)
            self._mail_status.setStyleSheet(f"color: {color}; font-size: 13px; font-family: 'Courier New';")

    def _show_options(self):
        """Show the options dialog."""
        dialog = OptionsDialog(self._settings, self._settings_store, self._standards, self)
        dialog.config_changed.connect(self._on_config_changed)
        dialog.exec()
    
    def _on_config_changed(self, settings: Settings):
        """The options of this window were applied. The service tells the other windows."""
        if settings.keep_running != self._settings.keep_running and autostart.is_supported():
            BACKGROUND.submit(self._apply_keep_running, settings.keep_running)
        self._client.configure(settings)
        self._use_settings(settings)
        metering_std = self._standard
        QMessageBox.information(
            self,
            "Configuration Applied",
            f"Settings updated.\n\n"
            f"Probesize: {self._settings.probesize // 1000} KB  |  "
            f"Analyze: {self._settings.analyzeduration // 1000} ms\n"
            f"Refresh: {self._settings.refresh_ms} ms ({self._settings.fps:.0f} FPS)  |  "
            f"Smooth: {self._settings.waveform_smooth}×\n\n"
            f"Standard Metering: {metering_std.name}\n"
            f"Target LUFS: {metering_std.lufs_target:+.0f}  |  "
            f"Φ warning: < {metering_std.corr_warning:.1f}\n\n"
            f"Problems are reported after {self._settings.alert_confirm_seconds} s."
        )

    def _use_settings(self, settings: Settings):
        """The only place where settings change: everything that uses them is told here."""
        self._settings = settings
        self._timer.setInterval(self._settings.refresh_ms)
        metering_std = self._standard
        for card in self._all_cards():
            card.apply_settings(settings, metering_std)

        # Update the metering standard label in the UI
        self._metering_std_label.setText(f"📊 {metering_std.name}")
        self._metering_std_label.setToolTip(
            f"Active Metering Standard: {metering_std.name}\n"
            f"Target LUFS: {metering_std.lufs_target:+.0f} (±{metering_std.lufs_tolerance:.0f} dB)\n"
            f"Phase warning: < {metering_std.corr_warning:.1f}\n"
            "Change in ⚙ Options"
        )

    def _on_session_unlock(self):
        QTimer.singleShot(200, self._force_refresh_waveforms)
    
    def _force_refresh_waveforms(self):
        for card in self._all_cards():
            card._plot.repaint()
        self._refresh_all()

    def closeEvent(self, event):
        stop = False        # the monitoring, not only this window
        others = self._client.windows > 1
        if not self._session_ending and not others:
            stop = True
            if self._settings.without_window and self._streams:
                answer = QMessageBox.question(
                    self, "Close the window?",
                    "Go on monitoring without a window?\n\n"
                    "Yes: monitoring and alert emails go on. Open LoudStream to see the streams again.\n"
                    "No: monitoring stops.",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
                    | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Yes)
                if answer not in (QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No):
                    event.ignore()
                    return
                stop = answer == QMessageBox.StandardButton.No
            elif self._settings.keep_running:
                answer = QMessageBox.question(
                    self, "Close LoudStream?",
                    "Monitoring and alert emails stop until you open LoudStream again or log in again.\n\n"
                    "Close it?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No)
                if answer != QMessageBox.StandardButton.Yes:
                    event.ignore()
                    return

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
        self._usage_timer.stop()
        self._stop_listening()
        self._client.close(stop_service=stop)
        # Last safety net: no ffplay may outlive the window
        kill_all_ffplay()
        event.accept()


# ── Entry point ───────────────────────────────────────────────────────────────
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
    parser.add_argument("--overview", action="store_true", help="Show all streams at a glance")
    args, unknown = parser.parse_known_args()
    preset_arg = args.preset or args.preset_pos

    data_dir = user_data_dir()
    setup_logging(data_dir, "window.log")
    if not find_binary("ffplay"):
        log.warning("ffplay not found: audio preview will not work")
    hold_mutex()
    try:
        # v1.1 kept user data next to the program, or in a "customization" subfolder if read-only
        migrate_v11(data_dir, [data_dir / "customization", bundled("customization")])
    except OSError:
        log.exception("Could not copy the data of version 1.1")
    settings_store = SettingsStore(data_dir / "settings.json")
    settings = settings_store.load()
    if preset_arg and Path(preset_arg).is_file():
        preset_arg = str(Path(preset_arg).resolve())    # the service has another working folder
    # Without a preset: what has been monitored without a window
    resume = not preset_arg and settings.without_window

    app = QApplication(sys.argv)
    app.setApplicationName("LoudStream")
    collect_garbage_here(app)

    for icon_candidate in (
        BASE_DIR / "icons" / "LoudStream.ico",
        BASE_DIR / "_internal" / "icons" / "LoudStream.ico",
        BASE_DIR / "LoudStream.ico",
        BASE_DIR.parent / "LoudStream.ico",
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

    client = ServiceClient(data_dir, lambda again: launch.start(
        launch.service_for_window(data_dir, preset_arg, again or resume)))
    client.open()
    win = MainWindow(client, settings, settings_store, data_dir, preset_name=preset_arg, overview=args.overview)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()