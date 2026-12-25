import os
import sys

import pytest

from loudstream_core.one_core import OneCore, _allowed


def test_each_process_gets_another_core():
    used = []
    for number in range(5):
        OneCore(number, lambda: [0, 1, 2, 3], used.append)
    assert used == [[3], [2], [1], [0], [3]]


def test_busy_core_is_left_for_good():
    used = []
    core = OneCore(0, lambda: [0, 1], used.append)
    for late in (1, 1, 1, 1, 0, 1, 1, 1, 1):    # short delays are normal
        core.woke_up(late)
    assert used == [[1]]
    for _ in range(20):
        core.woke_up(1)
    assert used == [[1], [0, 1]]


@pytest.mark.parametrize("cores", [[], [0]])
def test_without_a_choice_nothing_changes(cores):
    used = []
    core = OneCore(0, lambda: cores, used.append)
    for _ in range(20):
        core.woke_up(1)
    assert used == []


def test_refusal_of_the_system_is_no_failure():
    def refuse(cores): raise OSError("not allowed")
    OneCore(0, lambda: [0, 1], refuse).woke_up(1)


@pytest.mark.skipif(sys.platform != "win32" and not hasattr(os, "sched_getaffinity"), reason="not supported")
def test_real_system():
    import subprocess
    code = ("from loudstream_core.one_core import OneCore, _allowed\n"
            "import threading, time\n"
            "threading.Thread(target=time.sleep, args=(5,), daemon=True).start()\n"
            "before = _allowed(); core = OneCore(0)\n"
            "assert len(_allowed()) == 1\n"
            "[core.woke_up(1) for _ in range(5)]\n"
            "assert _allowed() == before\n")
    if len(_allowed()) < 2:
        pytest.skip("only one core")
    env = {**os.environ, "PYTHONPATH": os.path.join(os.path.dirname(__file__), "..", "src")}
    subprocess.run([sys.executable, "-c", code], check=True, env=env)
