# -*- coding: utf-8 -*-
"""A tab bw-fill typed into is shut as a whole. Which tabs are shut (sealed.py), and that EVERY action, daemon action and command
says what it does about one: an action added without saying so makes a test here fail, and does not run while a tab is shut.
Fake pages; the same against a real browser and daemon: bench/bitwarden/e2e_fill.py."""
import json
import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from deja_browser import browser as B
from deja_browser import clihelp, daemon, recipe, sealed

SECRET = "測試小明"
SITE, OTHER = "https://form.example.com/apply", "https://plain.example.org/x"
INFO = {"T1": {"url": SITE}, "T2": {"url": OTHER}, "T3": {"url": OTHER}}


def put(d, tid="T1", url=SITE, targets=INFO, named=(), browser="b1"):
    sealed.put(d, tid, url, "reg", browser, lambda: (targets, list(named)))
    return sealed.load(d)


def later(d, targets, browser="b1", wait=None):
    """The browser's list of tabs is seen again, `wait` seconds after what is on record."""
    for p in d.glob("seal-*.json") if wait else ():
        r = json.loads(p.read_text(encoding="utf-8"))
        p.write_text(json.dumps({**r, "closed": r["closed"] and r["closed"] - wait}), encoding="utf-8")
    sealed.settle(d, sealed.load(d), targets, browser)
    return sealed.load(d)


# ---------- which tabs ----------

def test_nothing_until_it_is_used(tmp_path):
    assert sealed.load(tmp_path / "none") is None
    st = sealed.State()
    assert not st.active and not st.tab("T1") and not st.tab(None) and st.shut("T1", [SITE]) is None


def test_the_filled_tab_and_only_it(tmp_path):
    st = put(tmp_path / "d", named=["T8-closed-long-ago"])
    assert [st.tab(t) for t in ("T1", "T2", "T3", "T8-closed-long-ago")] == [True, False, False, False]
    assert st.tab("T9-new") and st.tab(None)        # can't be told: shut
    text = "".join(p.read_text(encoding="utf-8") for p in (tmp_path / "d").iterdir())
    assert "form.example.com/apply" not in text and not (tmp_path / "d" / "sealing").exists()


def test_tabs_that_can_write_into_each_other(tmp_path):
    """Its opener, and what either opened."""
    t = {"T0": {}, "T1": {"openerId": "T0"}, "T2": {"openerId": "T1"}, "T3": {"openerId": "T0"}, "T4": {"openerId": "T5"}, "T5": {}}
    st = put(tmp_path / "d", targets=t)
    assert [st.tab(x) for x in t] == [True, True, True, True, False, False]


def test_tabs_opened_later(tmp_path):
    d = tmp_path / "d"
    put(d)
    t = {**INFO, "P1": {"openerId": "T1"}, "P2": {"openerId": "P1"}, "O1": {"openerId": "T2"}, "O2": {"openerId": "O1"}, "U": {}}
    st = later(d, t)
    assert [st.tab(x) for x in ("P1", "P2", "O1", "O2", "U")] == [True, True, False, False, True]
    sealed.opened(d, "N")
    assert not sealed.load(d).tab("N")


def test_a_second_seal_does_not_open_what_the_first_shut(tmp_path):
    d = tmp_path / "d"
    put(d)
    st = put(d, "T2", OTHER, {**INFO, "U": {}})
    assert [st.tab(t) for t in ("T1", "T2", "T3", "U")] == [True, True, False, True]


def test_it_is_lifted_when_all_of_it_is_gone(tmp_path):
    d = tmp_path / "d"
    put(d)
    popup = {"T2": {}, "P": {"openerId": "T1"}}
    later(d, {**INFO, **popup})
    st = later(d, {"T2": {}, "P": {}})              # the filled tab is closed, what it opened is not
    assert st.tab("P") and st.tab("T1") and not st.tab("T2")
    later(d, {"T2": {}})
    assert sealed.load(d).active                    # a moment: a list can be older than the closing
    st = later(d, {"T2": {}}, wait=5)
    assert not st.active and list(d.iterdir()) == [] and not st.tab("P")


