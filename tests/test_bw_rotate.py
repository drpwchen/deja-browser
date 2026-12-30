# -*- coding: utf-8 -*-
"""bw-rotate: both passwords are in Bitwarden before a key is typed, wherever it stops both can be found and --status
says what is what; only the password of the item changes; nothing secret is shown. Fake bw, fake page: no Bitwarden,
no browser, no network. The form-picking script and the whole visit in a real browser: bench/bitwarden/e2e_rotate.py."""
import copy
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
from test_bitwarden import PW, SECRETS, USER, Page, quick, raw, real_run, vault  # noqa: F401  (fixtures)

from deja_browser import bitwarden as bw
from deja_browser import browser, client, config
from deja_browser import bw_rotate as R

HOST = "forum.example.com"
H1 = {"lastUsedDate": "2025-05-05T00:00:00.000Z", "password": "older-pass-1"}


class Field:
    def __init__(self, page, i):
        self.page, self.i, self.value = page, i, ""

    def as_element(self):
        return self

    def evaluate(self, js, *a):
        if js == bw._JS_GET:
            return self.page.get()
        if js == bw._JS_ACTIONS:
            return [self.page.action] if self.page.action else []
        if js == bw._JS_PLACE:
            return self.page.place()
        if js == bw._JS_FITS:
            assert self.i, "the current password is not held to the rules for new ones"
            return self.page.misfit
        assert js == bw._JS_HOLDS
        return self.value == a[0]

    def fill(self, value, timeout=None):
        self.page.on_fill(value)
        self.value = value[:self.page.keeps]


class Change:
    """A change-password form: current, new, confirmation."""
    name, action, misfit, keeps = "Change password", "", None, None

    def __init__(self, url=f"https://{HOST}/settings/password", fields=3):
        self.url, self.fields, self.cleared = url, [Field(self, i) for i in range(fields)], []

    get = staticmethod(lambda: False)
    place = staticmethod(lambda: "form")

    def on_fill(self, value):
        pass

    def title(self):
        return self.name

    def goto(self, url):
        self.url = url

    def evaluate(self, js, *a):
        if js == R._JS_COUNT:
            return {"n": len(self.fields), "why": None if self.fields else "no password field"}
        assert js == bw._JS_CLEAR
        self.cleared.append(a[0])
        for f in self.fields:
            f.value = ""

    def evaluate_handle(self, js, i):
        assert js == R._JS_FIELD
        return self.fields[i]

    @property
    def typed(self):
        return [f.value for f in self.fields]


class Site(Page):
    """The log-in page of a site that takes one password."""
    def __init__(self, takes, **kw):
        super().__init__(f"https://{HOST}/login", **kw)
        self.takes = takes

    def evaluate(self, js, *a):
        if js == bw._JS_CLEAR:
            return None
        return super().evaluate(js, *a)

    @property
    def after(self):
        ok = any(k == "password" and v == self.takes() for k, v, _ in self.filled)
        return self.right if ok else "form"

    @after.setter
    def after(self, v):
        self.right = v


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(bw.time, "sleep", lambda s: None)


@pytest.fixture
def it(vault, tmp_path, monkeypatch):       # noqa: F811
    path = tmp_path / "vault.json"
    vault.set([raw(passwordHistory=[H1], fields=[{"name": "k", "value": "hidden-value-9", "type": 1}]), raw("Other", id="item-2")])

    class It:
        def file(self):
            return json.loads(path.read_text(encoding="utf-8"))

        def raw(self, id="item-1"):
            return next(i for i in self.file()["items"] if i["id"] == id)

        def change(self, **kw):
            path.write_text(json.dumps({**self.file(), **kw}), encoding="utf-8")

        def edit(self, **login):
            f = self.file()
            next(i for i in f["items"] if i["id"] == "item-1")["login"].update(login)
            path.write_text(json.dumps(f), encoding="utf-8")

        def now(self):
            return self.raw()["login"]["password"]

        def history(self):
            return [h["password"] for h in self.raw().get("passwordHistory") or []]

        def commands(self):
            return [c["args"][0] for c in vault.calls()]

        def both(self, new):
            """Old and new can be found in the item, and nothing else about it is different."""
            r = self.raw()
            assert {PW, new} <= {self.now(), *self.history()}, (self.now(), self.history())
            self.rest_untouched(r)

        def rest_untouched(self, r=None):
            assert strip(r or self.raw()) == strip(before) and self.raw("item-2") == other and len(self.file()["items"]) == 2

        def stage(self):
            return {k: m["stage"] for k, m in bw._rotating().items()}

        def later(self):
            bw._rotating(lambda r: [m.update(at="2026-01-01T00:00:00+00:00") for m in r.values()])

        def login(self, page, monkeypatch=monkeypatch):
            """What cmd_login does, without the browser."""
            monkeypatch.setattr(bw, "login_in_new_tab", lambda name, address=None, check=None: bw.login(name, lambda i: page, check))
    me = It()
    before, other = copy.deepcopy(me.raw()), copy.deepcopy(me.raw("item-2"))
    return me


