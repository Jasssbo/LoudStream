"""Recipients and mail server for alert emails, with a real test message."""

from dataclasses import replace

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from loudstream_core.monitor import smtp_config
from loudstream_core.notifier import SmtpConfig, deliver, describe_error, split_recipients
from loudstream_core.settings import SECURITY_MODES, Settings

from ..runtime import BACKGROUND
from ..theme import ACCENT, BG_CARD2, GRAY, GREEN, TEXT


class EmailPage(QWidget):
    _smtp_test_done_sig = pyqtSignal(bool, str, str)

    def __init__(self, settings: Settings):
        super().__init__()
        self._settings = settings
        layout = QVBoxLayout(self)
        layout.setSpacing(8)
        layout.setContentsMargins(0, 0, 0, 0)

        # Global alert recipient email
        dest_lbl = QLabel("Global recipients (separate several with a comma):")
        layout.addWidget(dest_lbl)
        self._global_email_edit = QLineEdit(settings.global_alert_email)
        self._global_email_edit.setPlaceholderText("e.g. alerts@myradio.com")
        self._global_email_edit.setStyleSheet(f"""
            QLineEdit {{
                background: {BG_CARD2}; color: {TEXT};
                border: 1px solid {GRAY}; border-radius: 4px;
                padding: 6px 10px; font-family: 'Courier New'; font-size: 14px;
            }}
        """)
        layout.addWidget(self._global_email_edit)

        # SMTP settings
        self._smtp_enabled_chk = QCheckBox("Send alerts by email")
        self._smtp_enabled_chk.setChecked(settings.smtp_enabled)
        self._smtp_enabled_chk.setStyleSheet(
            f"color: {ACCENT}; font-size: 14px; font-family: 'Courier New'; font-weight: bold;")
        layout.addWidget(self._smtp_enabled_chk)

        smtp_grid = QGridLayout()
        smtp_grid.setSpacing(8)

        smtp_grid.addWidget(QLabel("SMTP Host:"), 0, 0)
        self._smtp_host_edit = QLineEdit(settings.smtp_host)
        self._smtp_host_edit.setPlaceholderText("e.g. smtp.gmail.com")
        smtp_grid.addWidget(self._smtp_host_edit, 0, 1)

        smtp_grid.addWidget(QLabel("Port:"), 0, 2)
        self._smtp_port_spin = QSpinBox()
        self._smtp_port_spin.setRange(1, 65535)
        self._smtp_port_spin.setValue(settings.smtp_port)
        smtp_grid.addWidget(self._smtp_port_spin, 0, 3)

        smtp_grid.addWidget(QLabel("Username:"), 1, 0)
        self._smtp_user_edit = QLineEdit(settings.smtp_user)
        self._smtp_user_edit.setPlaceholderText("e.g. myuser@gmail.com")
        smtp_grid.addWidget(self._smtp_user_edit, 1, 1)

        smtp_grid.addWidget(QLabel("Password:"), 1, 2)
        self._smtp_pass_edit = QLineEdit(settings.smtp_pass)
        self._smtp_pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        smtp_grid.addWidget(self._smtp_pass_edit, 1, 3)

        smtp_grid.addWidget(QLabel("From address:"), 2, 0)
        self._smtp_from_edit = QLineEdit(settings.smtp_from)
        self._smtp_from_edit.setPlaceholderText("only if different from the username")
        smtp_grid.addWidget(self._smtp_from_edit, 2, 1)

        smtp_grid.addWidget(QLabel("Security:"), 2, 2)
        self._smtp_security_combo = QComboBox()
        labels = ("SSL/TLS (465)", "STARTTLS (587)", "None - not encrypted")
        for mode, text in zip(SECURITY_MODES, labels, strict=True):
            self._smtp_security_combo.addItem(text, mode)
        self._smtp_security_combo.setCurrentIndex(SECURITY_MODES.index(settings.smtp_security))
        self._smtp_security_combo.currentIndexChanged.connect(self._suggest_port)
        smtp_grid.addWidget(self._smtp_security_combo, 2, 3)

        layout.addLayout(smtp_grid)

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
        layout.addLayout(smtp_btn_row)
        self._smtp_test_done_sig.connect(self._on_smtp_test_result)

    def values(self) -> dict:
        return {
            "global_alert_email": self._global_email_edit.text().strip(),
            "smtp_enabled": self._smtp_enabled_chk.isChecked(),
            "smtp_host": self._smtp_host_edit.text().strip(),
            "smtp_port": self._smtp_port_spin.value(),
            "smtp_security": self._smtp_security_combo.currentData(),
            "smtp_user": self._smtp_user_edit.text().strip(),
            "smtp_from": self._smtp_from_edit.text().strip(),
            "smtp_pass": self._smtp_pass_edit.text(),
        }

    def reset(self, defaults: Settings) -> None:
        """Keep the mail server and the recipients: they have no useful factory values."""

    def problems(self) -> list[str]:
        """Why alert emails could not work with these values."""
        _, invalid = split_recipients(self._global_email_edit.text())
        found = [f"Invalid recipient: {address}" for address in invalid]
        config = self._config()
        if config.enabled:
            try:
                config.check()
            except Exception as exc:
                found.append(str(exc))
        return found

    def _config(self) -> SmtpConfig:
        return smtp_config(replace(self._settings, **self.values()))

    def _suggest_port(self):
        """Follow the security mode, but keep a port the user chose deliberately."""
        if self._smtp_port_spin.value() in (25, 465, 587):
            self._smtp_port_spin.setValue({"ssl": 465, "starttls": 587, "none": 25}[
                self._smtp_security_combo.currentData()])

    def _on_smtp_test_result(self, success: bool, msg: str, to_email: str):
        self._test_smtp_btn.setEnabled(True)
        if success:
            QMessageBox.information(
                self, "SMTP Test Success", f"✓ Test email sent successfully to:\n{to_email}")
        else:
            QMessageBox.critical(self, "SMTP Test Failure", f"✗ Could not send test email:\n{msg}")

    def _test_smtp_connection(self):
        valid, invalid = split_recipients(self._global_email_edit.text())
        if invalid or not valid:
            QMessageBox.warning(self, "SMTP Test", "Not a valid address: " + ", ".join(invalid)
                                if invalid else "Please enter a global recipient first.")
            return
        cfg = self._config()
        self._test_smtp_btn.setEnabled(False)
        BACKGROUND.submit(self._run_smtp_test, cfg, valid)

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
