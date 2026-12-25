"""Keeps a receiver process on one processor core.

Its threads take turns anyway. Spread over several cores they mostly wake each other up: 124 streams
then need almost twice the processor time. If other programs leave that core too little time, the
process is released again.
"""

import logging
import os
import sys

log = logging.getLogger(__name__)

_LATE_SEC = 0.5
_LATE_TURNS = 5


def _allowed() -> list[int]:
    """The cores this process may use; empty if the system does not tell."""
    if sys.platform == "win32":
        import ctypes
        import ctypes.wintypes as wt
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wt.HANDLE
        mask, system = ctypes.c_size_t(), ctypes.c_size_t()
        kernel32.GetProcessAffinityMask.argtypes = [wt.HANDLE] + [ctypes.POINTER(ctypes.c_size_t)] * 2
        if not kernel32.GetProcessAffinityMask(kernel32.GetCurrentProcess(), ctypes.byref(mask),
                                               ctypes.byref(system)):
            raise ctypes.WinError(ctypes.get_last_error())
        return [i for i in range(64) if mask.value >> i & 1]
    return sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else []


def _use(cores: list[int]) -> None:
    if sys.platform == "win32":
        import ctypes
        import ctypes.wintypes as wt
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wt.HANDLE
        kernel32.SetProcessAffinityMask.argtypes = [wt.HANDLE, ctypes.c_size_t]
        if not kernel32.SetProcessAffinityMask(kernel32.GetCurrentProcess(), sum(1 << i for i in cores)):
            raise ctypes.WinError(ctypes.get_last_error())
        return
    for thread in os.listdir("/proc/self/task"):    # Linux sets it for each thread
        try:
            os.sched_setaffinity(int(thread), cores)
        except ProcessLookupError:
            pass        # it has just ended


class OneCore:
    def __init__(self, number: int, allowed=_allowed, use=_use):
        """``number``: of the process, so that each one gets another core."""
        self._use, self._late = use, 0
        self._all: list[int] = []
        try:
            cores = allowed()
            if len(cores) > 1:
                use([cores[-1 - number % len(cores)]])      # the first core is often the busiest
                self._all = cores
        except OSError as exc:
            log.info("Not kept on one core: %s", exc)

    def woke_up(self, late_sec: float) -> None:
        """Call this after every pause: how much longer than planned did it take?"""
        self._late = self._late + 1 if late_sec > _LATE_SEC else 0
        if self._all and self._late >= _LATE_TURNS:
            cores, self._all = self._all, []
            try:
                self._use(cores)
                log.warning("A processor core is busy with other programs: receiving on all cores")
            except OSError as exc:
                log.warning("Could not use the other cores: %s", exc)
