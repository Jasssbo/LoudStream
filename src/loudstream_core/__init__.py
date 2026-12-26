"""LoudStream monitoring core.

Nothing in this package may import Qt: the GUI is one optional front end of the
monitor, and a terminal-only front end must be able to run without it.
"""

import os

# OpenBLAS, inside NumPy, starts a thread for each core once a block of audio is large, e.g. at 88.2 kHz.
# They wait by turning in circles: one such stream kept almost three cores busy, for nothing.
# It reads this when NumPy is loaded, so it must be set before; the receiver processes inherit it.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

__version__ = "1.2.0"
