"""The monitoring of LoudStream: receives the streams, sends the emails, and serves the windows.

Runs with any number of windows, or none, e.g. on a PC without a screen. A window starts it if it
does not run yet. See "Without a window" in docs/GUIDE.md.

    LoudStreamHeadless [--preset NAME_OR_FILE]
    LoudStreamHeadless --stop
"""

import argparse
import logging
import multiprocessing
import os
import signal
import sys
import threading
import time
from pathlib import Path

from loudstream_core.heartbeat import Heartbeat, login_session, read_beat
from loudstream_core.launch import has_session
from loudstream_core.monitor import Monitor
from loudstream_core.notifier import Notifier, smtp_config, split_recipients
from loudstream_core.presets import PresetReport, PresetStream, find_preset, load_preset, save_preset
from loudstream_core.service import Service
from loudstream_core.settings import SESSION_FILE, Settings, SettingsStore, user_data_dir
from loudstream_core.startup import create_monitor, hold_mutex, open_alert_store, setup_logging
from loudstream_core.store import AlertStore, NewMail, stream_key
from loudstream_core.usage import EVERY_SEC, UsageLog

log = logging.getLogger("loudstream")

LOOK_SEC = 0.5
_STOPPED_SEC = 60.0         # monitoring does not come back by itself: end, to be started again
_LAST_MAIL_SEC = 20.0
_UNUSED_SEC = 60.0          # without streams and windows, if it was started by a window


class Ownership:
    """Only one LoudStream shall monitor: whoever wrote the heartbeat last goes on."""

    def __init__(self, data_dir: Path, heartbeat: Heartbeat):
        self._data_dir, self._heartbeat = data_dir, heartbeat

    def lost(self) -> str:
        """The reason to end, or empty."""
        if not self._heartbeat.written:     # what is in the file is older than this process
            return ""
        beat = read_beat(self._data_dir)
        if beat is None or not beat.pid:
            return ""
        if beat.closed:
            return "it was stopped by the user"
        return "" if beat.pid == os.getpid() else "another LoudStream has taken over"


def read_streams(data_dir: Path, preset: str | None, or_default: bool = False) -> tuple[PresetReport, str]:
    """The streams, and the name of their preset. The list of the last session is no preset."""
    folder, problems = data_dir / "presets", []
    path = find_preset(folder, preset or "default")
    if path is None and preset and or_default:
        problems.append(f"Preset '{preset}' was not found; the default was loaded.")
        path = find_preset(folder, "default")
    if path is None:
        if not or_default:
            problems.append(f"Preset '{preset or 'default'}' was not found")
        return PresetReport(problems=problems), ""
    try:
        report = load_preset(path)
    except (OSError, ValueError) as exc:
        return PresetReport(problems=[*problems, f"Preset '{path.name}' could not be read: {exc}"]), ""
    report.problems[:0] = problems
    return report, path.stem if path.parent == folder else ""


def tell_problems(problems: list[str], settings: Settings, store: AlertStore) -> None:
    """Nobody sees a window that names them. Not at every start: after a crash there can be many."""
    for problem in problems:
        log.error("%s", problem)
    recipients = ", ".join(split_recipients(settings.global_alert_email)[0])
    if problems and recipients and settings.smtp_enabled and settings.silence_alerts_enabled:
        try:
            text = "\n".join(f"- {p}" for p in problems)
            store.report_problem(stream_key(text), "info", settings.alert_cooldown_mins * 60.0, NewMail(
                "LoudStream", recipients, "[LoudStream] Problems at the start without a window",
                f"LoudStream was started, but:\n\n{text}\n"))
        except Exception:
            log.exception("Could not send the problems by email")


def send_waiting(settings: Settings, store: AlertStore) -> None:
    """Before an end without monitoring: nobody else would send it."""
    notifier = Notifier(store, smtp_config(settings))
    notifier.start()
    end = time.monotonic() + _LAST_MAIL_SEC
    while settings.smtp_enabled and store.pending() and time.monotonic() < end:
        time.sleep(0.2)
    notifier.stop()


class Session:
    """Remembers the streams for a restart. The list is empty only if the user has removed all of them."""

    def __init__(self, path: Path):
        self._path = path
        self._saved: list[PresetStream] = []
        self._failed = False

    def save(self, streams: list[PresetStream]) -> None:
        if streams == self._saved:      # also if there never were any, e.g. in an unreadable preset
            return
        try:
            save_preset(self._path, streams)
            self._saved, self._failed = streams, False
        except OSError as exc:
            if not self._failed:
                log.error("Could not remember the streams: %s", exc)
            self._failed = True