def test_an_unknown_tab_holds_it(tmp_path):
    """A pop-up nobody saw while its opener was open."""
    d = tmp_path / "d"
    put(d)
    later(d, {"T2": {}, "U": {}})
    assert later(d, {"T2": {}, "U": {}}, wait=999).tab("U")
    assert not later(d, {"T2": {}}, wait=1).active


def test_another_browser_may_restore_it(tmp_path):
    d, day = tmp_path / "d", 24 * 3600
    put(d)
    assert later(d, {"R": {"url": "about:blank"}}, "b2", wait=1).tab("R")
    assert later(d, {"R": {"url": "about:blank"}}, "b2", wait=3600).tab("R")
    assert later(d, {"R": {"url": SITE}}, "b2", wait=day).tab("R")                  # still there, on that site
    assert not later(d, {"R": {"url": OTHER}}, "b2", wait=1).active
    put(d)
    later(d, {}, "")
    assert later(d, {}, "", wait=60).active         # which browser it is can't be told


def test_a_lifted_seal_does_not_come_back(tmp_path):
    """Another process lifted it between our look at the files and at the tabs."""
    d = tmp_path / "d"
    st = put(d)
    (d / "seal-T1.json").unlink()
    sealed.settle(d, st, {"T2": {}}, "b1")
    assert not sealed.load(d).active


@pytest.mark.parametrize("text", ["", "{half", "[]", '{"site": "x"}'])
def test_a_file_that_can_not_be_read_shuts_everything(tmp_path, text):
    d = tmp_path / "d"
    put(d)
    (d / "seal-T1.json").write_text(text, encoding="utf-8")
    assert all(sealed.load(d).tab(t) for t in ("T1", "T2", "T3"))


def test_a_directory_that_can_not_be_read_shuts_everything(tmp_path, monkeypatch):
    monkeypatch.setattr(sealed.os, "listdir", lambda d: (_ for _ in ()).throw(PermissionError()))
    st = sealed.load(tmp_path)
    assert st.active and st.tab("T2") and st.shut("T2") == "filled"


@pytest.mark.parametrize("kw", [{"targets": None}, {"targets": {"T2": {}}}, {"browser": ""}, {"tid": None}])
def test_a_seal_that_can_not_be_set_is_an_error(tmp_path, kw):
    with pytest.raises(sealed.Sealing):
        put(tmp_path / "d", **kw)
    assert not (tmp_path / "d" / "sealing").exists()


def test_a_disk_that_refuses(tmp_path, monkeypatch):
    monkeypatch.setattr(sealed, "_write", lambda *a: (_ for _ in ()).throw(OSError("full")))
    with pytest.raises(sealed.Sealing):
        put(tmp_path / "d")
    monkeypatch.setattr(sealed, "_write", lambda *a: None)
    with pytest.raises(sealed.Sealing, match="read back"):
        put(tmp_path / "d")


@pytest.mark.parametrize("url,why", [
    (SITE, "site"), ("https://api.example.com/v1", "site"), ("http://form.example.com:8080/", "site"), ("view-source:" + SITE, "site"),
    ("blob:" + SITE, "site"), (OTHER, None), ("https://example.org/?u=form.example.com", None), ("about:blank", None), ("about:srcdoc", None), ("", None),
    ("data:text/html,x", None), ("edge://history/all", "own page"), ("chrome://history", "own page"), ("about:history", "own page"), ("ABOUT:History", "own page"),
    ("devtools://devtools/x", "own page"), ("http://127.0.0.1:9333/json/list", "own page"), ("http://localhost:9333/json", "own page"), ("http://127.0.0.1:8000/", None)])
