"""All streams at a glance: name, level and a colour for problems. A click shows the details of one."""

import math
from collections.abc import Callable

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import QGridLayout, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from loudstream_core.alerts import Problem, State
from loudstream_core.monitor import StreamSnapshot
from loudstream_core.presets import PresetStream
from loudstream_core.privacy import hide_secrets
from loudstream_core.standards import NO_SIGNAL_LUFS

from .stream_card import StreamCard, bar_share
from .theme import ACCENT, BG_CARD2, GRAY, GREEN, RED, TEXT, YELLOW

_TILE_SHAPE = 4.0       # width : height that looks best
_MIN_WIDTH, _MIN_HEIGHT = 110, 24
_DETAIL_HEIGHT = 260
_PROBLEM_WORDS = {Problem.DISCONNECTED: "DOWN", Problem.STALLED: "STALL", Problem.SILENCE: "SILENT"}


def tile_look(snapshot: StreamSnapshot | None) -> tuple[str, str, str]:
    """(sign, colour, meaning). The sign is for those who cannot tell the colours apart."""
    if snapshot is None:
        return "", GRAY, "No data"
    if snapshot.state is State.DOWN:
        return "⚠ ", RED, snapshot.problem.value if snapshot.problem else "Down, audio is just coming back"
    if snapshot.state is State.UNSTABLE:
        return "⚠ ", RED, "Unstable: this stream keeps going up and down"
    if snapshot.problem:
        return "? ", YELLOW, f"{snapshot.problem.value}, not confirmed yet"
    if snapshot.dead_channel:
        return "? ", YELLOW, f"The {snapshot.dead_channel} channel is silent"
    return "", GREEN, "On air"


def tile_level(snapshot: StreamSnapshot | None) -> tuple[str, float]:
    """(what is written, how far the fader is up). An old level is never shown for a stream without audio."""
    if snapshot is None:
        return "", 0.0
    if snapshot.problem:
        return _PROBLEM_WORDS[snapshot.problem], 0.0
    lufs = round(snapshot.levels.short_term_lufs)       # smaller steps would only be painted more often
    return (str(lufs) if lufs > NO_SIGNAL_LUFS else "–"), bar_share(lufs)


