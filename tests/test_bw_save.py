# -*- coding: utf-8 -*-
"""bw-save: only adds, never twice, password saved before it is typed and shown nowhere, always locked.
Fake bw (fixtures/fake_bw.py), fake page: no Bitwarden, no browser, no network. The form-picking script itself
runs in a real browser in bench/bitwarden/e2e_save.py."""
import json
import re
import string

import pytest
from test_bitwarden import SECRETS, Page, quick, raw, real_run, vault  # noqa: F401  (fixtures)

from deja_browser import bitwarden as bw
from deja_browser import browser, client, config

HOST, ACCOUNT = "new.example.com", "carol-account"
OTHERS = {"status", "login", "unlock", "sync", "list", "lock"}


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
            return self.page.misfit
        assert js == bw._JS_HOLDS
        return self.value == a[0]

    def fill(self, value, timeout=None):
        self.page.on_fill(value)
        self.value = value[:self.page.keeps]


class SignUp:
    """A sign-up form with two password fields."""
    name, action, misfit, keeps = "Create account", "", None, None

    def __init__(self, url=f"https://{HOST}/register", fields=2):
        self.url, self.fields, self.cleared = url, [Field(self, i) for i in range(fields)], None

    get = staticmethod(lambda: False)
    place = staticmethod(lambda: "form")

    def on_fill(self, value):
        pass

    def title(self):
        return self.name

    def goto(self, url):
        self.url = url

    def evaluate(self, js, *a):
        if js == bw._JS_SIGNUP:
            return {"n": len(self.fields), "why": None if self.fields else "no password field"}
        assert js == bw._JS_CLEAR
        self.cleared = a[0]
        for f in self.fields:
            f.value = ""

    def evaluate_handle(self, js, i):
        assert js == bw._JS_NEW_PASSWORD
        return self.fields[i]

    @property
    def typed(self):
        return [f.value for f in self.fields]


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(bw.time, "sleep", lambda s: None)


@pytest.fixture
def new(vault, tmp_path):       # noqa: F811
    path = tmp_path / "vault.json"

    class New:
        def items(self):
            return [i for i in json.loads(path.read_text(encoding="utf-8"))["items"] if i["id"].startswith("new")]

        def change(self, **kw):
            path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), **kw}), encoding="utf-8")

        def commands(self):
            return [c["args"][0] for c in vault.calls()]
    return New()


def save(page=None, user=ACCOUNT, host=HOST, **kw):
    return bw.save(host, user, lambda: page or SignUp(), **kw)


def refused_untouched(out, page, new):
    assert not out["ok"] and out["result"] == "refused" and new.items() == [] and not any(page.typed), out


# ---------- the password ----------

@pytest.mark.parametrize("length,kinds", [(20, tuple(bw.KINDS)), (8, ("lower", "digits")), (64, ("upper", "symbols"))])
def test_length_and_kinds(length, kinds):
    seen = {bw.new_password(length, kinds) for _ in range(50)}
    assert len(seen) == 50
    for pw in seen:
        assert len(pw) == length and all(set(pw) & set(bw.KINDS[k]) for k in kinds)
        assert set(pw) <= set("".join(bw.KINDS[k] for k in kinds)) and not set(pw) & set(string.whitespace + "&<>\"'\\`")


@pytest.mark.parametrize("kw", [{"length": 7}, {"length": 129}, {"kinds": ("digits",)}, {"kinds": ("lower", "emoji")}, {"kinds": ()}])
def test_weak_or_unknown_choices_are_refused(vault, new, kw):       # noqa: F811
    page = SignUp()
    refused_untouched(save(page, **kw), page, new)
    assert vault.calls() == []


# ---------- the normal run ----------