def test_addresses(tmp_path, url, why):
    st = put(tmp_path / "d")
    assert st.shut("T2", [OTHER, url], 9333) == why
    st = later(tmp_path / "d", {"T2": {}})          # the tab is closed: its site is open again, the browser's own pages are not
    assert st.shut("T2", [url], 9333) == (None if why == "site" else why)


# ---------- every action ----------

class Page:
    """Shows SECRET in every way it is asked."""
    frames, main_frame = (), None

    def __init__(self, tid, url):
        self.tid, self.url = tid, url

    def title(self):
        return SECRET

    def is_closed(self):
        return False

    def bring_to_front(self):
        pass

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return lambda *a, **kw: SECRET


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Session reg on T1 (form.example.com), session other on T2; T1 is not shut yet."""
    w = SimpleNamespace(pages={"T1": Page("T1", SITE), "T2": Page("T2", OTHER)}, dir=tmp_path / "profile" / sealed.DIR, notes=[])
    w.ctx = SimpleNamespace(pages=list(w.pages.values()))
    monkeypatch.setattr(B, "PROFILE", tmp_path / "profile")
    monkeypatch.setattr(B, "SESSIONS_FILE", tmp_path / "sessions.json")
    monkeypatch.setattr(B, "SHOT_DIR", tmp_path / "shots")
    monkeypatch.setattr(B, "target_id", lambda p: p.tid)
    monkeypatch.setattr(B, "cached_target_id", lambda p: p.tid)
    monkeypatch.setattr(B, "_page_tid", lambda p: p and p.tid)
    monkeypatch.setattr(B, "_ctx", lambda: w.ctx)
    monkeypatch.setattr(B, "version", lambda: {"webSocketDebuggerUrl": "ws://x/b1"})
    monkeypatch.setattr(B, "_live_targets", lambda ctx: {t: {"url": p.url} for t, p in w.pages.items()})
    monkeypatch.setattr(B, "_page_of", lambda ctx, t, url=None: w.pages.get(t))
    monkeypatch.setattr("deja_browser.notify.notify", lambda *a: w.notes.append(a))
    monkeypatch.setattr(B._tls, "scope", None)
    monkeypatch.setattr(B._tls, "sink", [])
    monkeypatch.setattr(B._tls, "adopted", [])
    monkeypatch.setattr(B._tls, "recent", {})
    for s, t in (("reg", "T1"), ("other", "T2")):
        m = B._load()
        B._add(m, B._entry(m, s), t, s)
    w.shut = lambda: B.seal("reg", w.pages["T1"])
    return w


ARGS = {"evaluate": {"code": "1"}, "fill": {"selector": "a", "value": "b"}, "select": {"selector": "a", "value": "b"}, "click": {"selector": "a"},
        "wait": {"text": "a"}, "captcha_text": {"image": "a"}, "upload": {"selector": "a", "files": __file__}, "cdp": {"method": "Page.captureScreenshot"},
        "navigate": {"url": OTHER}, "network_capture": {"trigger": {"reload": True}}, "attach_tab": {"tabId": "T1"}, "find_tab": {"url": SITE, "active": True},
        "batch": {"steps": [{"action": "read"}]}, "handoff": {"message": "look", "timeout": 0}}
ANSWERS = {"list_tabs": {"success": True, "tabs": [{"tabId": "T1", "url": "", "title": "", "active": True, "filled_in": True, "tab": "t1"}]},
           "list_browser_tabs": {"success": True, "tabs": [{"tabId": "T1", "url": "", "title": "", "active": False, "filled_in": True},
                                                           {"tabId": "T2", "url": OTHER, "title": SECRET, "active": False}]},
           "dialog": {"success": True, "recent": [], "pending": []}, "close_session": {"success": True, "closed": 1}}


def test_every_action_says_what_it_does():
    """Added an action? Say in browser.ON_FILLED how it deals with a filled-in tab, and try it below."""
    actions = set(B.SESSION_ACTIONS) | set(B.PAGE_ACTIONS)
    assert set(B.ON_FILLED) == actions
    assert {a for a, how in B.ON_FILLED.items() if how == "refuse"} == set(B.PAGE_ACTIONS)
    assert {a for a, how in B.ON_FILLED.items() if how != "refuse"} == set(B.SESSION_ACTIONS)
    assert set(ANSWERS) | set(ARGS) | {"read", "snapshot", "screenshot", "save_as_pdf"} == actions


@pytest.mark.parametrize("action", sorted(set(B.SESSION_ACTIONS) | set(B.PAGE_ACTIONS)))
def test_every_action_on_a_filled_tab(world, monkeypatch, action):
    world.shut()
    monkeypatch.setattr(B, "_close_tab", lambda ctx, tid: world.pages.pop(tid))
    if action in B.PAGE_ACTIONS:                    # not even started
        monkeypatch.setitem(B.PAGE_ACTIONS, action, lambda *a: pytest.fail("it ran"))
    try:
        out = B.wb(action, ARGS.get(action, {}), session="reg")
    except B.WbError as ex:
        out = str(ex)
        assert type(ex) is B.Sealed and "這頁已代填，不給看" in out
    else:
        if action == "batch":
            assert [r["ok"] for r in out["results"]] == [False] and "不給看" in out["results"][0]["error"]
        elif action == "handoff":
            assert set(out) - {"overlay", "hint"} == {"success", "how", "waited_ms", "notified"}
        else:
            assert out == ANSWERS[action]
    if action != "list_browser_tabs":               # it lists the ordinary tab of the other session with its title
        assert SECRET not in json.dumps(out, ensure_ascii=False)
    time.sleep(0.05)
    assert SECRET not in str(world.notes) and SITE not in str(world.notes)
    assert not (B.SHOT_DIR.exists() and [p for p in B.SHOT_DIR.rglob("*") if p.is_file()])


def test_an_action_nobody_declared_does_not_run(world, monkeypatch):
    monkeypatch.setitem(B.SESSION_ACTIONS, "dump_all", lambda ctx, s, a: {"text": SECRET})
    monkeypatch.setitem(B.PAGE_ACTIONS, "markdown", lambda page, a: {"text": SECRET})
    assert B.wb("dump_all", {}, session="other") == B.wb("markdown", {}, session="other") == {"text": SECRET}
    world.shut()
    for a in ("dump_all", "markdown"):
        for s in ("reg", "other"):                  # the ordinary session too: it may reach every tab
            with pytest.raises(B.Sealed, match="ON_FILLED"):
                B.wb(a, {}, session=s)


@pytest.mark.parametrize("raises", [False, RuntimeError, B.WbError])
def test_an_action_that_was_already_running(world, monkeypatch, raises):
    """The tab is filled in while the action works: what it took, or the error that quotes the page, is not passed on."""
    def slow(page, a):
        world.shut()
        if raises:
            raise raises(f'<input value="{SECRET}">')
        return {"text": SECRET}
    monkeypatch.setitem(B.PAGE_ACTIONS, "read", slow)
    with pytest.raises(B.Sealed) as e:
        B.wb("read", {}, session="reg")
    assert SECRET not in str(e.value) and (e.value.__suppress_context__ or not raises)


@pytest.mark.parametrize("action", ["screenshot", "save_as_pdf"])
def test_a_picture_that_was_already_being_taken(world, tmp_path, action):
    def take(**kw):
        world.shut()
        return SECRET.encode()
    world.pages["T1"].screenshot = world.pages["T1"].pdf = take
    with pytest.raises(B.Sealed):
        B.wb(action, {"path": str(tmp_path / "x.bin")}, session="reg")
    assert not (tmp_path / "x.bin").exists()


def test_a_snapshot_that_was_already_being_taken(world, monkeypatch):
    def tree(timeout=0):
        world.shut()
        return f'- textbox "Name": {SECRET}'
    world.pages["T1"].locator = lambda sel: SimpleNamespace(first=SimpleNamespace(aria_snapshot=tree))
    with pytest.raises(B.Sealed):
        B.wb("snapshot", {"refs": True, "delta": True}, session="reg")
    assert not B.refs_dir().exists()


def test_ordinary_tabs_are_as_before(world, monkeypatch):
    ask = lambda: [B.wb(a, g, session="other") for a, g in (("read", {}), ("list_tabs", {}), ("cdp", {"method": "Page.x"}), ("attach_tab", {"tabId": "T2"}))]  # noqa: E731
    monkeypatch.setitem(B.PAGE_ACTIONS, "read", lambda page, a: {"url": page.url, "text": "x"})
    monkeypatch.setattr(B, "_cdp", lambda page, a: {"y": 1})
    monkeypatch.setitem(B.PAGE_ACTIONS, "cdp", B._cdp)
    before = ask()
    world.shut()
    assert ask() == before


def test_other_tabs_of_the_session_go_on(world, monkeypatch):
    world.pages["T4"] = Page("T4", OTHER)
    m = B._load()
    B._add(m, B._entry(m, "reg"), "T4", "reg")
    monkeypatch.setitem(B.PAGE_ACTIONS, "read", lambda page, a: {"text": page.tid})
    world.shut()
    assert B.wb("read", {}, session="reg") == {"text": "T4"}
    with pytest.raises(B.Sealed):
        B.wb("attach_tab", {"tabId": "T1"}, session="reg")
    assert B.wb("read", {}, session="reg") == {"text": "T4"}


def test_another_tab_on_the_same_site(world, monkeypatch):
    monkeypatch.setitem(B.PAGE_ACTIONS, "read", lambda page, a: {"text": "draft"})
    world.shut()
    world.pages["T2"].url = "https://www.example.com/profile"
    with pytest.raises(B.Sealed, match="this site"):
        B.wb("read", {}, session="other")
    world.pages["T2"].url = OTHER
    world.pages["T2"].frames = [SimpleNamespace(url="https://www.example.com/widget")]
    with pytest.raises(B.Sealed):
        B.wb("read", {}, session="other")
    with pytest.raises(B.Sealed):
        B.wb("navigate", {"url": SITE}, session="other")


@pytest.mark.parametrize("method", ["Target.getTargets", "Browser.getWindowForTarget", "Storage.getCookies", "Network.getAllCookies", "IndexedDB.requestData", None])
def test_cdp_reaches_no_other_tab(world, method):
    world.shut()
    with pytest.raises(B.Sealed):
        B.wb("cdp", {"method": method}, session="other")


@pytest.mark.parametrize("extra", ["until", "dialog", "then_snapshot", "follow_popup", "anything"])
def test_handoff_tells_nothing_about_the_page(world, extra):
    """until would answer questions about it: {"js": "phone.value[0] === '0'"}"""
    world.shut()
    with pytest.raises(B.Sealed, match="only message and timeout"):
        B.wb("handoff", {"message": "x", "timeout": 0, extra: {"js": "1"} if extra == "until" else "accept"}, session="reg")
    assert not world.notes


def test_a_popup_of_the_filled_tab(world, monkeypatch):
    world.shut()
    m = B._load()
    targets = {"T1": {"url": SITE}, "T2": {"url": OTHER}, "P": {"url": OTHER + "?n=" + SECRET, "openerId": "T1"}}
    B._note_adopted(m, B._entry(m, "reg"), "reg", targets)
    assert B._take_adopted("reg") == [{"tabId": "P", "tab": "t2", "url": B.NOT_SHOWN}]
    assert SECRET not in B.SESSIONS_FILE.read_text(encoding="utf-8")


def test_the_report_of_tabs_that_do_not_answer(world, monkeypatch):
    world.shut()
    monkeypatch.setattr(B.tabprobe, "unresponsive", lambda *a: [{"type": "page", "id": "T1", "url": OTHER + SECRET}, {"type": "page", "id": "T2", "url": OTHER},
                                                                {"type": "iframe", "id": "F", "url": OTHER + SECRET}])
    text = B._stuck_report()
    assert SECRET not in text and OTHER in text and "--session reg" in text


# ---------- dialogs ----------

class Dialog:
    message, _loop, _impl_obj = f"送出 {SECRET}？", None, None

    def __init__(self, page, kind):
        self.page, self.type, self.did = page, kind, []

    def accept(self, *a):
        self.did.append("accept")

    def dismiss(self):
        self.did.append("dismiss")


@pytest.mark.parametrize("kind,at_once", [("alert", []), ("confirm", []), ("prompt", []), ("beforeunload", ["accept"])])
def test_a_dialog_on_a_filled_tab_is_the_users(world, kind, at_once):
    world.shut()
    d, later_, tasks = Dialog(world.pages["T1"], kind), [], []
    d._impl_obj = SimpleNamespace(accept=lambda: "accept", dismiss=lambda: "dismiss")
    d._loop = SimpleNamespace(call_later=lambda s, f: later_.append((s, f)), create_task=lambda c: tasks.append(c) or SimpleNamespace(add_done_callback=lambda f: None))
    sink = []
    assert B.handle_dialog(d, "reg", sink=sink) is None and d.did == at_once and sink == [] and not B._tls.recent.get("reg")
    assert len(later_) == (not at_once)
    for s, f in later_:             # nobody answered: every other client would wait for ever
        assert s == B.USER_DIALOG
        f()
        assert tasks == ["accept" if kind == "alert" else "dismiss"]


def test_a_dialog_while_bw_fill_types(world, monkeypatch):
    monkeypatch.setattr(B._tls, "typing", True)
    for kind, how in (("alert", "accept"), ("confirm", "dismiss")):
        d = Dialog(world.pages["T1"], kind)
        assert B.handle_dialog(d, "reg") is None and d.did == [how]
    assert B._tls.sink == []


def test_dialogs_elsewhere(world):
    world.shut()
    d = Dialog(world.pages["T2"], "confirm")
    assert B.handle_dialog(d, "other")["message"] == d.message and d.did == ["dismiss"]
    world.pages["T2"].url = SITE
    assert SECRET not in json.dumps(B.handle_dialog(Dialog(world.pages["T2"], "confirm"), "other"), ensure_ascii=False)
    d = Dialog(world.pages["T1"], "confirm")        # another in-process caller: not its tab, not its answer
    assert B.handle_dialog(d, "other") is None and d.did == []


# ---------- daemon ----------

def test_every_daemon_action_is_known():
    """What handle() and the worker take besides browser.py's actions. Added one? See to it that it tells nothing of a filled-in tab."""
    src = Path(daemon.__file__).read_text(encoding="utf-8")
    assert set(re.findall(r'(?:\ba|action"\]) == "([\w.]+)"', src)) - set(B.ON_FILLED) == {
        "daemon.ping", "daemon.shutdown", "daemon.disconnect", "worker.exit", "worker.disconnect",      # no page involved
        "recording", "recipe.run"}                                  # tried below


