"""Browsers a test run starts die with it, however it ends.

own_browsers(root) is called by a test / bench process BEFORE it starts anything, with the temp dir its
browser profiles live in. `finally` and atexit are not enough: neither runs when the process is force-killed,
and browser.launch() starts its browser detached on purpose.

  Windows  this process joins a job object that kills its members when the last handle closes. Only this
           process holds the handle and the OS closes it on any exit, so every process started from here on
           (browser, driver, daemon, their children) ends with it. Nothing else is in the job.
  POSIX    a watcher process in its own session waits for end-of-file on a pipe from this process, then
           ends the processes whose --user-data-dir is under `root`.

Not for the agent browser: that one is meant to stay up. Standard library only (also run as a script)."""
import os
import signal
import subprocess
import sys
import time

_held = []      # the job handle / the watcher: closing either is what ends the browsers


def own_browsers(root):
    root = os.path.abspath(str(root))
    if os.name == "nt":
        if not _held:
            _held.append(_kill_on_close_job())
        return
    _held.append(subprocess.Popen([sys.executable, os.path.abspath(__file__), root], stdin=subprocess.PIPE,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))


# ---------- Windows ----------

def _kill_on_close_job():
    import ctypes
    from ctypes import wintypes as w

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", w.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", w.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", w.DWORD), ("SchedulingClass", w.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", ctypes.c_uint64 * 6),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = w.HANDLE
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, w.LPCWSTR]
    k.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
    k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    k.GetCurrentProcess.restype = w.HANDLE
    job = k.CreateJobObjectW(None, None)           # no security attributes: children do not inherit the handle
    info = Extended()
    info.BasicLimitInformation.LimitFlags = 0x2000     # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not (job and k.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
            and k.AssignProcessToJobObject(job, k.GetCurrentProcess())):
        raise ctypes.WinError(ctypes.get_last_error())
    return job


# ---------- POSIX watcher ----------

def _under(root):
    out = subprocess.run(["ps", "-ww", "-eo", "pid=,command="], capture_output=True, text=True).stdout
    flag = "--user-data-dir=" + root
    pids = []
    for line in out.splitlines():
        pid, _, cmd = line.strip().partition(" ")
        after = cmd.partition(flag)[2] if flag in cmd else None
        if after is not None and after[:1] in ("", "/", " ") and int(pid) != os.getpid():
            pids.append(int(pid))
    return pids


def _watch(root):
    try:
        os.setsid()                     # a kill aimed at the owner's process group must not take us too
    except OSError:
        pass
    sys.stdin.buffer.read()             # returns when the owner is gone
    for sig, wait in ((signal.SIGTERM, 5), (signal.SIGKILL, 5)):
        for pid in _under(root):
            try:
                os.kill(pid, sig)
            except OSError:
                pass
        end = time.monotonic() + wait
        while _under(root) and time.monotonic() < end:
            time.sleep(0.2)


if __name__ == "__main__":
    _watch(os.path.abspath(sys.argv[1]))