@pytest.mark.parametrize("fields", [1, 2])
def test_saved_then_locked_then_typed_and_shown_nowhere(vault, new, capfd, fields):       # noqa: F811
    page, seen, marked = SignUp(fields=fields), [], []
    page.on_fill = lambda v: seen.append((vault.state(), len(new.items()), len(marked)))
    out = save(page, mark=lambda p: marked.append(p))
    print(out)
    [it] = new.items()
    pw = it["login"]["password"]
    assert out == {"ok": True, "item": HOST, "id": it["id"], "host": HOST, "result": "ok", "fields": fields}
    assert seen == [("locked", 1, 2)] * fields      # saved, locked and marked private before the first key
    assert page.typed == [pw] * fields and len(pw) == 20 and page.cleared is None
    assert it["organizationId"] == "org-1" and it["collectionIds"] == ["col-1"] and it["type"] == 1
    assert it["login"]["username"] == ACCOUNT and [u["uri"] for u in it["login"]["uris"]] == [f"https://{HOST}/"]
    everything = json.dumps(vault.calls()) + vault.files() + "".join(capfd.readouterr())
    for s in (pw, ACCOUNT, "SESSION-KEY", *SECRETS.values()):
        assert s not in everything
    assert next(c for c in vault.calls() if c["args"][0] == "create") == {"args": ["create", "item"], "session": True, "stdin": True}
    assert set(new.commands()) == OTHERS | {"create"} and new.commands()[-1] == "lock"


def test_the_new_item_works_with_bw_login(vault, new):       # noqa: F811
    out = save(name="New Forum")
    page = Page(f"https://{HOST}/login")
    assert out["item"] == "New Forum" and bw.login("New Forum", lambda it: page)["ok"]
    assert page.filled[-1][1] == new.items()[0]["login"]["password"]


def test_the_module_has_no_call_that_changes_an_item():
    src = open(bw.__file__, encoding="utf-8").read()
    calls = set(re.findall(r'bw\.(?:run|json)\(\s*"([\w-]+)"', src)) | {"lock", "logout"}
    assert calls == {"status", "login", "unlock", "sync", "list", "create", "lock", "logout"}
    assert re.findall(r'"create", "(\w+)"', src) == ["item"]


# ---------- only new ----------

@pytest.mark.parametrize("user", [ACCOUNT, "Carol-Account "])
def test_a_second_call_adds_nothing(vault, new, user):       # noqa: F811
    assert save()["ok"]
    before, page = new.items(), SignUp()
    out = save(page, user, name="other name")
    assert out["result"] == "refused" and "already has an item" in out["reason"]
    assert new.items() == before and not any(page.typed) and vault.state() == "locked"


@pytest.mark.parametrize("uri", [f"https://{HOST}/login", f"http://{HOST}", HOST, f"https://{HOST}:8443/"])
def test_an_item_of_the_users_own_counts(vault, new, uri):       # noqa: F811
    vault.set([raw("Old one", (uri,), login={"username": ACCOUNT, "password": "x", "uris": [{"uri": uri}]})])
    page = SignUp()
    refused_untouched(save(page), page, new)


def test_another_account_or_host_is_fine(vault, new):       # noqa: F811
    assert save()["ok"] and save(user="dave", name="second")["ok"]
    assert save(SignUp("https://sub.new.example.com/join"), host="sub.new.example.com")["ok"]
    assert len(new.items()) == 3


def test_a_name_that_is_taken(vault, new):       # noqa: F811
    page = SignUp()
    out = save(page, name="Forum")
    refused_untouched(out, page, new)
    assert "--name" in out["reason"]


def test_two_at_once(vault, new):       # noqa: F811
    inner = []

    def page_for():
        inner.append(save())
        return SignUp()
    assert bw.save(HOST, ACCOUNT, page_for)["ok"]
    assert inner[0]["result"] == "refused" and "running" in inner[0]["reason"] and len(new.items()) == 1


# ---------- Bitwarden does not answer, or answers no ----------

