"""Measure tuning trials in processes of their own, several at once on this machine.

The study (``tune.Campaign``) decides which trial runs and what its result means. A worker measures one trial
and ends. It gets the trial on its standard input and answers on its standard output, one JSON object a line:

    {"settled": supplies, "complete": ...}   later trials can start (``tune_trial.measure``)
    {"row": {...}, "supplies": ...}          the measured trial, or one that failed by itself
    {"cancelled": reason}                    stopped by the study
    {"error": [type, text]}                  an error that ends the study, such as a missing tool

A worker that ends without an answer is lost. Whatever it left running is stopped before anyone uses its
folder again. The study says ``cancel`` on the same input. When that input closes the study itself is gone, and
the worker stops its tools and ends. Until then it holds a copy of the study's lock, so a new study cannot
start in the same directory while an old worker still writes there.
"""
from __future__ import annotations

import contextlib
from dataclasses import asdict
import json
import os
from pathlib import Path
import queue
import signal
import subprocess
import sys
import threading
import time

from . import tune_trial
from .config import Config
from .scheduler import StepCancelled, StepFailed
from .tools.openroad.session import DockerRunner

# The worker must run this SiPath, also when another is installed. Its folder is on the path only for that
# import: next to it may be packages that hide modules of the standard library.
START = ("import sys; sys.path.insert(0, sys.argv.pop(1)); import sipath; del sys.path[0]; "
         "from sipath.tune_workers import main; sys.exit(main())")
GRACE = 60  # seconds a cancelled worker gets to stop its tools, and the tools of a lost one to end


def _free(workdir, timeout):
    """Wait until nothing holds the lock of a run's folder. A native tool of a killed run can (``process.run``)."""
    import fcntl
    end = time.monotonic() + timeout
    try:
        with open(os.path.join(workdir, ".sipath.lock"), "a") as f:
            while time.monotonic() < end:
                try:
                    return fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    time.sleep(0.2)
    except OSError:  # no such folder, or not ours: opening the run says so
        pass


class Pool:
    """Workers on this machine. ``next`` returns their answers in the order they come, with the key given to
    ``start``, and ``{"exit": code}`` once a worker has ended and its folder is free."""

    def __init__(self, keep=()):
        self.keep = tuple(keep)  # file descriptors that stay open in the workers: the study's lock
        self.answers = queue.Queue()
        self.live = {}  # key -> (process, the trial's folder)

    def command(self):
        return [sys.executable, "-c", START, str(Path(__file__).resolve().parents[1])]

    def start(self, key, trial, config):
        values = config.to_dict()
        values.update(dict.fromkeys(config._default_roles))  # images left to the default: the same choice again
        # Its own session: Ctrl-C reaches the study, which then tells its workers.
        p = subprocess.Popen(self.command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True,
                             pass_fds=self.keep)
        self.live[key] = p, trial.workdir
        self._say(p, json.dumps(dict(trial=asdict(trial), config=values)))
        threading.Thread(target=self._listen, args=(key, p, trial.workdir), daemon=True).start()

    @staticmethod
    def _say(p, text):
        try:
            p.stdin.write(text.encode() + b"\n")
            p.stdin.flush()
        except (OSError, ValueError):  # it has ended
            pass

    def _listen(self, key, p, workdir):
        with p.stdout:
            for line in p.stdout:
                try:
                    answer = json.loads(line)
                except ValueError:  # it was killed while it wrote
                    continue
                self.answers.put((key, answer))
        code = p.wait()
        with contextlib.suppress(OSError):  # an unread message
            p.stdin.close()
        self._clear(p, workdir)
        self.live.pop(key, None)
        self.answers.put((key, {"exit": code}))

    @staticmethod
    def _clear(p, workdir):
        """End what a worker left running in ``workdir``. One that was not killed can leave a container too: a step
        that ran out of time ends before its container does."""
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        DockerRunner.stop_left(workdir)
        _free(workdir, GRACE)

    def next(self):
        return self.answers.get()

    def cancel(self):
        """Tell every worker to stop, from any thread. ``next`` returns ``(None, {})`` once."""
        for p, _ in list(self.live.values()):
            self._say(p, "cancel")
        self.answers.put((None, {}))

    def stop(self):
        """Return when no worker is left. A second Ctrl-C does not wait for them to stop their tools."""
        self.cancel()
        end = time.monotonic() + GRACE
        try:
            while self.live and time.monotonic() < end:
                time.sleep(0.05)
        except KeyboardInterrupt:
            pass
        for p, _ in list(self.live.values()):
            p.kill()  # _listen does the rest
        while self.live:
            time.sleep(0.05)


def work(trial, config, opened, answer):
    """Measure ``trial`` and ``answer`` with the result."""
    try:
        tune_trial.measure(trial, config=config, opened=opened,
                           settled=lambda: answer(settled=trial.supplies, complete=trial.complete))
        answer(row=trial.row, supplies=trial.supplies)
    except StepCancelled as exc:
        answer(cancelled=str(exc))
    except StepFailed as exc:
        answer(row=tune_trial.failed(trial.row, exc), supplies=trial.supplies)
    except Exception as exc:  # noqa: BLE001 - the study reports it
        answer(error=[type(exc).__name__, str(exc)])


def main():
    # Tools and plugins must not read the study's messages or write between the answers.
    control, out = os.dup(0), os.fdopen(os.dup(1), "w", buffering=1)
    os.dup2(os.open(os.devnull, os.O_RDONLY), 0)
    os.dup2(2, 1)
    said = b""
    while b"\n" not in said:
        said += (data := os.read(control, 1 << 16))
        if not data:
            return 1
    unit, _, said = said.partition(b"\n")
    unit = json.loads(unit)
    trial, config = tune_trial.Trial(**unit["trial"]), Config(**unit["config"])
    stopped, killed, flows, stopping = threading.Event(), threading.Event(), [], threading.Lock()

    def stop():
        with stopping:
            stopped.set()
            for flow in flows:
                flow.cancel()

    def listen(said):
        while b"cancel\n" not in said:
            data = os.read(control, 64)
            if not data:
                break
            said += data
        stop()

    def signalled(*_):  # someone ends this worker, not the study: stop the tools and be counted as lost
        killed.set()
        threading.Thread(target=stop).start()

    def answer(**what):
        if "cancelled" in what and killed.is_set():
            return
        try:
            print(json.dumps(what, allow_nan=False), file=out)
        except OSError:  # the study is gone: say the rest to nobody
            os.dup2(os.open(os.devnull, os.O_WRONLY), out.fileno())

    def opened(flow):
        flows.append(flow)
        if stopped.is_set():
            raise StepCancelled("tuning cancelled")

    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, signalled)
    threading.Thread(target=listen, args=(said,), daemon=True).start()
    work(trial, config, opened, answer)
    with stopping:  # a step ends before its container does: leave when that is stopped too
        return 0
