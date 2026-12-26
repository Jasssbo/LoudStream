"""One stream: waveform, spectrum, loudness, phase and status."""

import urllib.parse
import webbrowser

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QWIDGETSIZE_MAX,
    QBoxLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
)

from loudstream_core.alerts import Problem, State
from loudstream_core.client import ServiceClient
from loudstream_core.monitor import fill_template
from loudstream_core.presets import PresetStream
from loudstream_core.privacy import hide_secrets
from loudstream_core.settings import Settings
from loudstream_core.standards import MeteringStandard
from loudstream_core.stream_worker import WAVEFORM_HISTORY, DisplayData

from .theme import (
    ACCENT,
    BG_CARD,
    BG_CARD2,
    CHANNEL_L,
    CHANNEL_R,
    CLOSE_BTN,
    GRAY,
    GRAY2,
    GREEN,
    RED,
    TEXT,
    TEXT_DIM,
    YELLOW,
    ZONE_COLORS,
)

pg.setConfigOptions(antialias=False)  # too slow for 16 cards

WAVEFORM_X = np.arange(WAVEFORM_HISTORY, dtype=np.float32)  # shared by all cards


def bar_share(lufs: float) -> float:
    """How far a loudness bar is filled: 0 at -60 LUFS, 1 at -6 LUFS."""
    return max(0.0, min(1.0, (lufs + 60) / 54))