@pytest.mark.parametrize("how", ["late", "error-saved"])
def test_no_answer_but_saved(vault, new, monkeypatch, how):       # noqa: F811
    monkeypatch.setenv("FAKE_BW_CREATE", how)
    page = SignUp()
    out = save(page)
    assert out["ok"] and len(new.items()) == 1 and page.typed == [new.items()[0]["login"]["password"]] * 2
    assert new.commands().count("create") == 1 and bw._saving() == {}


@pytest.mark.parametrize("misses,ok", [(1, True), (3, True), (4, False)])
def test_the_vault_cannot_be_read_back_for_a_moment(vault, new, monkeypatch, misses, ok):       # noqa: F811
    run, failed = bw.Bw.run, []

    def flaky(self, *a, **kw):
        if a == ("sync", "--force") and len(failed) < misses:
            failed.append(a)
            raise bw.BwError("bw sync failed (exit 1)")
        return run(self, *a, **kw)
    monkeypatch.setattr(bw.Bw, "run", flaky)
    page = SignUp()
    out = save(page)
    assert out["ok"] == ok and len(failed) == misses and new.commands().count("create") == 1 and len(new.items()) == 1
    assert vault.state() == "locked"
    if ok:
        assert page.typed == [new.items()[0]["login"]["password"]] * 2 and bw._saving() == {}
    else:
        assert out["result"] == "unknown" and not any(page.typed) and bw._saving()


def test_no_answer_and_not_there(vault, new, monkeypatch):       # noqa: F811
    monkeypatch.setenv("FAKE_BW_CREATE", "lost")
    page = SignUp()
    out = save(page)
    assert out["result"] == "unknown" and not any(page.typed) and vault.state() == "locked"
    assert new.commands().count("create") == 1
    monkeypatch.setenv("FAKE_BW_CREATE", "")
    again = save(page)
    assert again["result"] == "refused" and "may still arrive" in again["reason"] and new.items() == []
    assert ACCOUNT not in vault.files()
    bw._saving(lambda s: s.update({k: "2026-01-01T00:00:00+00:00" for k in s}))        # ten minutes later
    assert save(page)["ok"] and len(new.items()) == 1


@pytest.mark.parametrize("when", ["create", "sync", "fill"])
def test_killed_midway_never_gives_two(vault, new, monkeypatch, when):       # noqa: F811
    run, page = bw.Bw.run, SignUp()

    def boom(self, *a, **kw):
        out = run(self, *a, **kw)
        if a[0] == when and (when != "sync" or "create" in new.commands()):
            raise KeyboardInterrupt
        return out
    if when == "fill":
        page.on_fill = lambda v: (_ for _ in ()).throw(KeyboardInterrupt())
    else:
        monkeypatch.setattr(bw.Bw, "run", boom)
    with pytest.raises(KeyboardInterrupt):
        save(page)
    assert vault.state() == "locked" and not any(page.typed)
    monkeypatch.setattr(bw.Bw, "run", run)
    assert save()["result"] == "refused" and len(new.items()) == 1


@pytest.mark.parametrize("flags", [True, False])        # False: the CLI's data file does not show the permission
def test_view_items_only(vault, new, capfd, flags):       # noqa: F811
    ro = [{"id": "col-1", "name": "agent", "organizationId": "org-1", "readOnly": True}]
    new.change(collections=ro, no_flags=not flags)
    page = SignUp()
    out = save(page)
    refused_untouched(out, page, new)
    assert "'Edit items'" in out["reason"] and vault.state() == "locked" and ("create" in new.commands()) != flags
    new.change(collections=[{**ro[0], "readOnly": False}])       # the user changed it: no waiting time
    assert save(page)["ok"]
    assert page.typed[0] not in json.dumps(out) + "".join(capfd.readouterr())


@pytest.mark.parametrize("flags,name,can", [({"readOnly": True}, "View items", False), ({}, "Edit items", True), ({"manage": True}, "Manage", True),
                                            ({"readOnly": True, "hidePasswords": True}, "View items, hidden passwords", False),
                                            ({"hidePasswords": True}, "Edit items, hidden passwords", False)])
