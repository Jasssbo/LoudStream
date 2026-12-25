"""Records memory, threads and handles of LoudStream, to find slow leaks in weeks of operation.

``logs/usage.csv`` gets one row every ten minutes. It holds numbers only, no names or addresses.
To judge such a file: ``python -m loudstream_core.usage usage.csv`` (in ``src/``).
"""

import csv
import logging
import os
import statistics
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import astuple, dataclass, fields
from pathlib import Path

log = logging.getLogger(__name__)

EVERY_SEC = 600
_MAX_BYTES = 1_000_000      # about three months
_GAP_MIN = 25
_WARM_UP_MIN = 60
_ENOUGH_MIN = 24 * 60
# Growth that counts as a leak: more than 10 %, and more than this
_TOLERATED = {"memory_mb": 20, "threads": 5, "handles": 50}


@dataclass(frozen=True)
class Usage:
    memory_mb: int
    threads: int
    handles: int


@dataclass(frozen=True)
class Row:
    time: str
    pid: int
    uptime_min: int
    memory_mb: int
    threads: int
    handles: int
    cpu_percent: int        # of one core, since the previous row
    streams: int
    streams_ok: int
    mails_waiting: int
    email_ok: int


def measure() -> Usage:
    memory, handles = _windows() if sys.platform == "win32" else _linux()
    return Usage(round(memory / 1e6), threading.active_count(), handles)


def _linux() -> tuple[int, int]:
    resident = int(Path("/proc/self/statm").read_text().split()[1])
    return resident * os.sysconf("SC_PAGE_SIZE"), len(os.listdir("/proc/self/fd"))


def _windows() -> tuple[int, int]:
    import ctypes
    import ctypes.wintypes as wt

    class Counters(ctypes.Structure):       # PROCESS_MEMORY_COUNTERS_EX
        _fields_ = [("cb", wt.DWORD), ("PageFaultCount", wt.DWORD)] + [
            (name, ctypes.c_size_t) for name in (
                "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
                "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage",
                "PeakPagefileUsage", "PrivateUsage")]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wt.HANDLE
    kernel32.K32GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.POINTER(Counters), wt.DWORD]
    kernel32.GetProcessHandleCount.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
    process, counters, handles = kernel32.GetCurrentProcess(), Counters(), wt.DWORD()
    counters.cb = ctypes.sizeof(Counters)
    if not (kernel32.K32GetProcessMemoryInfo(process, ctypes.byref(counters), counters.cb)
            and kernel32.GetProcessHandleCount(process, ctypes.byref(handles))):
        raise ctypes.WinError(ctypes.get_last_error())
    return counters.PrivateUsage, handles.value


class UsageLog:
    def __init__(self, path: Path, clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time,
                 children: Callable[[], tuple[Usage, float]] = lambda: (Usage(0, 0, 0), 0.0)):
        self.path = Path(path)
        self._clock, self._wall = clock, wall
        self._began = self._last = clock()
        self._children = children       # their memory etc. and processor seconds
        self._cpu = time.process_time()

    def write(self, streams: int, streams_ok: int, mails_waiting: int, email_ok: bool) -> None:
        """Never raises: nothing may depend on these numbers. May wait for the disk."""
        try:
            children, children_cpu = self._children()
            now, cpu = self._clock(), time.process_time() + children_cpu
            busy = 100 * max(cpu - self._cpu, 0.0) / max(now - self._last, 1.0)
            self._last, self._cpu = now, cpu
            own = measure()
            used = Usage(own.memory_mb + children.memory_mb, own.threads + children.threads,
                         own.handles + children.handles)
            self._append(Row(
                time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self._wall())), os.getpid(),
                int((now - self._began) / 60), used.memory_mb, used.threads, used.handles, round(busy),
                streams, streams_ok, mails_waiting, int(email_ok)))
        except OSError as exc:
            log.warning("Could not record the memory use: %s", exc)

    def _append(self, row: Row) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists() and self.path.stat().st_size > _MAX_BYTES:
            os.replace(self.path, self.path.with_suffix(".old.csv"))
        with open(self.path, "a", encoding="utf-8", newline="") as f:
            writer = csv.writer(f, delimiter=";")
            if f.tell() == 0:
                f.write("sep=;\r\n")
                writer.writerow(x.name for x in fields(Row))
            writer.writerow(astuple(row))


def read_rows(path: Path) -> tuple[list[Row], int]:
    """The rows, and how many could not be read."""
    rows, damaged = [], 0
    with open(path, encoding="utf-8", errors="replace", newline="") as f:
        for cells in csv.reader(f, delimiter=";"):
            if not cells or cells[0] in ("sep=", "time"):
                continue
            try:
                rows.append(Row(cells[0], *map(int, cells[1:])))
            except (ValueError, TypeError):
                damaged += 1
    return rows, damaged


def summarise(rows: list[Row]) -> tuple[str, bool]:
    """A text for people, and whether nothing suspicious was found."""
    runs: list[list[Row]] = []
    for row in rows:
        if not runs or row.pid != runs[-1][-1].pid or row.uptime_min < runs[-1][-1].uptime_min:
            runs.append([])
        runs[-1].append(row)
    problems = []
    if len(runs) > 1:
        problems.append(f"{len(runs) - 1} restart(s): " + ", ".join(run[0].time for run in runs[1:]))
    for run in runs:
        for a, b in zip(run, run[1:], strict=False):
            if b.uptime_min - a.uptime_min > _GAP_MIN:
                problems.append(f"no rows for {b.uptime_min - a.uptime_min} min after {a.time}: "
                                "LoudStream did not react, or the PC was asleep")

    longest = max(runs, key=lambda run: run[-1].uptime_min - run[0].uptime_min, default=[])
    lasted = longest[-1].uptime_min - longest[0].uptime_min if longest else 0
    lines = [f"{len(rows)} rows, longest run without a restart: {lasted / 60:.0f} h"]
    if lasted < _ENOUGH_MIN:
        problems.append("too short to judge: at least 24 h without a restart are needed")
    else:
        # Compare only times with the same number of streams: more streams need more memory
        usual = Counter(row.streams for row in longest).most_common(1)[0][0]
        steady = [r for r in longest if r.streams == usual and r.uptime_min >= _WARM_UP_MIN]
        part = max(1, len(steady) // 4)
        lines.append(f"With {usual} stream(s), first and last quarter:")
        for name, tolerated in _TOLERATED.items():
            first, last = (statistics.median(getattr(r, name) for r in x)
                           for x in (steady[:part], steady[-part:]))
            lines.append(f"  {name}: {first:.0f} -> {last:.0f}")
            if last - first > max(tolerated, first * 0.1):
                problems.append(f"{name} keeps growing: possible leak")
        lines.append(f"  cpu_percent: {statistics.median(r.cpu_percent for r in steady):.0f}")
    lines += [f"CHECK: {p}" for p in problems] or ["OK: nothing suspicious"]
    return "\n".join(lines), not problems


def main(arguments: list[str]) -> int:
    if len(arguments) != 1:
        print("Usage: python -m loudstream_core.usage usage.csv")
        return 2
    rows, damaged = read_rows(Path(arguments[0]))
    text, ok = summarise(rows)
    print(text + (f"\n{damaged} damaged row(s) ignored" if damaged else ""))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