def test_the_daemon_records_nothing(world, monkeypatch):
    d = daemon.Daemon("k", "tok", "h")
    ask = lambda s: d._recording(s, {})["data"]  # noqa: E731
    req = SimpleNamespace(resource_type="document", method="POST", url=SITE, headers={}, frame=SimpleNamespace(parent_frame=None), post_data=SECRET,
                          response=lambda: SimpleNamespace(headers={"content-type": "text/html"}, status=200, body=lambda: SECRET.encode()))
    w = daemon.Worker(d, "reg", "playwright")
    monkeypatch.setattr(w, "_owns", lambda page: True)
    w._record("navigate", {"url": SITE}, {"ok": True, "data": {}}, SITE)
    assert len(ask("reg")["commands"]) == 1
    world.shut()
    assert ask("reg")["commands"] == []             # the first half of the visit goes too
    w._on_finished(world.pages["T1"], req)
    w._record("handoff", {"message": "x"}, {"ok": True, "data": {}}, OTHER + SECRET)
    assert not d.recordings.get("reg").commands and not d.recordings.get("reg").responses         # not even kept until somebody asks
    assert ask("reg")["commands"] == ask("reg")["responses"] == []
    o = daemon.Worker(d, "other", "playwright")
    monkeypatch.setattr(o, "_owns", lambda page: True)
    o._on_finished(world.pages["T2"], req)          # an ordinary page that asks the same site
    assert not d.recordings.get("other").responses
    req.url = OTHER
    o._on_finished(world.pages["T2"], req)
    assert len(d.recordings.get("other").responses) == 1


