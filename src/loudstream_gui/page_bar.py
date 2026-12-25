"""Chooses which streams are drawn. The colour of a page tells about streams that are not visible."""

from collections.abc import Iterable

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import QHBoxLayout, QPushButton, QWidget

from loudstream_core.alerts import State
from loudstream_core.monitor import StreamSnapshot

from .theme import ACCENT, BG_CARD2, GRAY, RED, TEXT, YELLOW

PAGE_SIZE = 16


def severity(snapshots: Iterable[StreamSnapshot | None]) -> tuple[int, int]:
    """How many streams are reported as down or unstable, and how many have an unconfirmed problem."""
    known = [s for s in snapshots if s]
    bad = sum(s.state in (State.DOWN, State.UNSTABLE) for s in known)
    return bad, sum(s.problem is not None or bool(s.dead_channel) for s in known
                    if s.state not in (State.DOWN, State.UNSTABLE))


class PageBar(QWidget):
    page_changed = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.page = 0
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(6)
        self._layout.addStretch()
        self._buttons: list[QPushButton] = []
        self._count = 0
        for key, step in (("PgUp", -1), ("PgDown", 1)):
            QShortcut(QKeySequence(key), self, lambda step=step: self.choose(self.page + step))
        self.hide()

    @property
    def visible_range(self) -> range:
        first = self.page * PAGE_SIZE
        return range(first, min(first + PAGE_SIZE, self._count))

    def set_count(self, count: int) -> None:
        """Adapt to the number of streams; the page stays the same if it still exists."""
        self._count = count
        pages = max(1, -(-count // PAGE_SIZE))
        while len(self._buttons) > pages:
            self._buttons.pop().deleteLater()
        while len(self._buttons) < pages:
            number = len(self._buttons)
            button = QPushButton()
            button.setFixedHeight(28)
            button.clicked.connect(lambda _, number=number: self.choose(number))
            self._layout.insertWidget(number, button)
            self._buttons.append(button)
        self.page = min(self.page, pages - 1)
        self.setVisible(pages > 1)
        self.show_severity([(0, 0)] * pages)

    def choose(self, page: int) -> None:
        if 0 <= page < len(self._buttons) and page != self.page:
            self.page = page
            self.page_changed.emit(page)

    def show_severity(self, severities: list[tuple[int, int]]) -> None:
        for number, (button, (bad, doubtful)) in enumerate(zip(self._buttons, severities, strict=True)):
            first = number * PAGE_SIZE + 1
            text = f"{first}–{min(first + PAGE_SIZE - 1, self._count)}"
            text += f"  ⚠ {bad}" if bad else f"  ? {doubtful}" if doubtful else ""
            color = RED if bad else YELLOW if doubtful else TEXT
            border = ACCENT if number == self.page else GRAY
            look = (text, color, border)
            if button.property("look") == look:
                continue        # restyling is expensive
            button.setProperty("look", look)
            button.setText(text)
            button.setToolTip(f"{bad} down or unstable, {doubtful} with a problem that is not confirmed yet\n"
                              "Page Up and Page Down change the page")
            button.setStyleSheet(
                f"QPushButton {{ background: {BG_CARD2}; color: {color}; border: 2px solid {border};"
                " border-radius: 4px; padding: 0 12px; font-size: 13px; font-family: 'Courier New'; }")
