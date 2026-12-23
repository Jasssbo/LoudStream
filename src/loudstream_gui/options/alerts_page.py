"""When a stream counts as down, and how often that is repeated."""

from PyQt6.QtWidgets import QCheckBox, QVBoxLayout, QWidget

from loudstream_core.settings import Settings

from .widgets import LABEL_STYLE, add_number_row


class AlertsPage(QWidget):
    def __init__(self, settings: Settings):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setSpacing(8)
        layout.setContentsMargins(0, 0, 0, 0)

        self._alerts_enabled_chk = QCheckBox("Enable alerts (LoudStream must stay open)")
        self._alerts_enabled_chk.setChecked(settings.silence_alerts_enabled)
        self._alerts_enabled_chk.setStyleSheet(LABEL_STYLE + " font-weight: bold;")
        layout.addWidget(self._alerts_enabled_chk)

        self._silence_thresh_spin = add_number_row(
            layout, "Silence threshold (LUFS):", -69, -20, int(settings.silence_threshold_lufs))
        self._confirm_spin = add_number_row(
            layout, "Report after a continuous problem of (seconds):", 10, 3600,
            settings.alert_confirm_seconds)
        self._cooldown_mins_spin = add_number_row(
            layout, "Repeat while still down every (mins):", 5, 1440, int(settings.alert_cooldown_mins))

    def values(self) -> dict:
        return {
            "silence_alerts_enabled": self._alerts_enabled_chk.isChecked(),
            "silence_threshold_lufs": float(self._silence_thresh_spin.value()),
            "alert_confirm_seconds": self._confirm_spin.value(),
            "alert_cooldown_mins": self._cooldown_mins_spin.value(),
        }

    def reset(self, defaults: Settings) -> None:
        self._alerts_enabled_chk.setChecked(defaults.silence_alerts_enabled)
        self._silence_thresh_spin.setValue(int(defaults.silence_threshold_lufs))
        self._confirm_spin.setValue(defaults.alert_confirm_seconds)
        self._cooldown_mins_spin.setValue(defaults.alert_cooldown_mins)
