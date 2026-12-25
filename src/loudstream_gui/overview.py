"""All streams at a glance: a name on green, yellow or red. A click shows the details of one."""

import math
from collections.abc import Callable

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QGridLayout, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from loudstream_core.alerts import State
from loudstream_core.monitor import StreamSnapshot
from loudstream_core.presets import PresetStream
from loudstream_core.privacy import hide_secrets

from .stream_card import StreamCard
from .theme import ACCENT, BG_DARK, GRAY, GREEN, RED, TEXT, YELLOW

_TILE_SHAPE = 4.0       # width : height that looks best
_MIN_WIDTH, _MIN_HEIGHT = 110, 24
_DETAIL_HEIGHT = 260


def tile_look(snapshot: StreamSnapshot | None) -> tuple[str, str, str]:
    """(sign, background, meaning). The sign is for those who cannot tell the colours apart."""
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


class Tile(QPushButton):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(_MIN_WIDTH, _MIN_HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._name, self._look = "", None

    def show_stream(self, stream: PresetStream, snapshot: StreamSnapshot | None, chosen: bool) -> None:
        sign, color, meaning = tile_look(snapshot)
        address = hide_secrets(stream.url)
        look = (sign + (stream.name or address.partition("://")[2]), color, chosen)
        self.setToolTip(f"{stream.name or address}\n{meaning}")
        if look == self._look:
            return      # restyling is expensive
        self._look, self._name = look, look[0]
        ink = TEXT if color == GRAY else "#000000"
        border = f"3px solid {ACCENT}" if chosen else f"1px solid {BG_DARK}"
        self.setStyleSheet(
            f"QPushButton {{ background: {color}; color: {ink}; border: {border}; border-radius: 4px;"
            " padding: 0 6px; font-size: 13px; font-weight: bold; }"
            f"QPushButton:hover {{ background: {color}; border: 2px solid {TEXT}; }}")
        self._fit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        room = max(20, self.width() - 18)
        text = self.fontMetrics().elidedText(self._name, Qt.TextElideMode.ElideRight, room)
        self.setText(text.replace("&", "&&"))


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
            self.tiles.pop(gone).deleteLater()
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