def strip(r):
    r = copy.deepcopy(r)
    for k in ("passwordHistory", "revisionDate"):
        r.pop(k, None)
    for k in ("password", "passwordRevisionDate"):
        r["login"].pop(k, None)
    return r


def prepare(page=None, name="Forum", **kw):
    return R.prepare(name, lambda: page or Change(), **kw)


def nothing_changed(out, page, it, result="refused"):
    assert not out["ok"] and out["result"] == result and it.now() == PW and it.history() == ["older-pass-1"] and not any(page.typed), out
    it.rest_untouched()


# ---------- the normal run ----------

@pytest.mark.parametrize("fields", [2, 3])
def test_saved_with_the_old_one_kept_then_locked_then_typed(vault, it, capfd, fields):       # noqa: F811
    page, seen, marked = Change(fields=fields), [], []
    page.on_fill = lambda v: seen.append((vault.state(), it.now() != PW, PW in it.history(), len(marked), it.stage()["item-1"]))
    out = prepare(page, mark=lambda p: marked.append(p))
    print(out)
    new = it.now()
    assert out == {"ok": True, "item": "Forum", "host": HOST, "result": "ok", "id": "item-1", "fields": fields}
    assert seen == [("locked", True, True, 2, "typing")] * fields
    assert page.typed == [PW] + [new] * (fields - 1) and len(new) == 20 and page.cleared == []
    assert it.history() == [PW, "older-pass-1"] and it.stage() == {"item-1": "typed"}
    it.both(new)
    everything = json.dumps(vault.calls()) + vault.files() + "".join(capfd.readouterr())
    for s in (new, PW, USER, "older-pass-1", "SESSION-KEY", *SECRETS.values()):
        assert s not in everything
    assert [c for c in vault.calls() if c["args"][0] == "edit"] == [{"args": ["edit", "item", "item-1"], "session": True, "stdin": True}]


def test_the_whole_way(vault, it, capfd):       # noqa: F811
    page = Change()
    assert prepare(page)["ok"]
    new = it.now()
    assert bw.login("Forum", lambda i: pytest.fail("half done"))["result"] == "refused"
    it.login(Site(lambda: page.typed[1]))
    out = R.confirm("Forum")
    assert out["ok"] and "finished" in out["note"] and bw._rotating() == {} and bw._holds() == {}
    assert R.status() == {"ok": True, "half_done": []}
    assert bw.login("Forum", lambda i: Site(lambda: new))["ok"] and it.commands().count("edit") == 1
    assert new not in json.dumps(out) + vault.files() + "".join(capfd.readouterr())


def test_the_site_kept_the_old_one(vault, it):       # noqa: F811
    prepare()
    new = it.now()
    site = Site(lambda: PW)
    it.login(site)
    out = R.confirm("item-1")
    assert out["result"] == "failed" and "--restore" in out["note"] and it.stage() == {"item-1": "typed"} and it.now() == new
    back = R.restore("Forum")
    assert back["ok"] and it.now() == PW and it.history()[:2] == [new, PW] and bw._rotating() == {}
    it.both(new)
    assert bw.login("Forum", lambda i: Site(lambda: PW))["ok"]          # the hold went with the edit
    assert prepare()["ok"] and it.now() not in (PW, new)


@pytest.mark.parametrize("wall", ["two-step verification", "a CAPTCHA (hcaptcha)"])
def test_a_person_finishes_the_login(vault, it, wall):       # noqa: F811
    prepare()
    new = it.now()
    it.login(Site(lambda: new, after=wall))
    out = R.confirm("Forum")
    assert out["result"] == "stopped" and "--accept" in out["note"] and it.stage() == {"item-1": "typed"}
    it.both(new)
    assert R.accept("Forum")["ok"] and bw._rotating() == bw._holds() == {} and it.now() == new
    assert R.accept("Forum")["result"] == "refused"


