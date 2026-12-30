# -*- coding: utf-8 -*-
"""A tab bw-save typed a password into: not recorded, not captured, the value cut out of replies and stored texts.
Fake page and daemon; the same in a real browser: bench/bitwarden/e2e_save.py."""
import json
import threading
import traceback
import urllib.parse
from types import SimpleNamespace

import pytest

from deja_browser import browser as B
from deja_browser import daemon

PW = "aB3!x*Kd+9_?q"


class Page:
    url, values = "https://new.example/register", [PW]

    def __init__(self, tid="T1", tree=""):
        self.tid, self.tree = tid, tree

    def evaluate(self, js, *a):
        assert js == B._JS_TYPED_SECRETS
        return self.values

    def title(self):
        return "Sign up"


@pytest.fixture
def tab(tmp_path, monkeypatch):
    page = Page()
    monkeypatch.setattr(B, "SESSIONS_FILE", tmp_path / "sessions.json")
    monkeypatch.setattr(B, "_SEEN_SECRETS", {})
    monkeypatch.setattr(B, "target_id", lambda p: p.tid)
    monkeypatch.setattr(B, "_ctx", lambda: None)
    monkeypatch.setattr(B, "_current", lambda ctx, s: page)
    monkeypatch.setattr(B, "_live_targets", lambda ctx: None)
    for s, t in (("reg", "T1"), ("other", "T2")):
        m = B._load()
        B._add(m, B._entry(m, s), t, s)
    return page


def act(monkeypatch, result, session="reg", name="read"):
    monkeypatch.setitem(B.PAGE_ACTIONS, name, lambda page, a: result)
    return B.wb(name, {}, session=session)


def test_marking_is_kept_until_the_session_closes(tab):
    assert not B.private_session("reg")
    B.mark_private("reg", tab)
    B.mark_private("reg", tab)
    assert B._load()["reg"]["private"] == ["T1"] and B.private_session("reg") and not B.private_session("other")
    m = B._load()
    B._add(m, B._entry(m, "reg"), "T9", "reg")          # an ordinary write of the entry keeps it
    assert B.private_session("reg")
    m.pop("reg")
    B._save(m, "reg")
    assert not B.private_session("reg")


def test_an_unreadable_session_file_counts_as_private(tab, monkeypatch):
    monkeypatch.setattr(B.time, "sleep", lambda s: None)
    B.SESSIONS_FILE.write_text("{half", encoding="utf-8")
    assert B.private_session("reg")
    B.SESSIONS_FILE.unlink()
    assert not B.private_session("reg")


@pytest.mark.parametrize("form", [str, urllib.parse.quote, urllib.parse.quote_plus, lambda v: urllib.parse.quote(v, safe="!*'()~"),
                                  lambda v: urllib.parse.quote_plus(v, safe="*"), lambda v: json.dumps({"v": v})])
def test_the_value_is_cut_out_of_a_reply(tab, monkeypatch, form):
    result = {"value": [{"name": "email", "value": "me@x"}, {"name": "pass", "value": form(PW)}], "n": 3}
    assert act(monkeypatch, result, name="evaluate") == result          # an ordinary tab: untouched
    B.mark_private("reg", tab)
    out = act(monkeypatch, result, name="evaluate")
    assert PW not in urllib.parse.unquote_plus(json.dumps(out)) and out["value"][0] == {"name": "email", "value": "me@x"} and out["n"] == 3


def test_a_page_after_the_submit_that_prints_it(tab, monkeypatch):
    """The field is gone by then: what it held is remembered (in memory) from the action before."""
    B.mark_private("reg", tab)
    act(monkeypatch, {"success": True}, name="click")
    monkeypatch.setattr(tab, "values", [])
    assert act(monkeypatch, {"text": f"Please check: password {PW}"}) == {"text": "Please check: password <hidden>"}


def test_another_session_that_takes_over_the_tab(tab, monkeypatch):
    B.mark_private("reg", tab)
    assert PW not in json.dumps(act(monkeypatch, {"text": PW}, session="other"))