def test_a_response_that_was_being_read(world, monkeypatch):
    d = daemon.Daemon("k", "tok", "h")
    w = daemon.Worker(d, "reg", "playwright")
    monkeypatch.setattr(w, "_owns", lambda page: True)
    req = SimpleNamespace(resource_type="document", method="GET", url=SITE, headers={}, frame=SimpleNamespace(parent_frame=None), post_data=None,
                          response=lambda: SimpleNamespace(headers={"content-type": "text/html"}, status=200, body=lambda: world.shut() or b"x"))
    w._on_finished(world.pages["T1"], req)
    assert not d.recordings.get("reg").responses


def test_the_daemons_reply_and_log(world, monkeypatch, capfd):
    monkeypatch.setitem(B.PAGE_ACTIONS, "read", lambda page, a: world.shut() or (_ for _ in ()).throw(RuntimeError(SECRET)))
    w = daemon.Worker(daemon.Daemon("k", "tok", "h"), "reg", "playwright")
    monkeypatch.setattr(w, "_refresh", lambda: None)
    job = {"action": "read", "args": {}, "done": threading.Event(), "reply": None}
    w._do(job)
    assert job["reply"]["kind"] == "WbError" and SECRET not in json.dumps(job["reply"], ensure_ascii=False) + "".join(capfd.readouterr())


