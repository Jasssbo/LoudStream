"""Building blocks shared by the options pages."""

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QBoxLayout, QHBoxLayout, QLabel, QSlider, QSpinBox

from ..theme import ACCENT, BG_CARD2, GRAY, GRAY2, TEXT, TEXT_DIM

LABEL_STYLE = f"color: {TEXT}; font-size: 14px; font-family: 'Courier New';"

SLIDER_STYLE = f"""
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


def add_slider_row(parent_layout: QBoxLayout, label: str, min_v: int, max_v: int, value: int,
                   unit: str, tip: str) -> tuple[QSlider, QSpinBox, QLabel]:
    """One row of label, slider, editable number and unit. Slider and number follow each other."""
    row = QHBoxLayout()
    row.setSpacing(10)

    lbl = QLabel(label)
    lbl.setFixedWidth(180)
    lbl.setStyleSheet(f"color: {TEXT}; font-size: 14px; font-family: 'Courier New';")
    lbl.setToolTip(tip)

    slider = QSlider(Qt.Orientation.Horizontal)
    slider.setRange(min_v, max_v)
    slider.setValue(value)
    slider.setFixedHeight(28)
    slider.setFixedWidth(220)
    slider.setStyleSheet(SLIDER_STYLE)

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
    spinbox.setToolTip(tip)

    # Extra information (unit, ms, FPS, ...)
    info_lbl = QLabel(unit)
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



def add_number_row(parent_layout: QBoxLayout, label: str, min_v: int, max_v: int, value: int) -> QSpinBox:
    row = QHBoxLayout()
    spinbox = QSpinBox()
    spinbox.setRange(min_v, max_v)
    spinbox.setValue(value)
    spinbox.setFixedWidth(90)
    row.addWidget(QLabel(label))
    row.addStretch()
    row.addWidget(spinbox)
    parent_layout.addLayout(row)
    return spinbox