@pytest.mark.parametrize("kind", [RuntimeError, B.WbError, B.NoTab])
def test_an_error_that_quotes_the_field(tab, monkeypatch, kind):
    """A click that times out quotes the element in its way: <input value="...">."""
    def click(page, a):
        raise kind(f'Timeout 500ms exceeded. Call log: <input type="password" value="{PW}"> intercepts pointer events')
    monkeypatch.setitem(B.PAGE_ACTIONS, "click", click)
    with pytest.raises(kind, match="Timeout") as plain:        # an ordinary tab: the error as it was
        B.wb("click", {}, session="reg")
    assert PW in str(plain.value)
    B.mark_private("reg", tab)
    with pytest.raises(B.WbError, match="Timeout") as e:
        B.wb("click", {}, session="reg")
    assert PW not in "".join(traceback.format_exception(e.value)) and "<hidden>" in str(e.value)
    assert isinstance(e.value, B.NoTab) == (kind is B.NoTab)
    out = B.wb("batch", {"steps": [{"action": "click"}]}, session="reg")
    assert not out["ok"] and PW not in json.dumps(out)


def test_the_daemon_neither_logs_nor_returns_such_an_error(tab, monkeypatch, capfd):
    monkeypatch.setitem(B.PAGE_ACTIONS, "click", lambda page, a: (_ for _ in ()).throw(RuntimeError(f'value="{PW}"')))
    B.mark_private("reg", tab)
    w = daemon.Worker(daemon.Daemon("k", "tok", "h"), "reg", "playwright")
    monkeypatch.setattr(w, "_refresh", lambda: None)
    job = {"action": "click", "args": {}, "done": threading.Event(), "reply": None}
    w._do(job)
    assert not job["reply"]["ok"] and PW not in json.dumps(job["reply"]) + "".join(capfd.readouterr())


def test_a_navigating_page_hides_what_is_known(tab, monkeypatch):
    B.mark_private("reg", tab)
    act(monkeypatch, {})
    monkeypatch.setattr(tab, "evaluate", lambda js: (_ for _ in ()).throw(RuntimeError("context was destroyed")), raising=False)
    assert act(monkeypatch, {"text": PW}) == {"text": "<hidden>"}


@pytest.mark.parametrize("args", [{}, {"refs": True}, {"delta": True}])
def test_snapshot_and_its_stored_text(tab, monkeypatch, args):
    tab.locator = lambda sel: SimpleNamespace(first=SimpleNamespace(
        aria_snapshot=lambda timeout=0: f'- textbox "Email": me@x\n- textbox "Password":\n  - /placeholder: pw\n  - text: "{PW}"\n- textbox "Again": {PW}'))
    monkeypatch.setattr(B, "_frame_scope", lambda page, a: None)
    B.mark_private("reg", tab)
    out = B.wb("snapshot", args, session="reg")
    stored = "".join(p.read_text(encoding="utf-8") for p in B.SESSIONS_FILE.parent.rglob("*") if p.is_file())
    assert PW not in json.dumps(out) + stored and json.dumps(out).count("<hidden>") == 2 and "me@x" in json.dumps(out)


def test_network_capture_is_refused_in_that_session_only(tab, monkeypatch):
    monkeypatch.setattr(B, "_network_capture", lambda page, a: {"requests": []})
    B.mark_private("reg", tab)
    with pytest.raises(B.WbError, match="bw-save"):
        B.wb("network_capture", {"trigger": {"click": "#go"}}, session="reg")
    assert B.wb("network_capture", {"trigger": {"click": "#go"}}, session="other") == {"requests": []}


def test_the_daemon_records_nothing(tab, monkeypatch):
    d = daemon.Daemon("k", "tok", "h")
    ask = lambda s: d._recording(s, {})["data"]  # noqa: E731
    req = SimpleNamespace(resource_type="document", method="POST", url="https://new.example/register", headers={},
                          frame=SimpleNamespace(parent_frame=None), post_data=f"--b\r\nname=\"p\"\r\n\r\n{PW}\r\n--b--",
                          response=lambda: SimpleNamespace(headers={"content-type": "text/html"}, status=200, body=lambda: PW.encode()))
    for s in ("reg", "other"):
        w = daemon.Worker(d, s, "playwright")
        monkeypatch.setattr(w, "_owns", lambda page: True)
        w._record("navigate", {"url": "https://new.example/register"}, {"ok": True, "data": {}}, "https://new.example/register")
        assert len(ask(s)["commands"]) == 1
        if s == "reg":
            B.mark_private("reg", tab)
            assert ask(s)["commands"] == []         # the first half of the visit goes too: nothing to learn from
        w._on_finished(tab, req)
        assert len(d.recordings.get(s).responses) == (0 if s == "reg" else 1)      # not even kept in memory
        w._record("click", {"selector": "#go"}, {"ok": True, "data": {"text": PW}}, "https://new.example/done")
        n = 0 if s == "reg" else 1
        assert len(ask(s)["responses"]) == n and len(ask(s)["commands"]) == 2 * n
    assert PW not in json.dumps(ask("reg"))