# ---------- commands ----------

def test_every_command_says_what_it_does():
    """Added a command? Say in recipe.ON_FILLED how it deals with a filled-in tab."""
    src = Path(recipe.__file__).read_text(encoding="utf-8")
    assert set(recipe.ON_FILLED) == set(clihelp.RECIPE_COMMANDS) == set(re.findall(r'cmd == "([\w-]+)"', src))


def test_a_command_nobody_declared_does_not_run(world, monkeypatch, capsys):
    monkeypatch.setattr(clihelp, "RECIPE_COMMANDS", (*clihelp.RECIPE_COMMANDS, "dump"))
    world.shut()
    assert recipe.main(["dump"]) == 1 and "ON_FILLED" in capsys.readouterr().out


@pytest.mark.parametrize("entry,request_url", [(SITE, None), (OTHER, "https://api.example.com/me")])
def test_a_recipe_on_that_site(world, monkeypatch, entry, request_url):
    r = {"entry_url": entry, **({"request": {"url": request_url}} if request_url else {"script": "x"})}
    monkeypatch.setattr(recipe, "TIERS", dict.fromkeys(recipe.TIERS, lambda *a: (200, SECRET)))
    assert recipe.run(r, {}, session="other")["data"] == SECRET
    world.shut()
    with pytest.raises(B.Sealed):
        recipe.run(r, {}, session="other")


@pytest.mark.parametrize("fails", [False, True])
def test_a_recipe_that_was_already_running(world, monkeypatch, fails):
    def tier(*a):
        world.shut()
        if fails:
            raise RuntimeError(SECRET)
        return 200, SECRET
    monkeypatch.setattr(recipe, "TIERS", dict.fromkeys(recipe.TIERS, tier))
    with pytest.raises(B.Sealed):
        recipe.run({"entry_url": OTHER, "script": "x"}, {}, session="reg")
