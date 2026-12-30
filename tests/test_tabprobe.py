# -*- coding: utf-8 -*-
"""tabprobe against a tiny fake DevTools server: one tab answers, one accepts and stays silent, one refuses."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from deja_browser import tabprobe


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        srv = self.server
        if self.path == "/json/list":
            ws = f"ws://127.0.0.1:{srv.server_port}/devtools/"
            body = json.dumps([{"id": i, "type": t, "url": f"http://{i}.test/", "webSocketDebuggerUrl": ws + i}
                               for i, t in (("ok", "page"), ("stuck", "page"), ("gone", "worker"),
                                            ("sw", "service_worker"))]).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)
        elif self.path.startswith("/json/close/"):
            srv.closed.append(self.path.rsplit("/", 1)[1])
            self.send_response(200)
            self.end_headers()
        elif self.path == "/devtools/gone":
            self.send_response(500)
            self.end_headers()
        else:
            self.wfile.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n\r\n")
            n = self.rfile.read(2)[1] & 0x7F
            mask, data = self.rfile.read(4), self.rfile.read(n)
            msg = json.loads(bytes(b ^ mask[i % 4] for i, b in enumerate(data)))
            if self.path == "/devtools/stuck":
                srv.release.wait(10)
                return
            event = json.dumps({"method": "Some.event", "params": {"pad": "x" * 300}}).encode()
            self.wfile.write(b"\x81\x7e" + len(event).to_bytes(2, "big") + event)      # an event comes first
            reply = json.dumps({"id": msg["id"], "result": {}}).encode()
            self.wfile.write(bytes([0x81, len(reply)]) + reply)
        self.close_connection = True


@pytest.fixture
def server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.daemon_threads, srv.closed, srv.release = True, [], threading.Event()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.release.set()
    srv.shutdown()
    srv.server_close()


def test_names_the_targets_that_do_not_answer(server):
    t0 = time.monotonic()
    bad = tabprobe.unresponsive(f"http://127.0.0.1:{server.server_port}", timeout=1.0)
    assert [t["id"] for t in bad] == ["stuck", "gone"]
    assert time.monotonic() - t0 < 6
    assert server.closed == []                      # looking never closes anything


def test_close_and_no_browser(server):
    ep = f"http://127.0.0.1:{server.server_port}"
    assert tabprobe.close(ep, "stuck") and server.closed == ["stuck"]
    dead = "http://127.0.0.1:1"
    assert tabprobe.targets(dead, 0.5) is None and tabprobe.unresponsive(dead, 0.5) is None
    assert tabprobe.close(dead, "x", 0.5) is False
