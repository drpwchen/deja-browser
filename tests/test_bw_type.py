# -*- coding: utf-8 -*-
"""bw-type: the agent names the boxes, the secret goes only to its own site and into no reply. Fake bw, fake aac, fake page.
In a real browser: bench/bitwarden/e2e_type.py."""
import json
import sys
from pathlib import Path

import pytest
from test_bitwarden import PW, SECRETS, USER, raw, real_run, vault  # noqa: F401  (fixtures)

from deja_browser import bitwarden as bw
from deja_browser import bw_type as T
from deja_browser import clihelp, config, recipe

URL = "https://forum.example.com/login"
BOTH = [("username", "#u"), ("password", "#p")]


class Box:
    def __init__(self, page, sel):
        self.page, self.sel, self.value = page, sel, ""

    def evaluate(self, js, *a):
        p = self.page
        if js == T._JS_BOX:
            return p.wrong.get(self.sel)
        if js == bw._JS_GET:
            return p.get
        if js == bw._JS_ACTIONS:
            return [p.action] if p.action else []
        if "defaultValue" in js:
            self.value = ""
            return None
        assert js == bw._JS_HOLDS
        return self.value == a[0]

    def fill(self, value, timeout=None):
        if self.sel in self.page.stuck:
            raise RuntimeError(f'Call log: fill("{value}")')
        self.value = value[:self.page.keeps]
        self.page.log.append((self.sel, value, len(self.page.marked)))
        if self.page.moves:
            self.page.url = self.page.moves


class Login:
    def __init__(self, url=URL, title="Sign in", **kw):
        self.url, self._title, self.log, self.marked, self.wiped = url, title, [], [], []
        self.wrong, self.get, self.action, self.stuck, self.keeps, self.moves, self.n = {}, False, None, (), None, None, 1
        self.__dict__.update(kw)
        self.boxes = {}

    def title(self):
        return self._title

    def locator(self, sel):
        page = self

        class L:
            def count(self):
                return page.n

            def element_handle(self, timeout=None):
                return page.boxes.setdefault(sel, Box(page, sel))
        return L()

    def evaluate(self, js, *a):
        assert js == bw._JS_CLEAR
        self.wiped.append(a[0])


def go(page, targets=BOTH, **kw):
    return T.type_in(targets, lambda t: (page, t), mark=page.marked.append, **kw)


def untouched(out, page, why):
    assert not out["ok"] and out["result"] == "refused" and why in out["reason"] and page.log == [], out
    return True


def test_typed_after_locking_and_marking_and_shown_nowhere(vault, capfd):       # noqa: F811
    page = Login()
    out = go(page)
    assert out["ok"] and out["typed"] == ["username", "password"] and page.log == [("#u", USER, 1), ("#p", PW, 1)]
    assert vault.state() == "locked"
    everything = json.dumps(out) + json.dumps(vault.calls()) + vault.files() + "".join(capfd.readouterr())
    assert not any(s in everything for s in (PW, USER, *SECRETS.values()))


def test_one_field_at_a_time_over_two_pages(vault):       # noqa: F811
    a, b = Login(), Login("https://sso.example.com/step2")      # another host of the same site
    assert go(a, BOTH[:1])["ok"] and go(b, BOTH[1:])["ok"]
    assert [x[1] for x in a.log + b.log] == [USER, PW]


def test_a_code(vault):       # noqa: F811
    vault.set([raw(login={"username": USER, "password": PW, "totp": "SEED", "uris": [{"uri": URL}]})])
    page = Login()
    out = go(page, [("totp", "#t")])
    assert out["ok"] and page.log == [("#t", "123456", 1)] and "123456" not in json.dumps(out) + vault.files()
    vault.set([raw()])
    untouched(go(p := Login(), [("totp", "#t")]), p, "no totp")


@pytest.mark.parametrize("page,why", [
    (Login("http://forum.example.com/login"), "https"), (Login("https://forum.example.evil.test/login"), "0 items"),
    (Login("https://www.esunbank.com.tw/"), "bank"), (Login(title="某某商業銀行"), "bank"),
    (Login(get=True), "GET"), (Login(action="https://evil.test/x"), "another site"), (Login(n=2), "2 elements"),
    (Login(wrong={"#p": "is not a password box"}), "not a password box")])
def test_refused_with_nothing_typed(vault, page, why):       # noqa: F811
    page.log, page.marked = [], []
    untouched(go(page), page, why)


def test_the_item_named_must_be_for_this_site(vault):       # noqa: F811
    untouched(go(p := Login("https://other.example.org/login"), name="Forum"), p, "not an address registered")
    vault.set([raw(), raw("Second", id="item-2")])
    untouched(go(p := Login()), p, "Second (item-2)")
    assert go(Login(), name="item-2")["ok"]