def watch(monitor: Monitor, service: Service, owner: Ownership, session: Session, usage: UsageLog,
          stop: threading.Event, for_window: bool) -> int:
    """Until the end. Returns the exit code."""
    shown = ""
    fine_at = needed_at = time.monotonic()
    record_at = 0.0
    while not service.stopped_by_user.is_set() and not stop.wait(LOOK_SEC):
        if reason := owner.lost():
            log.info("Ending: %s", reason)
            return 0
        service.keep_running()
        streams = service.streams
        session.save(list(streams.values()))
        now, health = time.monotonic(), monitor.health
        if health.error != shown:
            shown = health.error
            log.warning("Alert emails: %s", shown or "working again")
        if monitor.is_running:
            fine_at = now
        elif now - fine_at > _STOPPED_SEC:
            log.critical("Monitoring has stopped; ending, to be started again")
            return 1
        if streams or service.windows or not for_window:
            needed_at = now
        elif now - needed_at > _UNUSED_SEC:
            log.info("Ending: no streams and no window")
            return 0
        if now >= record_at:
            record_at = now + EVERY_SEC
            snapshots = [monitor.snapshot(i) for i in streams]
            usage.write(len(streams), sum(s is not None and s.problem is None for s in snapshots),
                        health.pending, not health.error)
    return 0


def run(data_dir: Path, preset: str | None, for_window: bool) -> int:
    setup_logging(data_dir)
    hold_mutex()
    settings_store = SettingsStore(data_dir / "settings.json")
    settings = settings_store.load(repair=False)
    if not settings_store.usable and not for_window:
        log.critical("Without settings nobody would get an email. Correct %s, or open LoudStream once",
                     settings_store.path)
        return 1
    problems = [] if for_window else settings_store.warnings    # the window reads the same file
    store = open_alert_store(data_dir, problems)
    report, preset_name = read_streams(data_dir, preset, or_default=for_window)
    problems += report.problems
    if not (settings.smtp_enabled and settings.silence_alerts_enabled):
        log.warning("Alert emails are OFF in the settings: problems are only written to this log")
    if not for_window:
        tell_problems(problems, settings, store)
        if not report.streams and not (preset == str(data_dir / SESSION_FILE) and has_session(data_dir)):
            log.critical("There is nothing to monitor. Put the streams in %s",
                         data_dir / "presets" / "Default.csv")
            send_waiting(settings, store)
            return 2

    monitor, pool = create_monitor(settings, store)
    stop = threading.Event()
    by_user = []

    def end(number, _frame):
        by_user.append(number == signal.SIGINT)
        stop.set()
    signal.signal(signal.SIGINT, end)
    signal.signal(signal.SIGTERM, end)

    monitor.start()
    service = Service(monitor, settings, problems if for_window else [])
    service.add(report.streams, preset_name)
    session = Session(data_dir / SESSION_FILE)
    session.save(report.streams)
    heartbeat = Heartbeat(data_dir, lambda: monitor.is_running, login_session())
    heartbeat.start()
    service.open(data_dir)
    log.info("Monitoring %d stream(s)", len(report.streams))
    usage = UsageLog(data_dir / "logs" / "usage.csv", children=pool.used)
    code = watch(monitor, service, Ownership(data_dir, heartbeat), session, usage, stop, for_window)
    heartbeat.stop(closed_by_user=any(by_user) or service.stopped_by_user.is_set())
    service.close()
    if code == 0:
        monitor.stop()
    return code


def main() -> int:
    parser = argparse.ArgumentParser(prog="LoudStreamHeadless", description="The monitoring of LoudStream")
    parser.add_argument("-p", "--preset", help="name of a preset or path of a CSV file (default: 'default')")
    parser.add_argument("--stop", action="store_true", help="end the monitoring that is running")
    parser.add_argument("--for-window", action="store_true",
                        help="started by a window: it tells the problems, and may add the first stream")
    arguments = parser.parse_args()
    data_dir = user_data_dir()
    if arguments.stop:
        Heartbeat(data_dir, lambda: True, login_session()).stop(closed_by_user=True)
        return 0
    return run(data_dir, arguments.preset, arguments.for_window)


if __name__ == "__main__":
    multiprocessing.freeze_support()
    result = main()
    logging.shutdown()
    if result == 1:
        os._exit(1)     # a hanging thread must not prevent the end
    sys.exit(result)