def test_check_tells_the_permission(vault, new, flags, name, can):       # noqa: F811
    new.change(collections=[{"id": "col-1", "name": "agent", "organizationId": "org-1", **flags}])
    out = bw.cmd_login(["--check"])
    assert out["ok"] and out["permission"] == name and (out["bw_save"] == "can add items") == can
    page = SignUp()
    assert save(page)["ok"] == can and bool(new.items()) == can


def test_check_when_the_permission_can_not_be_read(vault, new):       # noqa: F811
    new.change(no_flags=True)
    assert bw.cmd_login(["--check"])["permission"] == "unknown"


def test_saved_differently_is_not_typed(vault, new, monkeypatch):       # noqa: F811
    monkeypatch.setenv("FAKE_BW_CREATE", "changed")
    page = SignUp()
    out = save(page)
    assert out["result"] == "unknown" and new.items()[0]["id"] in out["reason"] and not any(page.typed)


@pytest.mark.parametrize("fail", ["unlock", "list", "create", "lock"])
def test_cli_failure(vault, new, monkeypatch, fail):       # noqa: F811
    monkeypatch.setenv("FAKE_BW_FAIL", fail)
    page = SignUp()
    out = save(page)
    assert vault.state() in ("locked", "unauthenticated") and (out["ok"] or not any(page.typed))
    assert "Edit access" not in out.get("reason", "")       # the permission is fine here: don't blame it
    assert out["ok"] == (fail == "lock") and len(new.items()) == int(fail == "lock")


def test_with_a_real_child_process(vault, new, monkeypatch, capfd):       # noqa: F811
    monkeypatch.setattr(bw.subprocess, "run", real_run)
    page = SignUp()
    out = save(page, name="新論壇")
    pw = new.items()[0]["login"]["password"]
    assert out["ok"] and out["item"] == "新論壇" and page.typed == [pw, pw] and vault.state() == "locked"
    assert pw not in json.dumps(out) + "".join(capfd.readouterr()) + json.dumps(vault.calls()) + vault.files()


# ---------- the page: the same rules as bw-login ----------

@pytest.mark.parametrize("url", ["https://evil.test/register", f"http://{HOST}/register", f"https://a.{HOST}/", "https://example.com/",
                                 f"https://{HOST}:8443/", f"https://{HOST}.evil.test/", "about:blank"])
def test_another_address(vault, new, url):       # noqa: F811
    page = SignUp(url)
    refused_untouched(save(page), page, new)
    assert vault.calls() == []      # looked at before the vault is opened


@pytest.mark.parametrize("host,name", [("www.esunbank.com.tw", None), ("www.paypal.com", None), ("mail.google.com", None), (HOST, "某某醫院")])
def test_refused_categories(vault, new, host, name):       # noqa: F811
    page = SignUp(f"https://{host}/register")
    out = save(page, host=host, name=name)
    refused_untouched(out, page, new)
    assert "never" in out["reason"] and vault.calls() == []


@pytest.mark.parametrize("attr,value,word", [
    ("name", "某某商業銀行", "title"), ("action", "https://evil.test/x", "another site"), ("action", f"http://{HOST}/x", "https"),
    ("get", lambda: True, "GET"), ("misfit", "takes at most 12 characters", "--length"), ("fields", [], "no password field")])
def test_forms_that_are_not_filled(vault, new, attr, value, word):       # noqa: F811
    page = SignUp()
    setattr(page, attr, value)
    out = save(page)
    refused_untouched(out, page, new)
    assert word in out["reason"] and vault.calls() == []


@pytest.mark.parametrize("kw,word", [({"host": f"http://{HOST}"}, "https"), ({"host": "not a host"}, "https"), ({"user": "  "}, "--user"),
                                     ({"name": "Forum Zx9-fake-Passw0rd!"}, "name")])