class Tile(QPushButton):
    """The name, the level and a fader. A problem colours all of it, so that it is found among 124."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(_MIN_WIDTH, _MIN_HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.color, self.value, self.level = GRAY, "", 0.0
        self._name, self._chosen = "", False
        self._look = None

    def show_stream(self, stream: PresetStream, snapshot: StreamSnapshot | None, chosen: bool) -> None:
        sign, color, meaning = tile_look(snapshot)
        value, level = tile_level(snapshot)
        address = hide_secrets(stream.url)
        name = sign + (stream.name or address.partition("://")[2])
        look = (name, color, value, level, chosen, meaning, address)
        if look == self._look:
            return      # painting 124 tiles without need costs time
        self._look = look
        self._name, self.color, self.value, self.level, self._chosen = name, color, value, level, chosen
        self.setText(name.replace("&", "&&"))       # not painted, but read by screen readers
        loudness = f", {value} LUFS (short-term)" if snapshot and not snapshot.problem and level else ""
        self.setToolTip(f"{stream.name or address}\n{meaning}{loudness}")
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        good = self.color == GREEN
        ink = QColor(TEXT if self.color in (GREEN, GRAY) else "#000000")
        border, width = (ACCENT, 3) if self._chosen else (TEXT, 2) if self.underMouse() or self.hasFocus() \
            else (GRAY, 1)
        half = width / 2
        painter.setPen(QPen(QColor(border), width))
        painter.setBrush(QColor(BG_CARD2 if good else self.color))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(half, half, -half, -half), 4, 4)

        thick = max(3.0, min(10.0, self.height() * 0.14))
        track = QRectF(7, self.height() - thick - 4, self.width() - 14, thick)
        font = painter.font()
        font.setBold(True)
        font.setPixelSize(int(max(12, min(16, self.height() * 0.4))))
        painter.setFont(font)
        painter.setPen(ink)
        words = QRectF(track.left(), 1, track.width(), track.top() - 1)
        room = track.width()
        if self.value:
            painter.drawText(words, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, self.value)
            room -= painter.fontMetrics().horizontalAdvance(self.value) + 6
        font.setBold(not good)
        painter.setFont(font)
        painter.drawText(words, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                         painter.fontMetrics().elidedText(self._name, Qt.TextElideMode.ElideRight, int(room)))

        painter.setPen(Qt.PenStyle.NoPen)
        faint = QColor(ink)
        faint.setAlpha(50)
        painter.setBrush(faint)
        painter.drawRect(track)
        if self.level:
            painter.setBrush(QColor(GREEN) if good else ink)
            painter.drawRect(QRectF(track.left(), track.top(), track.width() * self.level, thick))
            painter.setBrush(ink)       # the knob
            painter.drawRect(QRectF(track.left() + (track.width() - 3) * self.level, track.top() - 2, 3,
                                    thick + 4))


class Overview(QWidget):
    """``make_card(stream_id)`` provides the details of a stream."""

    def __init__(self, make_card: Callable[[int], StreamCard], drop_card: Callable[[StreamCard], None],
                 parent=None):
        super().__init__(parent)
        self._make_card, self._drop_card = make_card, drop_card
        self.tiles: dict[int, Tile] = {}
        self.card: StreamCard | None = None     # of the chosen stream
        self._columns = 0
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area = QWidget()
        self._grid = QGridLayout(area)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(4)
        self._scroll.setWidget(area)
        layout.addWidget(self._scroll, 1)

    @property
    def chosen(self) -> int | None:
        return self.card.stream_id if self.card else None

    def set_streams(self, stream_ids: list[int]) -> None:
        """Call this before :meth:`refresh` if the list has changed."""
        if self.card and self.chosen not in stream_ids:
            self.choose(None)
        for gone in self.tiles.keys() - set(stream_ids):
            tile = self.tiles.pop(gone)
            tile.hide()         # it is deleted a moment later
            tile.deleteLater()
        for stream_id in stream_ids:
            if stream_id not in self.tiles:
                tile = Tile()
                tile.clicked.connect(lambda _, i=stream_id: self.choose(None if i == self.chosen else i))
                self.tiles[stream_id] = tile
        self.tiles = {i: self.tiles[i] for i in stream_ids}
        self._arrange(force=True)

    def choose(self, stream_id: int | None) -> None:
        if self.card:
            card, self.card = self.card, None
            self.layout().removeWidget(card)
            self._drop_card(card)
        if stream_id is not None:
            self.card = self._make_card(stream_id)
            self.card.setFixedHeight(_DETAIL_HEIGHT)
            self.card.show_as_details()
            # Here it looks like closing the details, so it must not end the monitoring of a stream
            self.card.remove_btn.setToolTip("Close the details")
            self.card.remove_requested.connect(lambda _: self.choose(None))
            self.layout().addWidget(self.card)
            self.card.show()

    def refresh(self, streams: dict[int, PresetStream],
                snapshot: Callable[[int], StreamSnapshot | None]) -> None:
        for stream_id, tile in self.tiles.items():
            if stream_id in streams:
                tile.show_stream(streams[stream_id], snapshot(stream_id), stream_id == self.chosen)
        if self.card:
            self.card.refresh_display()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._arrange()

    def _arrange(self, force: bool = False) -> None:
        """As many columns as make all tiles fit with a readable shape."""
        width, height = max(self.width(), 1), max(self.height(), 1)
        best = math.ceil(math.sqrt(len(self.tiles) * width / (height * _TILE_SHAPE)))
        columns = max(1, min(best, width // (_MIN_WIDTH + 4) or 1))
        if columns == self._columns and not force:
            return
        for column in range(max(self._columns, columns)):
            self._grid.setColumnStretch(column, 1 if column < columns else 0)
        self._columns = columns
        for n, tile in enumerate(self.tiles.values()):
            self._grid.addWidget(tile, n // columns, n % columns)