def test_still_logged_in_proves_nothing(vault, it):       # noqa: F811
    prepare()
    page = Site(lambda: it.now())
    page.shows = ["log-out"]
    it.login(page)
    out = R.confirm("Forum")
    assert out["result"] == "refused" and "log out" in out["reason"] and page.submits == 0 and it.stage() == {"item-1": "typed"}


# ---------- only the password, only one item, no way to delete ----------

def test_the_module_can_only_edit_an_item():
    src = open(R.__file__, encoding="utf-8").read()
    calls = re.findall(r'bw\.(?:run|json)\(\s*"([\w-]+)"(?:, "([\w-]+)")?', src)
    assert set(calls) == {("sync", "--force"), ("get", "item"), ("edit", "item")} and calls.count(("edit", "item")) == 1
    assert not re.search(r'"(delete|move|create|share)"', src)


def test_one_at_a_time(vault, it):       # noqa: F811
    prepare()
    new, page = it.now(), Change()
    for name in ("Forum", "Other"):
        out = prepare(page, name=name)
        assert out["result"] == "refused" and "one password change at a time" in out["reason"] and not any(page.typed)
    assert it.now() == new
    it.rest_untouched()


def test_two_processes(vault, it):       # noqa: F811
    inner = []

    def page_for():
        inner.append(prepare())
        return Change()
    assert R.prepare("Forum", page_for)["ok"] and inner[0]["result"] == "refused" and "running" in inner[0]["reason"]


# ---------- stopped at every point ----------

def killed(monkeypatch, command, nth, after):
    """Ctrl-C right before / after the nth call of a bw command."""
    run, n = bw.Bw.run, [0]

    def boom(self, *a, **kw):
        if a[0] == command:
            n[0] += 1
            if n[0] == nth and not after:
                raise KeyboardInterrupt
        out = run(self, *a, **kw)
        if a[0] == command and n[0] == nth:
            raise KeyboardInterrupt
        return out
    monkeypatch.setattr(bw.Bw, "run", boom)
    return lambda: monkeypatch.setattr(bw.Bw, "run", run)


@pytest.mark.parametrize("command,nth,after,has", [
    ("unlock", 1, True, None), ("sync", 1, True, None), ("list", 3, True, None), ("get", 1, False, None), ("get", 1, True, None),
    ("edit", 1, False, "old"), ("edit", 1, True, "new"), ("sync", 2, False, "new"), ("sync", 2, True, "new"), ("get", 2, True, "new"),
    ("lock", 1, False, "new"), ("lock", 1, True, "new")])
def test_killed_in_step_one(vault, it, monkeypatch, command, nth, after, has):       # noqa: F811
    page, undo = Change(), killed(monkeypatch, command, nth, after)
    with pytest.raises(KeyboardInterrupt):
        prepare(page)
    undo()
    assert not any(page.typed) and (vault.state() == "locked" or (command, after) == ("lock", False))
    it.rest_untouched()
    st = R.status()["half_done"]
    if has is None:
        assert st == [] and it.now() == PW and prepare()["ok"]
        return
    [s] = st
    assert s["bitwarden_has"] == has and "--restore" in s["next"] if has == "new" else "still arrive" in s["next"]
    new = it.now()
    assert (new == PW) == (has == "old") and PW in {new, *it.history()}
    assert R.confirm("Forum")["result"] == "refused"         # never typed: nothing to confirm
    if has == "old":
        assert R.restore("Forum")["result"] == "refused" and prepare()["result"] == "refused"     # it may still arrive
        it.later()
    assert R.restore("Forum")["ok"] and it.now() == PW and bw._rotating() == {}
    it.both(new)
    assert prepare()["ok"]


@pytest.mark.parametrize("field", [0, 1, 2])
def test_killed_while_typing(vault, it, field):       # noqa: F811
    page, n = Change(), []

    def boom(v):
        n.append(v)
        if len(n) == field + 1:
            raise KeyboardInterrupt
    page.on_fill = boom
    with pytest.raises(KeyboardInterrupt):
        prepare(page)
    new = it.now()
    it.both(new)
    assert not any(page.typed) and set(page.cleared) == {PW, new} and vault.state() == "locked"
    [s] = R.status()["half_done"]
    assert s["bitwarden_has"] == "new" and s["stage"] == "typing" and "--confirm" in s["next"] and "--restore" in s["next"]
    assert R.restore("Forum")["ok"] and it.now() == PW