def test_bad_arguments(vault, new, kw, word):       # noqa: F811
    page = SignUp()
    out = save(page, **kw)
    refused_untouched(out, page, new)
    assert word in out["reason"] and "Passw0rd" not in json.dumps(out) + vault.files()


def test_debug_logging(vault, new, monkeypatch):       # noqa: F811
    monkeypatch.setenv("DEBUG", "pw:api")
    page = SignUp()
    refused_untouched(save(page), page, new)


@pytest.mark.parametrize("change", [
    {"url": "https://evil.test/"}, {"get": lambda: True}, {"action": "https://evil.test/"}, {"place": lambda: "gone"},
    {"keeps": 5}, {"url": f"https://{HOST}/register?leak"}])
def test_a_page_that_changes_while_it_is_typed_into(vault, new, change):       # noqa: F811
    """The item exists by then: said so, and the page keeps nothing."""
    page = SignUp()

    def swap(value):
        for k, v in change.items():
            setattr(page, k, v.replace("leak", "p=" + value) if isinstance(v, str) else v)
    page.on_fill = swap
    out = save(page)
    [it] = new.items()
    assert out["result"] == "saved_not_typed" and out["id"] == it["id"] and "delete the item" in out["reason"]
    assert not any(page.typed) and page.cleared == it["login"]["password"] not in json.dumps(out) + page.url


def test_a_typing_error_does_not_quote_the_password(vault, new):       # noqa: F811
    page = SignUp()
    page.on_fill = lambda v: (_ for _ in ()).throw(RuntimeError(f'Call log: fill("{v}")'))
    out = save(page)
    assert out["result"] == "saved_not_typed" and new.items()[0]["login"]["password"] not in json.dumps(out) + vault.files()


# ---------- the command ----------

def test_off_by_default(vault, monkeypatch):       # noqa: F811
    monkeypatch.setattr(config, "CONFIG", {})
    out = bw.cmd_save([HOST, "--user", ACCOUNT])
    assert "off" in out["reason"] and vault.calls() == [] and not (config.data_dir() / "bitwarden").exists()


@pytest.mark.parametrize("borrowed", [False, True])
def test_command_uses_the_open_tab(vault, new, monkeypatch, borrowed):       # noqa: F811
    page, marked, asked = SignUp(), [], []
    monkeypatch.setattr(client, "enabled", lambda: True)
    monkeypatch.setattr(client, "call", lambda *a: asked.append((a, any(page.typed))))
    monkeypatch.setattr(browser, "_ctx", lambda: None)
    monkeypatch.setattr(browser, "_current", lambda ctx, s: page if s == "reg" else pytest.fail(s))
    monkeypatch.setattr(browser, "is_borrowed", lambda s, p: borrowed)
    monkeypatch.setattr(browser, "mark_private", lambda s, p: marked.append((s, p)))
    out = bw.cmd_save([HOST, "--user", ACCOUNT, "--session", "reg", "--length", "12", "--chars", "lower,digits"])
    assert out["ok"] != borrowed
    # the daemon looks at the filled page once, so that it knows what to hide later; the value is not in the call
    assert asked == ([] if borrowed else [(("evaluate", {"code": "0"}, "reg"), True)])
    if not borrowed:
        assert re.fullmatch(r"[a-z0-9]{12}", page.typed[0]) and marked == [("reg", page)] * 2 and "NOT submitted" in out["note"]
        assert page.typed[0] not in json.dumps(out) and ACCOUNT not in json.dumps(out)


def test_command_without_a_tab(vault, new, monkeypatch):       # noqa: F811
    monkeypatch.setattr(browser, "_ctx", lambda: None)
    monkeypatch.setattr(browser, "_current", lambda ctx, s: (_ for _ in ()).throw(browser.NoTab("session 'cli' has no tab")))
    out = bw.cmd_save([HOST, "--user", ACCOUNT])
    assert out["result"] == "refused" and "no tab" in out["reason"] and vault.calls() == []
