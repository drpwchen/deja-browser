# -*- coding: utf-8 -*-
"""Which of the browser's tabs do not answer? Asked without a Playwright driver, because one stuck tab makes
every driver's connect hang (it attaches to all tabs at once). Stdlib only: the tab list over HTTP, then one
short-lived websocket per tab with `Runtime.evaluate 1+1`, all at the same time, each under one deadline.
Read-only except close()."""
import base64
import json
import os
import socket
import struct
import threading
import time
import urllib.parse
import urllib.request

TYPES = ("page", "iframe", "worker")     # what a driver attaches to and waits for
MAX_REPLY = 1 << 20


def targets(endpoint, timeout=2):
    """[{id, type, url, ws}] from /json/list, or None when it can't be read."""
    try:
        with urllib.request.urlopen(endpoint + "/json/list", timeout=timeout) as r:
            return [{"id": t.get("id"), "type": t.get("type"), "url": t.get("url") or "",
                     "ws": t.get("webSocketDebuggerUrl")} for t in json.load(r)]
    except Exception:
        return None


def close(endpoint, tid, timeout=5):
    """Ask the browser to close a tab over HTTP. -> True if it accepted."""
    try:
        with urllib.request.urlopen(f"{endpoint}/json/close/{urllib.parse.quote(str(tid))}", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def _read(s, n, end):
    out = b""
    while len(out) < n:
        s.settimeout(max(0.01, end - time.monotonic()))
        chunk = s.recv(n - len(out))
        if not chunk or time.monotonic() > end:
            raise OSError("closed or out of time")
        out += chunk
    return out


def _frame(payload):
    """A masked client text frame (RFC 6455; payload under 126 bytes)."""
    mask = os.urandom(4)
    return bytes([0x81, 0x80 | len(payload)]) + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))


def answers(ws_url, timeout):
    """Does the target evaluate 1+1 within `timeout` seconds?"""
    end = time.monotonic() + timeout
    u = urllib.parse.urlsplit(ws_url)
    try:
        with socket.create_connection((u.hostname, u.port), timeout=timeout) as s:
            key = base64.b64encode(os.urandom(16)).decode()
            s.sendall((f"GET {u.path} HTTP/1.1\r\nHost: {u.netloc}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                       f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
            head = b""
            while not head.endswith(b"\r\n\r\n"):
                head += _read(s, 1, end)
            if b" 101 " not in head.split(b"\r\n", 1)[0]:
                return False
            s.sendall(_frame(b'{"id":1,"method":"Runtime.evaluate","params":{"expression":"1+1"}}'))
            while True:
                op, n = _read(s, 2, end)
                n &= 0x7F
                if n > 125:
                    n = struct.unpack(">H" if n == 126 else ">Q", _read(s, 2 if n == 126 else 8, end))[0]
                if n > MAX_REPLY:
                    return False
                body = _read(s, n, end)
                if op & 0x0F == 1 and json.loads(body).get("id") == 1:
                    return True                 # any reply will do, an error too: it is alive
    except (OSError, ValueError):
        return False


def unresponsive(endpoint, timeout=3.0):
    """The targets that did not answer in time, or None when the list can't be read."""
    ts = targets(endpoint)
    if ts is None:
        return None
    ts = [t for t in ts if t["type"] in TYPES and t["ws"]]
    ok = {}
    threads = [threading.Thread(target=lambda t=t: ok.__setitem__(t["id"], answers(t["ws"], timeout)), daemon=True)
               for t in ts]
    for th in threads:
        th.start()
    end = time.monotonic() + timeout + 1
    for th in threads:
        th.join(max(0, end - time.monotonic()))
    return [t for t in ts if not ok.get(t["id"])]
