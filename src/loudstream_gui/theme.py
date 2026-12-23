"""Colours shared by all widgets."""

from loudstream_core.standards import Zone

BG_DARK   = "#0d0f14"
BG_CARD   = "#13161e"
BG_CARD2  = "#1a1d26"
ACCENT    = "#00e5ff"
ACCENT2   = "#7b2fff"
GREEN     = "#00ff88"
YELLOW    = "#ffcc00"
RED       = "#ff3355"
GRAY      = "#3a3f52"
GRAY2     = "#5a6080"
TEXT      = "#e0e4f0"
TEXT_DIM  = "#7a80a0"
CLOSE_BTN = "#ffffff"
CHANNEL_L = ACCENT
CHANNEL_R = "#ff40ff"

ZONE_COLORS = {Zone.NO_SIGNAL: TEXT_DIM, Zone.GOOD: GREEN, Zone.WARNING: YELLOW, Zone.BAD: RED}
