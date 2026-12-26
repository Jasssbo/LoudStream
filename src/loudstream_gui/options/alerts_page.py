"""When a stream counts as down, and how often that is repeated."""

from PyQt6.QtWidgets import QCheckBox, QVBoxLayout, QWidget

from loudstream_core import autostart
from loudstream_core.settings import Settings

from .widgets import LABEL_STYLE, add_number_row


class AlertsPage(QWidget):
    def __init__(self, settings: Settings):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setSpacing(8)
        layout.setContentsMargins(0, 0, 0, 0)

        self._alerts_enabled_chk = QCheckBox("Enable alerts (only while LoudStream is monitoring)")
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

        self._channel_chk = QCheckBox("Also report if one stereo channel is silent for a minute")
        self._channel_chk.setChecked(settings.channel_alerts_enabled)
        self._channel_chk.setStyleSheet(LABEL_STYLE)
        self._channel_chk.setToolTip("Turn this off if a station uses only one channel on purpose")
        layout.addWidget(self._channel_chk)

        self._keep_running_chk = QCheckBox("Keep LoudStream running (start after login and after a crash)")
        self._keep_running_chk.setChecked(settings.keep_running)
        self._keep_running_chk.setStyleSheet(LABEL_STYLE)
        self._keep_running_chk.setEnabled(autostart.is_supported())
        self._keep_running_chk.setToolTip(
            "A small second program starts LoudStream again with the same streams,\n"
            "and reports the interruption to the global recipients."
            if autostart.is_supported() else "Available in the installed Windows version")
        layout.addWidget(self._keep_running_chk)

        self._without_window_chk = QCheckBox("Go on without a window (when the window is closed)")
        self._without_window_chk.setChecked(settings.without_window)
        self._without_window_chk.setStyleSheet(LABEL_STYLE)
        self._without_window_chk.setToolTip(
            "Closing the window leaves monitoring and emails running and saves computing time.\n"
            "With the option above, LoudStream also starts without a window after login.\n"
            "Open LoudStream to see the streams again.")
        layout.addWidget(self._without_window_chk)

    def values(self) -> dict:
        return {
            "channel_alerts_enabled": self._channel_chk.isChecked(),
            "keep_running": self._keep_running_chk.isChecked(),
            "without_window": self._without_window_chk.isChecked(),
            "silence_alerts_enabled": self._alerts_enabled_chk.isChecked(),
            "silence_threshold_lufs": float(self._silence_thresh_spin.value()),
            "alert_confirm_seconds": self._confirm_spin.value(),
            "alert_cooldown_mins": self._cooldown_mins_spin.value(),
        }

    def reset(self, defaults: Settings) -> None:
        self._channel_chk.setChecked(defaults.channel_alerts_enabled)
        self._keep_running_chk.setChecked(defaults.keep_running)
        self._without_window_chk.setChecked(defaults.without_window)
        self._alerts_enabled_chk.setChecked(defaults.silence_alerts_enabled)
        self._silence_thresh_spin.setValue(int(defaults.silence_threshold_lufs))
        self._confirm_spin.setValue(defaults.alert_confirm_seconds)
        self._cooldown_mins_spin.setValue(defaults.alert_cooldown_mins)
