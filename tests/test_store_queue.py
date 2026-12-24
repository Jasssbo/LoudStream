import threading

from fakes import wait_for

from loudstream_core.store_queue import StoreQueue


class Disk:
    """Storage whose operations fail for the keys in ``broken``."""

    def __init__(self):
        self.done, self.broken = [], set()

    def write(self, key, what):
        def work():
            if key in self.broken:
                raise OSError("database is locked")
            self.done.append(what)
        return key, work


def test_failed_work_is_kept_in_order_and_does_not_stop_other_streams():
    queue, disk = StoreQueue(), Disk()
    disk.broken = {"a"}
    for key, what in (("a", "a down"), ("b", "b down"), ("a", "a recovered")):
        queue.put(*disk.write(key, what))
    queue.process()
    assert disk.done == ["b down"] and "locked" in queue.problem
    disk.broken = set()
    queue.process()
    assert disk.done == ["b down", "a down", "a recovered"] and queue.problem == ""
    queue.process()
    assert len(disk.done) == 3


def test_thread_retries_by_itself():
    queue, disk = StoreQueue(retry_sec=0.02), Disk()
    disk.broken = {"a"}
    queue.start()
    try:
        queue.put(*disk.write("a", "a down"))
        assert wait_for(lambda: queue.problem, 3)
        disk.broken = set()
        assert wait_for(lambda: disk.done and not queue.problem, 3)
    finally:
        queue.stop()


def test_stop_finishes_waiting_work_but_does_not_wait_for_ever():
    queue, disk = StoreQueue(), Disk()
    queue.start()
    queue.put(*disk.write("a", "a down"))
    queue.stop()
    assert disk.done == ["a down"]

    release, queue = threading.Event(), StoreQueue()
    queue.start()
    queue.put("a", lambda: release.wait(10))
    queue.stop(timeout=0.05)     # returns although the work is stuck
    release.set()


def test_dead_thread_is_started_again_and_a_hanging_one_is_noticed(clock):
    queue, disk = StoreQueue(retry_sec=0.02, clock=clock), Disk()
    queue.keep_running()        # not started: nothing to do
    assert not queue.started
    queue.start()
    queue._stop.set()           # stands for an error that ended it
    queue._thread.join(3)
    queue._stop.clear()
    queue.put(*disk.write("a", "a down"))
    queue.keep_running()
    assert wait_for(lambda: disk.done, 3)

    release = threading.Event()
    entered = threading.Event()

    def stuck():
        entered.set()
        release.wait(10)
    queue.put("a", stuck)
    assert entered.wait(3) and not queue.hangs
    clock.now += 3600
    assert queue.hangs
    release.set()
    assert wait_for(lambda: not queue.hangs, 3)
    queue.stop()
