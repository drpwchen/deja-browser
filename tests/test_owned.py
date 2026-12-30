"""deja_browser.owned: what a test run starts is gone after the run, however it ends; and launch() takes its
own browser with it when CDP never comes up. No real browser: the "browser" is a sleeping python that names a
profile the way a browser does, started by a child process (conftest refuses it from pytest itself)."""
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

import pytest

from deja_browser import browser as B

SRC = str(Path(B.__file__).resolve().parents[1])

# The owner: guard the root, then start the "browser" the way a CLI call does it: through a process that
# exits right away, so no parent chain leads from the owner to it (a tree kill would miss it).
OWNER = r"""
import os, subprocess, sys, time
ending, root = sys.argv[1:3]
from deja_browser import owned
owned.own_browsers(root)
fake = [sys.executable, "-c", "import time; time.sleep(120)", "--user-data" + "-dir=" + os.path.join(root, "profile")]     # split: conftest reads the args
starter = "import subprocess, sys; print(subprocess.Popen(sys.argv[1:], stdout=-3, stderr=-3).pid)"
print(subprocess.check_output([sys.executable, "-c", starter, *fake], text=True).strip(), flush=True)
sys.stdin.readline()
if ending == "fail":
    raise RuntimeError("a test failed")
if ending in ("timeout", "kill"):
    time.sleep(120)
"""


def alive(pid):
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
        return str(pid) in out.split()
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout
    return not out.strip().startswith("Z")


def gone(pid, wait=15):
    end = time.monotonic() + wait
    while alive(pid) and time.monotonic() < end:
        time.sleep(0.1)
    return not alive(pid)


@pytest.mark.parametrize("ending", ["normal", "fail", "timeout", "kill"])
def test_the_browser_ends_with_its_owner(ending):
    with tempfile.TemporaryDirectory() as root:
        env = dict(os.environ, PYTHONPATH=SRC, COLUMNS="80")      # ps cuts its lines to this unless told not to
        owner = subprocess.Popen([sys.executable, "-c", OWNER, ending, root], env=env, stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                 start_new_session=os.name != "nt")
        pid = None
        try:
            pid = int(owner.stdout.readline())
            assert alive(pid)
            if ending in ("normal", "fail"):
                owner.stdin.write("go\n")
                owner.stdin.flush()
            elif ending == "timeout":
                with pytest.raises(subprocess.TimeoutExpired):
                    owner.wait(timeout=0.5)
                owner.kill()
            elif os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(owner.pid), "/T", "/F"], capture_output=True)
            else:
                os.killpg(owner.pid, signal.SIGKILL)
            code = owner.wait(timeout=30)
            assert (code == 0) == (ending == "normal"), code      # the guard does not change the exit code
            assert gone(pid), f"left running after ending {ending!r}"
        finally:
            owner.kill()
            owner.communicate()
            if pid and alive(pid):
                os.kill(pid, signal.SIGTERM)


def test_a_process_the_owner_did_not_start_stays():
    with tempfile.TemporaryDirectory() as root:
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        try:
            subprocess.run([sys.executable, "-c",
                            "import sys; from deja_browser import owned; owned.own_browsers(sys.argv[1])", root],
                           env=dict(os.environ, PYTHONPATH=SRC), check=True, timeout=30)
            time.sleep(1)
            assert other.poll() is None
        finally:
            other.kill()
            other.wait()


@pytest.mark.parametrize("exited", [False, True])
def test_launch_that_never_answers_takes_its_browser_with_it(exited, tmp_path):
    proc = mock.Mock(pid=4321)
    proc.poll.return_value = 0 if exited else None       # exited: handed over to a browser already running
    clock = iter(range(0, 1000, 5))
    with mock.patch.object(B, "PROFILE", tmp_path), mock.patch.object(B, "EDGE", sys.executable), \
            mock.patch.object(B, "version", return_value=None), mock.patch.object(B, "listener_pid", return_value=None), \
            mock.patch.object(B.subprocess, "Popen", return_value=proc), \
            mock.patch.object(B, "_kill_tree") as kill, \
            mock.patch.object(B.time, "time", lambda: next(clock)), mock.patch.object(B.time, "sleep"):
        with pytest.raises(B.WbError):
            B.launch()
    assert kill.call_args_list == ([] if exited else [mock.call(4321)])
