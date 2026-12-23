"""Windows only: tie child processes to the program, and notice when the screen is unlocked."""

import ctypes
import logging
import platform
import subprocess

from PyQt6.QtCore import QAbstractNativeEventFilter

log = logging.getLogger(__name__)

IS_WINDOWS = platform.system() == "Windows"

# ffplay processes are assigned to a Job Object, so that they appear as children of
# LoudStream.exe and Windows ends them if the program crashes
_win_job = None

if IS_WINDOWS:
    try:
        import ctypes.wintypes as _wt

        _KERNEL32 = ctypes.windll.kernel32

        # Win32 Constants
        _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
        _JobObjectExtendedLimitInformation   = 9

        class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit",     ctypes.c_int64),
                ("LimitFlags",             _wt.DWORD),
                ("MinimumWorkingSetSize",   ctypes.c_size_t),
                ("MaximumWorkingSetSize",   ctypes.c_size_t),
                ("ActiveProcessLimit",      _wt.DWORD),
                ("Affinity",               ctypes.c_size_t),
                ("PriorityClass",          _wt.DWORD),
                ("SchedulingClass",        _wt.DWORD),
            ]

        class _IO_COUNTERS(ctypes.Structure):
            _fields_ = [(f, ctypes.c_uint64) for f in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo",                _IO_COUNTERS),
                ("ProcessMemoryLimit",    ctypes.c_size_t),
                ("JobMemoryLimit",        ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed",     ctypes.c_size_t),
            ]

        _job_handle = _KERNEL32.CreateJobObjectW(None, None)
        if _job_handle:
            _info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            _info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            _KERNEL32.SetInformationJobObject(
                _job_handle,
                _JobObjectExtendedLimitInformation,
                ctypes.byref(_info),
                ctypes.sizeof(_info)
            )
            _win_job = _job_handle

    except Exception as _e:
        log.warning("Windows Job Object not available: %s", _e)
        _win_job = None


def assign_to_job(proc: subprocess.Popen) -> None:
    """Assign a child process to the App's Job Object (Windows only)."""
    if not IS_WINDOWS or _win_job is None:
        return
    try:
        ph = ctypes.windll.kernel32.OpenProcess(0x1F0FFF, False, proc.pid)
        if ph:
            ctypes.windll.kernel32.AssignProcessToJobObject(_win_job, ph)
            ctypes.windll.kernel32.CloseHandle(ph)
    except Exception:
        pass


# ── Session unlock ──────────────────────────────────────────────────────────
WM_WTSSESSION_CHANGE, WTS_SESSION_UNLOCK, WTS_SESSION_LOCK = 0x02B1, 0x8, 0x7
NOTIFY_FOR_THIS_SESSION = 0


class SessionNotificationFilter(QAbstractNativeEventFilter):
    def __init__(self, callback):
        super().__init__()
        self._callback = callback

    def nativeEventFilter(self, eventType, message):
        if eventType == b'windows_generic_MSG':
            try:
                msg_ptr = int(message)
                msg_id = ctypes.c_uint.from_address(msg_ptr + ctypes.sizeof(ctypes.c_void_p)).value
                if msg_id == WM_WTSSESSION_CHANGE:
                    wparam_offset = 2 * ctypes.sizeof(ctypes.c_void_p)
                    wparam = ctypes.c_size_t.from_address(msg_ptr + wparam_offset).value
                    if wparam == WTS_SESSION_UNLOCK and self._callback:
                        self._callback()
            except Exception:
                pass
        return False, 0
