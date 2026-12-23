"""The options window: puts the pages together, then saves and announces the result."""

from dataclasses import replace

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from loudstream_core.settings import Settings, SettingsStore
from loudstream_core.standards import MeteringStandard

from ..theme import ACCENT, ACCENT2, BG_CARD, BG_CARD2, BG_DARK, GRAY, TEXT, TEXT_DIM
from .alerts_page import AlertsPage
from .display_page import DisplayPage
from .email_page import EmailPage
from .template_page import TemplatePage

_SECONDARY_BUTTON = f"""
    QPushButton {{
        background: {BG_CARD2}; color: {TEXT_DIM};
        border: 1px solid {GRAY}; border-radius: 5px;
        padding: 10px 18px; font-size: 15px; font-family: 'Courier New';
    }}
    QPushButton:hover {{ background: {GRAY}; color: {TEXT}; }}
"""


class OptionsDialog(QDialog):
    """Edits a copy of the settings; nothing changes until Apply."""

    config_changed = pyqtSignal(object)     # the new Settings

    def __init__(self, settings: Settings, store: SettingsStore, standards: dict[str, MeteringStandard],
                 parent=None):
        super().__init__(parent)
        self._settings = settings
        self._store = store
        self.display = DisplayPage(settings, standards)
        self.template = TemplatePage(settings)
        self.alerts = AlertsPage(settings)
        self.email = EmailPage(settings)
        self._pages = (self.display, self.template, self.alerts, self.email)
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
        """)  # noqa: E501 - embedded arrow images
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.setContentsMargins(20, 16, 20, 16)

        # ── Header row: Author + Title ─────────────────────────────────────
        header_row = QHBoxLayout()
        header_row.setSpacing(10)

        author_lbl = QLabel("Made by: Andrea Mazzurana")
        author_lbl.setStyleSheet(
            f"color: {TEXT_DIM}; font-size: 12px; font-family: 'Courier New'; font-style: italic;")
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

        # Rules and mail server share one box
        alert_box = QGroupBox("Silence & Stream-Down Alerts (SMTP)")
        alert_layout = QVBoxLayout(alert_box)
        alert_layout.setSpacing(8)
        alert_layout.addWidget(self.alerts)
        alert_layout.addWidget(self.email)

        for widget in (self.display, self.template, alert_box):
            scroll_layout.addWidget(widget)
        scroll_layout.addStretch()

        # Finalize scroll area
        scroll.setWidget(scroll_content)
        layout.addWidget(scroll, 1)

        # ── Buttons ─────────────────────────────────────────────────────
        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        reset_btn = QPushButton("↺ Reset")
        reset_btn.setFixedHeight(40)
        reset_btn.setStyleSheet(_SECONDARY_BUTTON)
        reset_btn.clicked.connect(self._reset_defaults)

        cancel_btn = QPushButton("Cancel")
        cancel_btn.setFixedHeight(40)
        cancel_btn.setStyleSheet(_SECONDARY_BUTTON)
        cancel_btn.clicked.connect(self.reject)

        apply_btn = QPushButton("✓ Apply")
        apply_btn.setFixedHeight(40)
        apply_btn.clicked.connect(self._apply)

        btn_row.addWidget(reset_btn)
        btn_row.addStretch()
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(apply_btn)
        layout.addLayout(btn_row)

    def _reset_defaults(self):
        """Fill in factory values. Like any other edit, they count only after Apply."""
        for page in self._pages:
            page.reset(Settings())

    def _edited_settings(self) -> Settings:
        return replace(self._settings, **{k: v for page in self._pages for k, v in page.values().items()})

    def _apply(self):
        new = self._edited_settings()
        problems = self.email.problems()
        if problems:
            QMessageBox.warning(self, "Email settings", "\n".join(problems))
            return
        try:
            if self._store.needs_plaintext(new):
                answer = QMessageBox.question(
                    self, "Password storage",
                    "No secure password storage is available on this computer.\n\n"
                    "Save the SMTP password unencrypted, readable only by your user account?\n"
                    "Choose No to go back; you can use the LOUDSTREAM_SMTP_PASS "
                    "environment variable instead.")
                if answer != QMessageBox.StandardButton.Yes:
                    return
            self._store.save(new)
        except OSError as exc:
            QMessageBox.critical(self, "Settings not saved",
                                 f"{exc}\n\nThe changes apply until LoudStream is closed.")
        self._settings = new
        self.config_changed.emit(new)
        self.accept()