@pytest.mark.parametrize("kw", [{"stuck": ("#p",)}, {"keeps": 5}, {"moves": "https://evil.test/"}])
def test_the_page_interferes(vault, kw):       # noqa: F811
    page = Login(**kw)
    out = go(page)
    assert out["result"] == "refused" and PW in page.wiped and PW not in json.dumps(out)
    assert not any(b.value for b in page.boxes.values())
    if "moves" in kw:
        assert [s for s, *_ in page.log] == ["#u"]


def test_three_times_then_a_pause_shared_with_bw_login(vault):       # noqa: F811
    for _ in range(bw.TRIES):
        assert go(Login())["ok"]
    untouched(go(p := Login()), p, "3 times")
    assert go(Login(), BOTH[:1])["ok"]      # the account name alone locks nobody out


@pytest.mark.parametrize("targets", [[], [("pin", "#x")], [("password", "#a"), ("password", "#b")]])
def test_unknown_fields(vault, targets):       # noqa: F811
    untouched(go(p := Login(), targets), p, "--field")
    assert vault.calls() == []


def test_off_until_configured(vault, monkeypatch):       # noqa: F811
    monkeypatch.setattr(config, "CONFIG", {})
    untouched(go(p := Login()), p, "off")
    assert vault.files() == ""


# ---------- Agent Access ----------

@pytest.fixture
def aac(vault, tmp_path, monkeypatch):       # noqa: F811
    args = tmp_path / "aac-args.txt"
    args.write_text("")
    monkeypatch.setenv("FAKE_AAC_ARGS", str(args))
    monkeypatch.setattr(config, "CONFIG", {"bitwarden": {"agent_access": [sys.executable, str(Path(__file__).parent / "fixtures" / "fake_aac.py")]}})
    monkeypatch.setattr(T.subprocess, "run", real_run)

    def says(rc=0, uri=URL, **cred):
        monkeypatch.setenv("FAKE_AAC_RC", str(rc))
        monkeypatch.setenv("FAKE_AAC", json.dumps({"success": not rc, "credential": {"username": USER, "password": PW, "uri": uri, "notes": "private", **cred}}))
    says()
    return type("A", (), {"says": staticmethod(says), "args": staticmethod(args.read_text)})


def test_agent_access(vault, aac, capfd):       # noqa: F811
    page = Login()
    out = go(page)
    assert out["ok"] and out["item"] == "forum.example.com" and [v for _, v, _ in page.log] == [USER, PW]
    assert aac.args().startswith("connect --domain forum.example.com --output json") and vault.calls() == []
    everything = json.dumps(out) + aac.args() + vault.files() + "".join(capfd.readouterr())
    assert not any(s in everything for s in (PW, USER, "private"))


@pytest.mark.parametrize("rc,why", [(2, "could not connect"), (4, "said no"), (1, "exit 1")])
def test_agent_access_says_no(aac, rc, why):
    aac.says(rc)
    out = untouched(go(p := Login()), p, why)
    assert out


def test_agent_access_answers_for_another_site(aac):
    aac.says(uri="https://other.example.org/")
    untouched(go(p := Login()), p, "not an address registered")
    aac.says(uri="https://www.esunbank.com.tw/")
    untouched(go(p := Login()), p, "bank")


def test_nobody_is_asked_for_a_page_that_is_refused_anyway(aac):
    for page in (Login("http://forum.example.com/"), Login("https://www.esunbank.com.tw/"), Login(n=0)):
        assert not go(page)["ok"]
    assert aac.args() == ""


def test_agent_access_not_installed(aac, monkeypatch):
    monkeypatch.setattr(config, "CONFIG", {"bitwarden": {"agent_access": "no-such-aac-program"}})
    untouched(go(p := Login()), p, "not installed")


def test_which_source(vault, aac, monkeypatch):       # noqa: F811
    assert T.source() == "agent-access"
    monkeypatch.setattr(config, "CONFIG", {"bitwarden": {"shared_folder": "x", "agent_access": True}})
    assert T.source() == "shared-folder" and T.source("agent-access") == "agent-access" and T._aac_command() == ["aac"]
    monkeypatch.setattr(config, "CONFIG", {"bitwarden": {"shared_folder": "x"}})
    with pytest.raises(bw.LoginStop):
        T.source("agent-access")


def test_known_to_the_command_line():
    assert "bw-type" in clihelp.RECIPE_COMMANDS and "bw-type" in recipe.ON_FILLED and "bw-type --session" in clihelp.recipe_help("bw-type")[0]