@pytest.mark.parametrize("command,nth,after,has", [
    ("list", 3, True, "new"), ("get", 1, True, "new"), ("edit", 1, False, "new"), ("edit", 1, True, "old"), ("sync", 2, True, "old"),
    ("get", 2, True, "old"), ("lock", 1, True, "old")])
def test_killed_while_restoring(vault, it, monkeypatch, command, nth, after, has):       # noqa: F811
    prepare()
    new, undo = it.now(), killed(monkeypatch, command, nth, after)
    with pytest.raises(KeyboardInterrupt):
        R.restore("Forum")
    undo()
    it.both(new)
    [s] = R.status()["half_done"]
    assert s["bitwarden_has"] == has and "--restore" in s["next"]
    assert R.restore("Forum")["ok"] and it.now() == PW and bw._rotating() == {}
    it.both(new)
    assert prepare()["ok"]


def test_killed_twice(vault, it, monkeypatch):       # noqa: F811
    """Before step one could note which password is the old one, and again right after the restoring edit."""
    undo = killed(monkeypatch, "edit", 1, True)
    with pytest.raises(KeyboardInterrupt):
        prepare()
    undo()
    new, undo = it.now(), killed(monkeypatch, "edit", 1, True)
    with pytest.raises(KeyboardInterrupt):
        R.restore("Forum")
    undo()
    it.both(new)
    assert it.now() == PW != new and R.status()["half_done"][0]["bitwarden_has"] == "old"
    assert R.restore("Forum")["ok"] and it.now() == PW and bw._rotating() == {}


KILLED = """import sys, os
sys.path[:0] = [{src!r}, {fixtures!r}]
from deja_browser import bitwarden as bw, config
config.CONFIG = {{"bitwarden": {{"shared_folder": "agent"}}}}
with bw._one_at_a_time():
    print("held", flush=True)
    sys.stdin.readline()
    os._exit(9)
"""


def test_a_killed_process_does_not_keep_the_lock(vault, it):       # noqa: F811
    """No clean-up ran: --status has to answer at once, not after some waiting time."""
    prepare()
    src = Path(bw.__file__).parents[1]
    code = KILLED.format(src=str(src), fixtures=str(Path(__file__).parent / "fixtures"))
    p = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline().strip() == "held"
    assert "running" in R.status()["error"] and "running" in R.restore("Forum")["reason"]      # alive: refused
    p.communicate("\n", timeout=30)
    assert p.returncode == 9
    assert R.status()["half_done"][0]["bitwarden_has"] == "new" and R.restore("Forum")["ok"]


@pytest.mark.parametrize("given", [True, False])
def test_status_after_a_stopped_restore_knows_whether_the_site_got_it(vault, it, monkeypatch, given):       # noqa: F811
    page = Change()
    if not given:
        page.keeps = 5
    prepare(page)
    undo = killed(monkeypatch, "edit", 1, False)
    with pytest.raises(KeyboardInterrupt):
        R.restore("Forum")
    undo()
    [s] = R.status()["half_done"]
    assert ("never given" in s["next"]) != given and ("may have taken" in s["next"]) == given and "--restore" in s["next"]


@pytest.mark.parametrize("act", ["restore", "confirm", "accept"])
def test_the_name_that_began_it_also_ends_it(vault, it, act):       # noqa: F811
    """An item name with the account in it is shown masked, but the user's own name for it keeps working."""
    vault.set([raw(f"Forum {USER}")])
    assert prepare(name=f"Forum {USER}")["ok"]
    new = it.now()
    it.login(Site(lambda: new))
    out = getattr(R, act)(f"Forum {USER}")
    assert out["ok"] and out["item"] == "Forum ***" and bw._rotating() == {} and USER not in json.dumps(out) + vault.files()


