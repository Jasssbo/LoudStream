"""Text of the message opened by the ✉ button of a stream. Alert emails do not use it."""

from PyQt6.QtWidgets import QGroupBox, QLabel, QLineEdit, QTextEdit, QVBoxLayout, QWidget

from loudstream_core.settings import Settings

from ..theme import ACCENT, BG_CARD2, GRAY, TEXT, TEXT_DIM
from .widgets import LABEL_STYLE


class TemplatePage(QWidget):
    def __init__(self, settings: Settings):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        grp_email = QGroupBox("Email Template")
        email_layout = QVBoxLayout(grp_email)
        email_layout.setSpacing(8)

        # Info label
        email_info = QLabel(
            "Customize subject and body for the email button. Placeholders: {stream_name}, {stream_url}")
        email_info.setWordWrap(True)
        email_info.setStyleSheet(f"color: {TEXT_DIM}; font-size: 12px; font-family: 'Courier New';")
        email_layout.addWidget(email_info)

        # Subject
        subj_lbl = QLabel("Subject:")
        subj_lbl.setStyleSheet(LABEL_STYLE)
        email_layout.addWidget(subj_lbl)

        self._email_subject = QLineEdit()
        self._email_subject.setText(settings.email_subject)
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
        body_lbl.setStyleSheet(LABEL_STYLE)
        email_layout.addWidget(body_lbl)

        self._email_body = QTextEdit()
        self._email_body.setPlainText(settings.email_body)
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

        layout.addWidget(grp_email)

    def values(self) -> dict:
        return {"email_subject": self._email_subject.text(), "email_body": self._email_body.toPlainText()}

    def reset(self, defaults: Settings) -> None:
        self._email_subject.setText(defaults.email_subject)
        self._email_body.setPlainText(defaults.email_body)
