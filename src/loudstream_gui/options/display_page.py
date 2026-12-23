"""Stream probing, refresh rate and metering standard."""

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QComboBox, QGroupBox, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from loudstream_core.settings import Settings
from loudstream_core.standards import MeteringStandard

from ..theme import ACCENT, BG_CARD2, TEXT_DIM
from .widgets import LABEL_STYLE, add_slider_row


class DisplayPage(QWidget):
    def __init__(self, settings: Settings, standards: dict[str, MeteringStandard]):
        super().__init__()
        self._standards = standards
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.setContentsMargins(0, 0, 0, 0)

        grp_ff = QGroupBox("Stream Probing Parameters")
        ff_layout = QVBoxLayout(grp_ff)
        ff_layout.setSpacing(8)

        # Probesize
        self._probe_slider, self._probe_spin, _ = add_slider_row(
            ff_layout,
            "Probesize (KB)",
            min_v=8, max_v=200, value=settings.probesize // 1000,
            unit="KB",
            tip="Bytes analyzed on connection to detect stream codec. Less = faster, more = stable"
        )

        # Analyze duration
        self._analyze_slider, self._analyze_spin, _ = add_slider_row(
            ff_layout,
            "Analyze duration (ms)",
            min_v=200, max_v=3000, value=settings.analyzeduration // 1000,
            unit="ms",
            tip="Initial stream analysis duration. Less = faster connection"
        )

        layout.addWidget(grp_ff)

        grp_disp = QGroupBox("Display")
        disp_layout = QVBoxLayout(grp_disp)
        disp_layout.setSpacing(8)

        # Refresh rate
        self._refresh_slider, self._refresh_spin, self._refresh_val = add_slider_row(
            disp_layout,
            "Refresh UI (ms)",
            min_v=20, max_v=200, value=settings.refresh_ms,
            unit="ms",
            tip="UI refresh interval. 20ms=50FPS (smooth), 100ms=10FPS (light)"
        )
        self._refresh_slider.valueChanged.connect(
            lambda v: self._refresh_val.setText(f"ms ({1000 // v} FPS)"))

        # Waveform smoothing
        self._smooth_slider, self._smooth_spin, self._smooth_val = add_slider_row(
            disp_layout,
            "Waveform smoothing",
            min_v=1, max_v=16, value=settings.waveform_smooth,
            unit="×",
            tip="Waveform decimation. 1=max detail/CPU, 16=very smooth/light"
        )
        self._smooth_slider.valueChanged.connect(
            lambda v: self._smooth_val.setText(
                {1: "Max detail", 16: "Max smooth"}.get(v, "×")))

        layout.addWidget(grp_disp)

        grp_meter = QGroupBox("Standard Metering (LUFS / Phase Coloring)")
        meter_layout = QVBoxLayout(grp_meter)
        meter_layout.setSpacing(8)

        # Combobox standard
        std_row = QHBoxLayout()
        std_row.setSpacing(12)
        std_lbl = QLabel("Standard")
        std_lbl.setFixedWidth(200)
        std_lbl.setStyleSheet(LABEL_STYLE)
        std_lbl.setToolTip("Select the standard for LUFS and Phase Correlation meter coloring")

        self._metering_combo = QComboBox()
        self._metering_combo.setMinimumHeight(28)

        # All available standards
        for std_name in self._standards:
            self._metering_combo.addItem(std_name, std_name)

        current_idx = max(0, self._metering_combo.findData(settings.metering_standard))
        self._metering_combo.setCurrentIndex(current_idx)

        std_row.addWidget(std_lbl)
        std_row.addWidget(self._metering_combo, 1)
        meter_layout.addLayout(std_row)

        # Description of the standard
        self._std_desc = QLabel()
        self._std_desc.setWordWrap(True)
        self._std_desc.setStyleSheet(
            f"color: {TEXT_DIM}; font-size: 13px; font-family: 'Courier New'; padding: 6px;")
        self._std_desc.setMinimumHeight(42)
        meter_layout.addWidget(self._std_desc)

        # Info target values
        self._std_values = QLabel()
        self._std_values.setStyleSheet(
            f"color: {ACCENT}; font-size: 14px; font-family: 'Courier New'; font-weight: bold; "
            f"padding: 6px; background: {BG_CARD2}; border-radius: 4px;")
        self._std_values.setAlignment(Qt.AlignmentFlag.AlignCenter)
        meter_layout.addWidget(self._std_values)

        # Update the description when the selection changes
        self._metering_combo.currentTextChanged.connect(self._update_metering_desc)
        self._update_metering_desc(self._metering_combo.currentText())

        layout.addWidget(grp_meter)

    def values(self) -> dict:
        return {
            "probesize": self._probe_slider.value() * 1000,
            "analyzeduration": self._analyze_slider.value() * 1000,
            "refresh_ms": self._refresh_slider.value(),
            "waveform_smooth": self._smooth_slider.value(),
            "metering_standard": self._metering_combo.currentData(),
        }

    def reset(self, defaults: Settings) -> None:
        self._probe_slider.setValue(defaults.probesize // 1000)
        self._analyze_slider.setValue(defaults.analyzeduration // 1000)
        self._refresh_slider.setValue(defaults.refresh_ms)
        self._smooth_slider.setValue(defaults.waveform_smooth)
        self._metering_combo.setCurrentIndex(
            max(0, self._metering_combo.findData(defaults.metering_standard)))

    def _update_metering_desc(self, std_name: str):
        """Updates the description and target values for the selected standard."""
        std = self._standards[std_name]
        self._std_desc.setText(std.description)
        self._std_values.setText(
            f"Target: {std.lufs_target:+.0f} LUFS (±{std.lufs_tolerance:.0f} dB)  |  "
            f"Φ warning: < {std.corr_warning:.1f}")