def test_killed_after_the_confirming_login(vault, it, monkeypatch):       # noqa: F811
    prepare()
    new, drop = it.now(), R._drop
    it.login(Site(lambda: new))
    monkeypatch.setattr(R, "_drop", lambda k: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        R.confirm("Forum")
    monkeypatch.setattr(R, "_drop", drop)
    it.both(new)
    assert R.status()["half_done"][0]["bitwarden_has"] == "new"
    it.login(Site(lambda: new))
    assert R.confirm("Forum")["ok"] and bw._rotating() == {} and it.now() == new


def test_a_password_the_user_set_meanwhile(vault, it):       # noqa: F811
    prepare()
    new = it.now()
    r = it.raw()
    it.edit(password="Users-own-1", passwordRevisionDate="2027-05-05T00:00:00.000Z")
    f = it.file()
    f["items"][0]["passwordHistory"] = [{"lastUsedDate": "2027-05-05T00:00:00.000Z", "password": new}, *r["passwordHistory"]]
    it.change(**f)
    [s] = R.status()["half_done"]
    assert s["bitwarden_has"] == "changed" and "--accept" in s["next"]
    assert R.restore("Forum")["result"] == R.confirm("Forum")["result"] == "refused" and it.now() == "Users-own-1"
    assert R.accept("Forum")["ok"] and it.now() == "Users-own-1" and bw._rotating() == {}


def test_the_item_left_the_folder(vault, it):       # noqa: F811
    prepare()
    it.change(items=[it.raw("item-2")])
    assert R.status()["half_done"][0]["bitwarden_has"] == "gone" and R.restore("Forum")["result"] == "refused"
    assert R.accept("Forum")["ok"] and bw._rotating() == {}


# ---------- Bitwarden does not answer, or does something else ----------

@pytest.mark.parametrize("how", ["late", "error-saved"])
def test_no_answer_but_saved(vault, it, monkeypatch, how):       # noqa: F811
    monkeypatch.setenv("FAKE_BW_EDIT", how)
    page = Change()
    assert prepare(page)["ok"] and page.typed == [PW, it.now(), it.now()] and it.commands().count("edit") == 1
    assert R.restore("Forum")["ok"] and it.now() == PW


def test_no_answer_and_not_there(vault, it, monkeypatch):       # noqa: F811
    monkeypatch.setenv("FAKE_BW_EDIT", "lost")
    page = Change()
    nothing_changed(prepare(page), page, it, "unknown")
    monkeypatch.setenv("FAKE_BW_EDIT", "")
    assert "still arrive" in R.status()["half_done"][0]["next"]
    nothing_changed(prepare(page), page, it)
    assert R.accept("Forum")["result"] == "refused"
    it.later()
    assert prepare(page)["ok"]


@pytest.mark.parametrize("how,undone", [("no-history", True), ("drops", True), ("drops-always", False)])
def test_bitwarden_changes_more_than_asked(vault, it, monkeypatch, how, undone):       # noqa: F811
    monkeypatch.setenv("FAKE_BW_EDIT", how)
    page = Change()
    out = prepare(page)
    assert not any(page.typed) and it.now() == PW and vault.state() == "locked"
    assert out["result"] == ("refused" if undone else "unknown") and ("undone" in out["reason"])
    if undone:
        it.rest_untouched()
        assert bw._rotating() == {}
    else:
        assert "item-1" in out["reason"] and "notes" in out["reason"] and bw._rotating()


def test_bitwarden_saves_another_password(vault, it, monkeypatch):       # noqa: F811
    monkeypatch.setenv("FAKE_BW_EDIT", "changed")
    page = Change()
    out = prepare(page)
    assert out["result"] == "unknown" and not any(page.typed) and PW in it.history()
    monkeypatch.setenv("FAKE_BW_EDIT", "")
    assert R.restore("Forum")["ok"] and it.now() == PW


@pytest.mark.parametrize("flags", [True, False])
def test_view_items_only(vault, it, flags, capfd):       # noqa: F811
    it.change(collections=[{"id": "col-1", "name": "agent", "organizationId": "org-1", "readOnly": True}], no_flags=not flags)
    page = Change()
    out = prepare(page)
    nothing_changed(out, page, it)
    assert "'Edit items'" in out["reason"] and bw._rotating() == {} and PW not in json.dumps(out) + "".join(capfd.readouterr())


@pytest.mark.parametrize("fail", ["unlock", "list", "get", "edit", "lock"])
def test_cli_failure(vault, it, monkeypatch, fail, capfd):       # noqa: F811
    monkeypatch.setenv("FAKE_BW_FAIL", fail)
    page = Change()
    out = prepare(page)
    if fail != "lock":          # a failed lock becomes a log-out: all is well
        nothing_changed(out, page, it)
        assert bw._rotating() == {} and "Edit access" not in out["reason"]
    assert out["ok"] == (fail == "lock") and vault.state() in ("locked", "unauthenticated")
    assert PW not in json.dumps(out) + vault.files() + "".join(capfd.readouterr())


def test_sync_fails_after_the_edit(vault, it, monkeypatch):       # noqa: F811
    run = bw.Bw.run

    def flaky(self, *a, **kw):
        if a == ("sync", "--force"):
            raise bw.BwError("bw sync failed (exit 1)")
        return run(self, *a, **kw)
    monkeypatch.setattr(bw.Bw, "run", flaky)
    page = Change()
    out = prepare(page)
    assert out["result"] == "unknown" and not any(page.typed) and "--status" in out["reason"]
    monkeypatch.setattr(bw.Bw, "run", run)
    it.both(it.now())
    assert R.status()["half_done"][0]["bitwarden_has"] == "new" and R.restore("Forum")["ok"] and it.now() == PW


def test_a_full_history_keeps_the_old_one(vault, it):       # noqa: F811
    f = it.file()
    f["items"][0]["passwordHistory"] = [{"lastUsedDate": f"2025-0{9 - i}-01T00:00:00.000Z", "password": f"older-{i}"} for i in range(5)]
    it.change(**f)
    assert prepare()["ok"] and it.history() == [PW, "older-0", "older-1", "older-2", "older-3"]
    new = it.now()
    assert R.restore("Forum")["ok"] and it.now() == PW and it.history()[:2] == [new, PW]


def test_with_a_real_child_process(vault, it, monkeypatch, capfd):       # noqa: F811
    monkeypatch.setattr(bw.subprocess, "run", real_run)
    page = Change()
    out = prepare(page)
    new = it.now()
    assert out["ok"] and page.typed == [PW, new, new] and R.restore("Forum")["ok"] and it.now() == PW
    text = json.dumps(out) + "".join(capfd.readouterr()) + json.dumps(vault.calls()) + vault.files()
    assert new not in text and PW not in text


# ---------- refused before anything is saved ----------

@pytest.mark.parametrize("url", ["https://evil.test/settings", f"http://{HOST}/x", f"https://a.{HOST}/", "https://example.com/",
                                 f"https://{HOST}:8443/", f"https://{HOST}.evil.test/", "about:blank", "https://www.paypal.com/x"])
def test_another_address(vault, it, url):       # noqa: F811
    page = Change(url)
    nothing_changed(prepare(page), page, it)
    assert bw._rotating() == {}


@pytest.mark.parametrize("attr,value,word", [
    ("name", "某某商業銀行", "title"), ("action", "https://evil.test/x", "another site"), ("action", f"http://{HOST}/x", "https"),
    ("get", lambda: True, "GET"), ("misfit", "takes at most 12 characters", "--length"), ("fields", [], "no password field")])
def test_forms_that_are_not_filled(vault, it, attr, value, word):       # noqa: F811
    page = Change()
    setattr(page, attr, value)
    out = prepare(page)
    nothing_changed(out, page, it)
    assert word in out["reason"] and vault.calls() == []        # looked at before the vault is opened


def test_a_captcha_on_the_page(vault, it, monkeypatch):       # noqa: F811
    from deja_browser import recipe
    monkeypatch.setattr(recipe, "challenge", lambda page: "hcaptcha")
    page = Change()
    out = prepare(page)
    nothing_changed(out, page, it)
    assert "CAPTCHA" in out["reason"] and vault.calls() == []


@pytest.mark.parametrize("item,word", [
    (raw("某某醫院"), "never"), (raw("Forum", ("https://forum.example.com", "https://www.esunbank.com.tw")), "never"),
    (raw(login={"username": USER, "password": PW, "totp": "SEED", "uris": [{"uri": f"https://{HOST}"}]}), "two-step"),
    (raw(login={"username": USER, "password": PW, "fido2Credentials": [{"credentialId": "x"}], "uris": [{"uri": f"https://{HOST}"}]}), "passkey"),
    (raw(login={"username": USER, "password": None, "uris": [{"uri": f"https://{HOST}"}]}), "no password")])
def test_items_that_are_not_changed(vault, it, item, word):       # noqa: F811
    vault.set([item])
    page = Change()
    out = prepare(page, name="item-1")
    assert out["result"] == "refused" and word in out["reason"] and it.raw() == item and not any(page.typed) and bw._rotating() == {}


def test_an_item_on_hold(vault, it):       # noqa: F811
    assert bw.login("Forum", lambda i: Site(lambda: "something else"))["result"] == "failed"
    page = Change()
    nothing_changed(prepare(page), page, it)


@pytest.mark.parametrize("kw", [{"length": 7}, {"length": 129}, {"kinds": ("digits",)}, {"kinds": ("lower", "emoji")}, {"name": "Nope"}])
def test_bad_arguments(vault, it, kw):       # noqa: F811
    page = Change()
    nothing_changed(prepare(page, **kw), page, it)


@pytest.mark.parametrize("act", [prepare, lambda: R.restore("Forum"), lambda: R.accept("Forum")])
def test_debug_logging(vault, it, monkeypatch, act):       # noqa: F811
    monkeypatch.setenv("DEBUG", "pw:api")
    assert "DEBUG" in act()["reason"] and vault.calls() == []


@pytest.mark.parametrize("change", [
    {"url": "https://evil.test/"}, {"get": lambda: True}, {"action": "https://evil.test/"}, {"place": lambda: "gone"}, {"keeps": 5},
    {"url": f"https://{HOST}/settings?leak"}])
def test_a_page_that_changes_while_it_is_typed_into(vault, it, change):       # noqa: F811
    page = Change()

    def swap(value):
        for k, v in change.items():
            setattr(page, k, v.replace("leak", "p=" + value) if isinstance(v, str) else v)
    page.on_fill = swap
    out = prepare(page)
    new = it.now()
    it.both(new)
    assert out["result"] == "saved_not_typed" and "--restore" in out["reason"] and it.stage() == {"item-1": "not_typed"}
    assert not any(page.typed) and set(page.cleared) == {PW, new}
    assert not {PW, new} & set(re.split(r"[=\s\"]", json.dumps(out) + page.url))
    assert R.confirm("Forum")["result"] == "refused" and R.restore("Forum")["ok"] and it.now() == PW


def test_a_typing_error_does_not_quote_a_password(vault, it):       # noqa: F811
    page = Change()
    page.on_fill = lambda v: (_ for _ in ()).throw(RuntimeError(f'Call log: fill("{v}")'))
    text = json.dumps(prepare(page)) + vault.files()
    assert "saved_not_typed" in text and it.now() not in text and PW not in text


# ---------- the command ----------

@pytest.mark.parametrize("args", [["Forum"], ["Forum", "--confirm"], ["Forum", "--restore"], ["Forum", "--accept"], ["--status"]])
def test_off_by_default(vault, monkeypatch, args):       # noqa: F811
    monkeypatch.setattr(config, "CONFIG", {})
    out = R.cmd_rotate(args)
    assert not out["ok"] and "off" in out.get("reason", out.get("error")) and vault.calls() == []


def test_status_without_anything_open_does_not_unlock(vault):       # noqa: F811
    assert R.cmd_rotate(["--status"]) == {"ok": True, "half_done": []} and vault.calls() == []


@pytest.mark.parametrize("borrowed", [False, True])
def test_command_uses_the_open_tab(vault, it, monkeypatch, borrowed):       # noqa: F811
    page, marked, asked = Change(), [], []
    monkeypatch.setattr(client, "enabled", lambda: True)
    monkeypatch.setattr(client, "call", lambda *a: asked.append((a, all(page.typed))))
    monkeypatch.setattr(browser, "_ctx", lambda: None)
    monkeypatch.setattr(browser, "_current", lambda ctx, s: page if s == "chg" else pytest.fail(s))
    monkeypatch.setattr(browser, "is_borrowed", lambda s, p: borrowed)
    monkeypatch.setattr(browser, "mark_private", lambda s, p: marked.append((s, p)))
    out = R.cmd_rotate(["Forum", "--session", "chg", "--length", "12", "--chars", "lower,digits"])
    assert out["ok"] != borrowed and asked == ([] if borrowed else [(("evaluate", {"code": "0"}, "chg"), True)])
    if not borrowed:
        assert re.fullmatch(r"[a-z0-9]{12}", page.typed[1]) and marked == [("chg", page)] * 2 and "NOT submitted" in out["note"]
        assert R.cmd_rotate(["Forum", "--restore"])["ok"] and it.now() == PW