class StreamCard(QFrame):
    """Shows the snapshot of one stream. All decisions are taken by the service."""

    remove_requested = pyqtSignal(object)
    listen_requested = pyqtSignal(object)   # emitted to start or stop listening

    def __init__(self, client: ServiceClient, stream_id: int, stream: PresetStream, index: int,
                 settings: Settings, standard: MeteringStandard, parent=None):
        super().__init__(parent)
        self._client, self.stream_id = client, stream_id
        self.apply_settings(settings, standard)
        self.url = stream.url
        self._address = hide_secrets(stream.url)   # for display
        self.index = index
        self._custom_name = stream.name.strip()  # from the user or the CSV
        self._email = stream.email

        self._state = State.CHECKING
        self._problem: Problem | None = None
        self._in_error = False
        self._dead_channel = ""
        self._listening = False
        self._last_border = None
        self._curves_shown = False
        self._display = DisplayData.empty()

        self._build_ui()

    def apply_settings(self, settings: Settings, standard: MeteringStandard):
        self._settings, self._standard = settings, standard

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
        # 16 cards must fit in 4 rows and 4 columns, also in a small window
        self.setMinimumHeight(145)
        self.setMinimumWidth(300)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 4, 6, 4)
        root.setSpacing(3)

        # ── Header ──────────────────────────────────────────────────────────
        header = QHBoxLayout()
        header.setSpacing(4)

        self._status_dot = QLabel("●")
        self._status_dot.setFont(QFont("Courier", 10))
        self._status_dot.setStyleSheet(f"color: {YELLOW};")
        self._status_dot.setFixedWidth(14)

        self._index_label = QLabel(f"#{self.index + 1}")
        self._index_label.setStyleSheet(f"color: {TEXT_DIM}; font-size: 10px; font-family: 'Courier New';")
        self._index_label.setFixedWidth(22)

        default_name = self._custom_name or self._short_url()
        self._name_edit = QLineEdit(default_name)
        self._name_edit.setPlaceholderText("Stream…")
        self._name_edit.setToolTip(self._address)
        self._name_edit.setFixedHeight(22)
        self._name_edit.setStyleSheet(self._name_style(TEXT))
        self._name_edit.editingFinished.connect(self._on_name_changed)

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

        self._listen_btn = QPushButton("▶")
        self._listen_btn.setFixedSize(22, 20)
        self._listen_btn.setToolTip("Listen to stream")
        self._listen_btn.setStyleSheet(self._listen_btn_style(False))
        self._listen_btn.clicked.connect(lambda: self.listen_requested.emit(self))

        self.remove_btn = remove_btn = QPushButton("✕")
        remove_btn.setToolTip("Stop monitoring this stream and remove it")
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

        # ── Waveform: left channel on top, right channel below ──────────────
        self._plot = pg.PlotWidget(background=BG_CARD2)
        self._plot.disableAutoRange()
        self._plot.setMinimumHeight(36)
        self._plot.hideAxis("left")
        self._plot.hideAxis("bottom")
        self._plot.setMouseEnabled(x=False, y=False)
        self._plot.setXRange(0, WAVEFORM_HISTORY, padding=0)
        self._plot.setYRange(-1.05, 1.05, padding=0)
        self._plot.getPlotItem().setContentsMargins(0, 0, 0, 0)
        self._plot.getPlotItem().getViewBox().setMenuEnabled(False)
        # Also for hidden axes, or Qt warns about the font
        self._plot.getPlotItem().getAxis('left').setStyle(tickFont=QFont("Courier New", 9))
        self._plot.getPlotItem().getAxis('bottom').setStyle(tickFont=QFont("Courier New", 9))

        center_line = pg.InfiniteLine(
            pos=0, angle=0, pen=pg.mkPen(color=GRAY, width=1, style=Qt.PenStyle.DotLine))
        self._plot.addItem(center_line)

        pen_l = pg.mkPen(color=CHANNEL_L, width=1)
        pen_r = pg.mkPen(color=CHANNEL_R, width=1)
        self._curve_l = self._plot.plot([], [], pen=pen_l)
        self._curve_r = self._plot.plot([], [], pen=pen_r)
        self._curves = QBoxLayout(QBoxLayout.Direction.TopToBottom)
        self._curves.setSpacing(root.spacing())
        self._curves.addWidget(self._plot, 1)
        root.addLayout(self._curves, 1)

        # ── Spectrum Analyzer ─────────────────────────────────────────────────
        self._spectrum_plot = pg.PlotWidget(background=BG_CARD2)
        self._spectrum_plot.disableAutoRange()
        self._spectrum_plot.setMinimumHeight(26)
        self._spectrum_plot.setMaximumHeight(45)
        self._spectrum_plot.setMouseEnabled(x=False, y=False)
        self._spectrum_plot.setYRange(-80, 0, padding=0.05)
        # The X values are logarithms: 20 Hz to 20 kHz
        self._spectrum_plot.setXRange(np.log10(20), np.log10(20000), padding=0)
        self._spectrum_plot.getPlotItem().setContentsMargins(0, 0, 0, 0)
        self._spectrum_plot.getPlotItem().getViewBox().setMenuEnabled(False)

        left_axis = self._spectrum_plot.getPlotItem().getAxis('left')
        left_axis.setStyle(tickLength=-5, tickTextOffset=2, tickFont=QFont("Courier New", 8))
        left_axis.setPen(pg.mkPen(color=GRAY, width=1))
        left_axis.setTextPen(pg.mkPen(color=TEXT_DIM))
        left_axis.setWidth(30)
        db_ticks = [(-60, "-60"), (-10, "-10")]
        left_axis.setTicks([db_ticks])

        bottom_axis = self._spectrum_plot.getPlotItem().getAxis('bottom')
        bottom_axis.setStyle(tickLength=-5, tickTextOffset=2, tickFont=QFont("Courier New", 9))
        bottom_axis.setPen(pg.mkPen(color=GRAY, width=1))
        bottom_axis.setTextPen(pg.mkPen(color=TEXT_DIM))
        freq_ticks = [(np.log10(20), "20"), (np.log10(100), "100"),
                      (np.log10(1000), "1k"), (np.log10(10000), "10k"), (np.log10(20000), "20k")]
        bottom_axis.setTicks([freq_ticks])

        self._spectrum_plot.showGrid(x=True, y=False, alpha=0.3)

        pen_spec_l = pg.mkPen(color=CHANNEL_L, width=1.5)
        pen_spec_r = pg.mkPen(color=CHANNEL_R, width=1.5)
        self._spectrum_curve_l = self._spectrum_plot.plot([], [], pen=pen_spec_l)
        self._spectrum_curve_r = self._spectrum_plot.plot([], [], pen=pen_spec_r)
        self._curves.addWidget(self._spectrum_plot)

        # ── Loudness and phase ────────────────────────────────────────────────
        meter_row = QHBoxLayout()
        meter_row.setSpacing(8)

        self._lufs_label = QLabel("LUFS —.—")
        self._lufs_label.setStyleSheet(
            f"color: {ACCENT}; font-size: 10px; font-family: 'Courier New'; font-weight: bold;")

        self._corr_label = QLabel("Φ ——")
        self._corr_label.setStyleSheet(
            f"color: {TEXT_DIM}; font-size: 10px; font-family: 'Courier New'; font-weight: bold;")
        self._corr_label.setToolTip(
            "Stereo Correlation Index\nRange: -1.0 to +1.0\n"
            "+1 = Mono, +0.5 = Stereo, 0 = Unrelated, -1 = Out of phase")

        self._lufs_bar = QProgressBar()
        self._lufs_bar.setRange(0, 100)
        self._lufs_bar.setValue(0)
        self._lufs_bar.setTextVisible(False)
        self._lufs_bar.setFixedHeight(8)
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

        # ── Song title, only in the details of the overview ──────────────────
        # A text field never reads the title as HTML, and it can be selected and copied
        self.song_line = QLineEdit()
        self.song_line.setReadOnly(True)
        self.song_line.setToolTip("The song title that the station sends beside the audio")
        self.song_line.setStyleSheet(
            f"background: transparent; border: none; color: {TEXT}; font-size: 12px;")
        self.song_line.hide()
        root.addWidget(self.song_line)

    def show_as_details(self):
        """One card as wide as the window: waveform on the left, spectrum on the right."""
        self._curves.setDirection(QBoxLayout.Direction.LeftToRight)
        self._curves.setStretchFactor(self._spectrum_plot, 1)
        self._spectrum_plot.setMaximumHeight(QWIDGETSIZE_MAX)
        self._spectrum_plot.getPlotItem().getAxis("left").setTicks(
            [[(db, str(db)) for db in (-60, -40, -20)]])
        self.song_line.show()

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
                border: 1px solid {GRAY};
                padding: 4px 6px;
                font-family: 'Courier New';
                font-size: 11px;
            }}
        """

    # ── Helpers ───────────────────────────────────────────────────────────────
    def _short_url(self, max_len: int = 42) -> str:
        return self._address if len(self._address) <= max_len else self._address[:max_len - 1] + "…"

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

    def set_name(self, name: str):
        """Another window may have changed it."""
        if name != self._custom_name and not self._name_edit.hasFocus():
            self._custom_name = name
            self._refresh_name_display()

    def _on_name_changed(self):
        txt, before = self._name_edit.text().strip(), self._custom_name
        if txt.startswith("⚠"):
            txt = txt.lstrip("⚠").strip()
        if not txt or txt == self._short_url():
            self._custom_name = ""
        else:
            self._custom_name = txt
        if self._custom_name != before:
            self._client.rename(self.stream_id, self._custom_name)
        self._refresh_name_display()

    def _send_email(self):
        """Opens default email client with pre-filled subject about this stream."""
        if not self._email:
            return
        stream_name = self._custom_name or self._short_url()
        values = {"stream_name": stream_name, "stream_url": self._address}
        subject = fill_template(self._settings.email_subject, **values)
        body = fill_template(self._settings.email_body, **values)
        mailto_url = (f"mailto:{self._email}?subject={urllib.parse.quote(subject)}"
                      f"&body={urllib.parse.quote(body)}")
        try:
            webbrowser.open(mailto_url)
        except Exception as e:
            QMessageBox.warning(self, "Email Error", f"Could not open email client:\n{e}")

    # ── Monitoring ────────────────────────────────────────────────────────────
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
        elif self._problem is not None or self._dead_channel:
            self._set_border(YELLOW, 2)
        else:
            self._set_border(GREEN if self._listening else GRAY, 1)

    def _set_error(self, in_error: bool, message: str):
        """Mark the name in red, unless the user is editing it."""
        self._name_edit.setToolTip(f"{self._address}\n⚠ {message}" if in_error else self._address)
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

    def _show_song(self, title: str | None):
        text = f"Song: {'–' if title is None else title or 'the station sends no title'}"
        if text != self.song_line.text():       # keeps a selection while nothing changes
            self.song_line.setText(text)
            self.song_line.setCursorPosition(0)

    def _clear_curves(self):
        for curve in (self._curve_l, self._curve_r, self._spectrum_curve_l, self._spectrum_curve_r):
            curve.setData([], [], skipFiniteCheck=True)

    def _show_nothing(self):
        """Not monitored right now: old values would look as if all were well."""
        self._state, self._problem, self._dead_channel = State.CHECKING, None, ""
        self._update_border()
        self._set_label(self._status_dot, "●", GRAY2)
        self._set_label(self._lufs_label, "NO DATA", TEXT_DIM)
        self._set_label(self._corr_label, "Φ ——", TEXT_DIM)
        self._lufs_bar.setValue(0)
        self._show_song(None)
        if self._curves_shown:
            self._curves_shown = False
            self._clear_curves()

    def refresh_display(self):
        snap = self._client.snapshot(self.stream_id)
        if snap is None:
            self._show_nothing()
            return
        self._state, self._problem, self._dead_channel = snap.state, snap.problem, snap.dead_channel
        self._update_border()
        no_signal = snap.problem in (Problem.DISCONNECTED, Problem.STALLED)
        self._show_song(None if no_signal else snap.title)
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
                f"{snap.problem.value}\n"
                f"Reported after {self._settings.alert_confirm_seconds} s without interruption")
        else:
            lufs, corr = snap.levels.short_term_lufs, snap.levels.correlation
            lufs_color = ZONE_COLORS[self._standard.lufs_zone(lufs)]
            corr_color = ZONE_COLORS[self._standard.corr_zone(corr)]
            self._set_label(self._lufs_label, f"LUFS {lufs:+.1f}", lufs_color)
            if snap.dead_channel:
                self._set_label(self._corr_label, f"⚠ NO {snap.dead_channel.upper()}", YELLOW)
            else:
                self._set_label(self._corr_label, f"Φ {corr:+.2f}", corr_color)
            self._lufs_bar.setValue(int(100 * bar_share(lufs)))
            self._lufs_label.setToolTip(
                "Unstable: this stream keeps going up and down" if snap.state is State.UNSTABLE else
                "Short-term loudness (3 s)\n"
                f"Silence threshold: {self._settings.silence_threshold_lufs:.0f} LUFS")

        if no_signal:
            if self._curves_shown:
                self._curves_shown = False
                self._clear_curves()
        elif self._client.copy_display(self.stream_id, self._display):
            self._curves_shown = True
            d = self._display
            self._curve_l.setData(WAVEFORM_X, d.waveform[0], skipFiniteCheck=True)
            self._curve_r.setData(WAVEFORM_X, d.waveform[1], skipFiniteCheck=True)
            self._spectrum_curve_l.setData(d.spectrum_x, d.spectrum[0], skipFiniteCheck=True)
            self._spectrum_curve_r.setData(d.spectrum_x, d.spectrum[1], skipFiniteCheck=True)
