# -*- coding: utf-8 -*-
"""bw-fill: only on hosts the user approved, nothing pressed, values in no reply; contact details leave the page open, a document or card
number is typed only on request and shuts the tab before its first key; bw-login does not see identity items. Fake bw, fake page: no Bitwarden, no browser, no network. In a real browser: bench/bitwarden/e2e_fill.py."""
import json
import re
from pathlib import Path

import pytest
from test_bitwarden import PW, SECRETS, Page, quick, raw, vault  # noqa: F401  (fixtures)

from deja_browser import bitwarden as bw
from deja_browser import browser as B
from deja_browser import bw_fill as F
from deja_browser import config, sealed

HOST = "form.example.com"
ME = {"firstName": "小明", "lastName": "測試", "phone": "0900-000-123", "email": "fake.person@example.test", "postalCode": "99901",
      "state": "假縣", "city": "假市", "address1": "測試路一段 5 號", "address2": "", "ssn": "A100000001", "company": "假公司", "title": "", "passportNumber": "300000001",
      "licenseNumber": "L-55500001"}
BORN = "1990-02-03"
VALUES = {"name": "測試小明", "birthday": BORN, "phone": "0900-000-123", "email": "fake.person@example.test", "postcode": "99901",
          "address": "假縣假市測試路一段 5 號", "company": "假公司", "job_title": "測試員"}
NUMBERS = {"national_id": "A100000001", "passport": "300000001", "license": "L-55500001",
           "card_number": "4000000000000002", "card_expiry": "04/31", "card_code": "987", "card_holder": "TEST PERSON"}
ALL = [(f, None, "#" + f) for f in F.CONTACT]
IDS = [(f, None, "#" + f) for f in F.NUMBERS]
ID = IDS[:1]


def me(id="me-1", name="我的資料", born=BORN, **kw):
    return {"id": id, "type": 4, "name": name, "notes": "private-note", "collectionIds": ["col-1"], "organizationId": "org-1", "folderId": None,
            "revisionDate": "2026-01-01T00:00:00.000Z", "identity": {**ME, **kw.pop("identity", {})},
            "fields": [{"name": "生日", "value": born, "type": 1}, {"name": "職稱", "value": "測試員", "type": 0}], **kw}


def visa(id="card-1", name="我的卡", **kw):
    return {"id": id, "type": 3, "name": name, "collectionIds": ["col-1"], "organizationId": "org-1", "fields": [],
            "card": {"cardholderName": "TEST PERSON", "brand": "Visa", "number": "4000 0000 0000 0002", "expMonth": "4", "expYear": "2031", "code": "987", **kw}}


class Box:
    def __init__(self, page, sel):
        self.page, self.sel, self.value = page, sel, ""

    def evaluate(self, js, *a):
        p = self.page
        if js == F._JS_BOX:
            return p.wrong.get(self.sel)
        if js == F._JS_ASKS:
            assert a[0] == F.NUMBERS[self.sel.strip("#")]
            return p.asks
        if js == F._JS_KIND:
            return p.kinds.get(self.sel, "text")
        if js == F._JS_ROOM:
            return p.room.get(self.sel, -1)
        if js == F._JS_HOLDS:
            return 0 if not self.value or p.place() == "gone" else 2 if self.value == a[0] else 1
        if js == bw._JS_GET:
            return p.get()
        if js == bw._JS_ACTIONS:
            return [p.action] if p.action else []
        if js == bw._JS_PLACE:
            return p.place()
        assert "a === b" in js, js
        return a[0] is self

    def fill(self, value, timeout=None):
        if self.sel in self.page.stuck:
            raise RuntimeError(f'Call log: fill("{value}")')
        self.value = value[:self.page.keeps]
        self.page.log.append((self.sel, value))
        self.page.after_fill(value)


class Form:
    """A page with one text box per field."""
    name, action, keeps, matches, asks, stuck = "Application form", "", None, 1, True, ()
    get, place, after_fill = staticmethod(lambda: False), staticmethod(lambda: "form"), staticmethod(lambda v: None)
    main_frame, frames, wait_for_timeout, is_closed = None, (), staticmethod(lambda ms: None), staticmethod(lambda: False)

    def __init__(self, url=f"https://{HOST}/apply"):
        self.url, self.boxes, self.log, self.wrong, self.kinds, self.room, self.sealed = url, {}, [], {}, {}, {}, []

    def title(self):
        return self.name

    def goto(self, url):
        self.url = url

    def locator(self, sel):
        box = self.boxes.setdefault(sel, Box(self, sel))
        return type("L", (), {"count": lambda s: self.matches, "element_handle": lambda s, timeout=0: box})()

    @property
    def typed(self):
        return {s[1:]: b.value for s, b in self.boxes.items() if b.value}


@pytest.fixture
def form(vault, monkeypatch):       # noqa: F811
    vault.set([raw(), me(), visa()])
    config.CONFIG["bitwarden"].update(fill_hosts=[HOST], fill_id_hosts=[HOST])
    return Form()


def fill(page, targets=ALL, ids=(), seal=None, **kw):
    return F.fill(targets, lambda t: (page, t), seal or (lambda p: p.sealed.append(len(p.log))), ids, **kw)


def nothing_typed(out, page, vault, opened=False):       # noqa: F811
    """Refused, and the page is still open to the agent."""
    assert not out["ok"] and out["result"] == "refused" and page.log == [] and not page.typed and page.sealed == [], out
    assert "fields" not in out and "note" not in out and bool(vault.calls()) == opened


def states(out):
    return {f["field"]: f["state"] for f in out["fields"]}


def leaks(out, vault, capfd):       # noqa: F811
    text = json.dumps(out, ensure_ascii=False) + json.dumps(vault.calls(), ensure_ascii=False) + vault.files() + "".join(capfd.readouterr())
    return [k for k, v in {**VALUES, **NUMBERS, **{i: v for i, v in ME.items() if v}, "note": "private-note", "key": "SESSION-KEY", "card": "4000 0000", **SECRETS}.items() if v in text]


# ---------- the normal run ----------

def test_contact_details_leave_the_page_open(vault, form, capfd):       # noqa: F811
    seen = []
    form.after_fill = lambda v: seen.append((vault.state(), B._tls.typing))
    out = fill(form)
    print(out)
    assert out == {"ok": True, "item": "我的資料", "host": HOST, "result": "ok", "fields": [{"field": f, "state": "filled"} for f in F.CONTACT], "note": F.OPEN}
    assert form.typed == VALUES and seen == [("locked", False)] * 8 and form.sealed == []       # the vault is locked before the first key
    assert leaks(out, vault, capfd) == []
    line = json.loads(bw.log_path().read_text(encoding="utf-8"))
    assert set(line) == {"at", "item", "host", "result"} and "phone" in line["result"]
    assert {c["args"][0] for c in vault.calls()} == {"status", "login", "unlock", "sync", "list", "lock"} and vault.calls()[-1]["args"] == ["lock"]
    assert fill(form)["ok"]                 # and again, on the next page or after a correction


@pytest.mark.parametrize("field", F.NUMBERS)
def test_a_number_is_left_out_unless_asked_for(vault, form, field, capfd):       # noqa: F811
    out = fill(form, [(field, None, "#" + field)])
    nothing_typed(out, form, vault)
    assert field in out["reason"] and "這格要證件號碼，沒填" in out["reason"] and "--id-field" in out["reason"]
    out = fill(form, [ALL[0], (field, None, "#" + field), ALL[2]])
    assert out["result"] == "check" and form.typed == {"name": VALUES["name"], "phone": VALUES["phone"]} and form.sealed == [] and out["note"] == F.OPEN
    assert states(out) == {"name": "filled", "phone": "filled", field: F.LEFT_OUT} and leaks(out, vault, capfd) == []


def test_numbers_come_last_and_shut_the_page_first(vault, form, capfd):       # noqa: F811
    seen = []
    form.after_fill = lambda v: seen.append((v in NUMBERS.values(), len(form.sealed), B._tls.typing, vault.state()))
    out = fill(form, ALL, IDS)
    assert out["ok"] and out["item"] == "我的資料, 我的卡" and out["note"] == F.SHUT and form.typed == {**VALUES, **NUMBERS}
    assert seen == [(False, 0, False, "locked")] * 8 + [(True, 1, True, "locked")] * 7 and form.sealed == [8] and leaks(out, vault, capfd) == []


def test_a_card_expiry_in_two_boxes(vault, form):       # noqa: F811
    form.place = lambda: "form"
    Box.evaluate, keep = (lambda self, js, *a: True if js == F._JS_ASKS else keep(self, js, *a)), Box.evaluate
    try:
        out = fill(form, [], [("card_expiry", "M", "#m"), ("card_expiry", "YYYY", "#y")])
    finally:
        Box.evaluate = keep
    assert out["ok"] and form.typed == {"m": "4", "y": "2031"} and list(states(out)) == ["card_expiry:M", "card_expiry:YYYY"]


def test_the_module_changes_nothing_in_bitwarden_or_in_the_config():
    src = Path(F.__file__).read_text(encoding="utf-8")
    assert not re.findall(r'bw\.(?:run|json)\(', src) and not re.search(r"write_text|open\(|CONFIG\[|\.click\(|\.press\(|submit\(", src)


@pytest.mark.parametrize("why", ["Sealing", "other"])
def test_no_seal_no_number(vault, form, why, capfd):       # noqa: F811
    def seal(page):
        raise sealed.Sealing("disk full") if why == "Sealing" else OSError(NUMBERS["national_id"])
    out = fill(form, ALL[:1], IDS, seal=seal)
    assert not out["ok"] and list(form.typed) == ["name"] and out["note"] == F.OPEN and leaks(out, vault, capfd) == []
    assert "no document or card number was typed" in out["reason"] and ("disk full" in out["reason"]) == (why == "Sealing")
    assert set(list(states(out).values())[1:]) == {"not filled"}


@pytest.mark.parametrize("form_,kind,want", [("YYYY-MM-DD", "text", "1990-02-03"), ("YYYY/M/D", "text", "1990/2/3"), ("R/MM/DD", "text", "79/02/03"),
                                             ("RRRMMDD", "text", "0790203"), ("MM/DD", "text", "02/03"), ("R年M月D日", "text", "79年2月3日"),
                                             ("R/MM/DD", "date", "1990-02-03")])
@pytest.mark.parametrize("born", [BORN, "1990/2/3", "19900203", "1990年2月3日"])
def test_birthday_as_the_page_wants_it(vault, form, form_, kind, want, born):       # noqa: F811
    vault.set([me(born=born)])
    form.kinds["#birthday"] = kind
    assert fill(form, [("birthday", None, "#birthday")], date=form_)["ok"] and form.typed == {"birthday": want}


def test_a_birthday_in_three_boxes(vault, form):       # noqa: F811
    form.room["#m"] = form.room["#d"] = 2
    out = fill(form, [("birthday", "R", "#y"), ("birthday", "MM", "#m"), ("birthday", "D", "#d")])
    assert out["ok"] and form.typed == {"y": "79", "m": "02", "d": "3"} and list(states(out)) == ["birthday:R", "birthday:MM", "birthday:D"]


@pytest.mark.parametrize("born", ["79/02/03", "3 Feb 1990", "1990-13-40"])
def test_a_birthday_that_can_not_be_read(vault, form, born):       # noqa: F811
    vault.set([me(born=born)])
    out = fill(form)
    nothing_typed(out, form, vault, opened=True)
    assert "YYYY-MM-DD" in out["reason"] and born not in out["reason"]


def test_no_taiwanese_year_before_1912(vault, form):       # noqa: F811
    vault.set([me(born="1905-01-02")])
    nothing_typed(fill(form, date="R/MM/DD"), form, vault, opened=True)
    assert fill(form)["ok"]


@pytest.mark.parametrize("room,ok", [(6, False), (10, True), (-1, True)])
def test_a_box_with_room_for_too_little(vault, form, room, ok):       # noqa: F811
    form.room["#birthday"] = room
    out = fill(form, [("phone", None, "#phone"), ("birthday", None, "#birthday")])
    if ok:
        assert out["ok"]
    else:
        nothing_typed(out, form, vault, opened=True)
        assert "birthday" in out["reason"] and BORN not in out["reason"]


def test_a_name_and_address_in_latin_letters():
    d = F.details(me(identity={"firstName": "Ann", "middleName": "B", "lastName": "Lee", "state": "NY", "city": "Town", "address1": "1 Any St", "address2": "Apt 2"}))
    assert d["name"] == "Ann B Lee" and d["address"] == "1 Any St, Apt 2, Town, NY"


# ---------- where ----------

@pytest.mark.parametrize("lists,fields,word", [
    ({}, ["phone"], "fill_hosts"), ({"fill_id_hosts": [HOST]}, ["phone"], "fill_hosts"), ({"fill_id_hosts": [HOST]}, ["national_id"], "fill_hosts"),
    ({"fill_hosts": [HOST]}, ["phone", "national_id"], "fill_id_hosts"), ({"fill_hosts": ["example.com"]}, ["phone"], "fill_hosts"),
    ({"fill_hosts": ["*.example.com", "*"]}, ["phone"], "fill_hosts"), ({"fill_hosts": HOST}, ["phone"], "fill_hosts"),
    ({"fill_hosts": [f"{HOST}:8443", f"http://{HOST}", "a." + HOST]}, ["phone"], "fill_hosts")])
def test_only_where_the_user_said_so(vault, form, lists, fields, word):       # noqa: F811
    for k in ("fill_hosts", "fill_id_hosts"):
        config.CONFIG["bitwarden"].pop(k)
    config.CONFIG["bitwarden"].update(lists)
    out = fill(form, [(f, None, "#" + f) for f in fields if f in F.CONTACT], [(f, None, "#" + f) for f in fields if f in F.NUMBERS])
    nothing_typed(out, form, vault)
    assert f"[bitwarden] {word}" in out["reason"] and "only the user" in out["reason"]


def test_the_general_list_is_enough_for_contact_details(vault, form):       # noqa: F811
    config.CONFIG["bitwarden"]["fill_id_hosts"] = []
    assert fill(form)["ok"] and form.typed == VALUES
    nothing_typed(fill(Form(), ids=ID), Form(), vault, opened=True)


@pytest.mark.parametrize("field", F.NUMBERS)
def test_a_number_only_where_the_page_asks_for_it(vault, form, field):       # noqa: F811
    form.asks = False
    out = fill(form, ids=[(field, None, "#" + field)])
    nothing_typed(out, form, vault)
    assert f"the box for {field}" in out["reason"] and fill(form)["ok"]


def test_both_lists_are_empty_by_default(monkeypatch):
    monkeypatch.setattr(config, "CONFIG", {})
    assert F.approved("fill_hosts") == F.approved("fill_id_hosts") == set()
    example = (Path(__file__).resolve().parents[1] / "config.example.toml").read_text(encoding="utf-8")
    assert "# fill_hosts = []" in example and "# fill_id_hosts = []" in example


@pytest.mark.parametrize("url,word", [(f"http://{HOST}/apply", "https"), ("https://other.example.com/", "fill_hosts"), (f"https://{HOST}.evil.test/", "fill_hosts"),
                                      ("https://www.esunbank.com.tw/", "bank"), ("https://www.nhi.gov.tw/", "health"), ("about:blank", "address")])
def test_other_addresses(vault, form, url, word):       # noqa: F811
    config.CONFIG["bitwarden"]["fill_hosts"] += ["www.esunbank.com.tw", "www.nhi.gov.tw"]
    page = Form(url)
    out = fill(page)
    nothing_typed(out, page, vault)
    assert word in out["reason"]


def test_a_bank_by_its_title(vault, form):       # noqa: F811
    form.name = "某某商業銀行 開戶申請"
    nothing_typed(fill(form), form, vault)


@pytest.mark.parametrize("change,word", [
    ({"get": lambda: True}, "GET"), ({"action": "https://evil.test/x"}, "another site"), ({"action": f"http://{HOST}/x"}, "https"),
    ({"matches": 0}, "0 elements"), ({"matches": 2}, "2 elements"), ({"wrong": {"#phone": "is inside a frame"}}, "phone is inside a frame")])
def test_forms_and_boxes_that_are_refused(vault, form, change, word):       # noqa: F811
    form.__dict__.update(change)
    out = fill(form)
    nothing_typed(out, form, vault)
    assert word in out["reason"] and "password" not in out["reason"]


def test_one_box_for_two_fields(vault, form):       # noqa: F811
    out = fill(form, [("phone", None, "#x"), ("email", None, "#x")])
    nothing_typed(out, form, vault)
    assert "already used" in out["reason"]


# ---------- trouble on the way: the page stays shut, the reply is fixed words ----------

@pytest.mark.parametrize("ids", [False, True])
@pytest.mark.parametrize("how", ["address", "action", "get", "raises"])
def test_the_page_turns_into_another(vault, form, how, ids, capfd):       # noqa: F811
    """ids: it happens while the numbers are typed, else before: then none is typed and nothing is shut."""
    n = 10 if ids else 3

    def after(value):
        if len(form.log) < n:
            return
        if how == "address":
            form.url = f"https://evil.test/apply?tel={value}"
        if how == "action":
            form.action = f"https://evil.test/{value}"
        if how == "get":
            form.get = lambda: True
        if how == "raises":     # the browser driver's own error, quoting the element
            form.place = lambda: (_ for _ in ()).throw(RuntimeError(f'<input value="{value}">'))
    form.after_fill = after
    out = fill(form, ALL, IDS)
    assert out["result"] == "check" and out["reason"].startswith(F.MOVED) and len(form.log) == n
    assert out["note"] == (F.SHUT if ids else F.OPEN) and form.sealed == ([8] if ids else [])
    assert list(states(out).values())[n:] == ["not filled"] * (15 - n) and leaks(out, vault, capfd) == []


def test_one_box_that_can_not_be_typed_into(vault, form, capfd):       # noqa: F811
    form.stuck = ("#phone", "#passport")
    out = fill(form, ALL, IDS)
    assert out["result"] == "check" and [f for f, s in states(out).items() if s != "filled"] == ["phone", "passport"] and len(form.log) == 13
    assert out["note"] == F.SHUT and leaks(out, vault, capfd) == []


def test_the_page_changes_what_was_typed(vault, form, capfd):       # noqa: F811
    form.keeps = 8
    out = fill(form, [("postcode", None, "#p"), ("phone", None, "#t")])
    assert out["result"] == "check" and states(out) == {"postcode": "filled", "phone": "changed by the page"} and leaks(out, vault, capfd) == []


def test_the_browser_goes_away(vault, form, capfd):       # noqa: F811
    def gone(value):
        form.__class__ = type("Gone", (Form,), {"url": property(lambda s: (_ for _ in ()).throw(RuntimeError(value)), lambda s, v: None)})
        form.place = lambda: "gone"
    form.after_fill = gone
    out = fill(form)
    assert out["result"] == "check" and set(states(out).values()) == {"not filled"} and leaks(out, vault, capfd) == []


# ---------- requests ----------

@pytest.mark.parametrize("targets,kw,word", [([], {}, "--field"), ([("password", None, "#p")], {}, "--field"), ([("phone", "MM", "#p")], {}, "--field"),
                                             (ALL, {"date": "DD-xx"}, "--date"), (ALL, {"date": "-"}, "written with"), ([("birthday", "xx", "#p")], {}, "written with"),
                                             ([], {"ids": [("phone", None, "#p")]}, "--id-field is for"), ([], {"ids": [("card_expiry", "DD", "#p")]}, "written with")])
def test_bad_requests(vault, form, targets, kw, word):       # noqa: F811
    out = fill(form, targets, **kw)
    nothing_typed(out, form, vault)
    assert word in out["reason"] or "written with" in out["reason"]


def test_the_command_line(vault, form, monkeypatch):       # noqa: F811
    done = []
    monkeypatch.setattr(bw, "session_page", lambda s, what: form)
    monkeypatch.setattr(B, "_sel", lambda page, sel: sel)
    monkeypatch.setattr(B, "seal", lambda s, page: done.append((s, page)))
    monkeypatch.setattr(B._tls, "session", None, raising=False)
    out = F.cmd_fill(["--session", "reg", "--field", "phone=[name='a=b']", "--field", "birthday:MM=#m", "--date", "R/M/D"])
    assert out["ok"] and done == [] and [s for s, _ in form.log] == ["[name='a=b']", "#m"]
    assert F.cmd_fill(["--session", "reg", "--id-field", "national_id=#national_id", "--field", "passport=#p"])["note"] == F.SHUT and done == [("reg", form)]
    nothing_typed(F.cmd_fill(["--field", "phone="]), Form(), vault, opened=True)


def test_a_second_fill_on_the_same_tab(vault, form, monkeypatch):       # noqa: F811
    monkeypatch.setattr(B, "_ctx", lambda: None)
    monkeypatch.setattr(B, "_current", lambda ctx, s: (_ for _ in ()).throw(B.Sealed(B.SHUT["filled"])))
    out = F.cmd_fill(["--session", "reg", "--field", "phone=#p"])
    assert out["result"] == "refused" and "不給看" in out["reason"] and vault.calls() == []


def test_debug_and_switched_off(vault, form, monkeypatch):       # noqa: F811
    monkeypatch.setenv("DEBUG", "pw:api")
    out = fill(form)
    nothing_typed(out, form, vault)
    assert "DEBUG" in out["reason"]
    config.CONFIG["bitwarden"].pop("shared_folder")
    assert "off" in fill(form)["reason"] and "off" in F.check()["error"]


# ---------- the item ----------

def test_a_field_the_item_does_not_have(vault, form):       # noqa: F811
    """Leaving the national id out of Bitwarden is a normal choice."""
    vault.set([me(identity={"ssn": None})])
    out = fill(form, ids=ID)
    nothing_typed(out, form, vault, opened=True)
    assert "no national_id" in out["reason"] and "0 card items" in fill(form, [], IDS[3:4])["reason"]
    assert fill(form)["ok"]


def test_which_item(vault, form):       # noqa: F811
    vault.set([raw(), me(), me("me-2", "家人"), visa(), visa("card-2", "另一張")])
    out = fill(form)
    nothing_typed(out, form, vault, opened=True)
    assert "2 identity items" in out["reason"] and fill(form, name="家人")["ok"] and fill(form, name="me-1")["ok"]
    assert "0 identity items" in fill(Form(), name="Forum")["reason"]       # a login item is not one
    assert "2 card items" in fill(Form(), [], IDS[3:4])["reason"] and fill(Form(), [], IDS[3:4], card="另一張")["item"] == "另一張"


@pytest.mark.parametrize("name", ["測試小明 的資料", "id A100000001", "0900-000-123", "小明", "護照 300000001"])
def test_a_name_that_holds_a_value(vault, form, name):       # noqa: F811
    vault.set([me(name=name)])
    out, seen = fill(form), F.check()
    assert out["ok"] and out["item"] == seen["identities"][0]["item"] == "(name hidden) me-1"
    assert not any(v in json.dumps([out, seen], ensure_ascii=False) + vault.files() for v in (*VALUES.values(), *NUMBERS.values(), "小明"))


def test_check_shows_no_values(vault, form):       # noqa: F811
    vault.set([raw(), me(identity={"ssn": ""}), visa(name="4000 0000 0000 0002")])
    out = F.cmd_fill(["--check"])
    assert out == {"ok": True, "locked": True, "fill_hosts": [HOST], "fill_id_hosts": [HOST],
                   "identities": [{"id": "me-1", "item": "我的資料", "has": [*F.CONTACT, "passport", "license"]}],
                   "cards": [{"id": "card-1", "item": "(name hidden) card-1", "has": list(F.CARD)}]} and vault.state() == "locked"


def test_an_account_that_sees_more_is_refused(vault, form):       # noqa: F811
    vault.set([me(), me("mine", collectionIds=[])])
    out = fill(form)
    nothing_typed(out, form, vault, opened=True)
    assert "outside the shared folder" in out["reason"] and vault.state() == "locked"


def test_logins_are_as_before(vault, monkeypatch):       # noqa: F811
    """Same items, same check, same login, and what an identity item hides does not change a login item's name or address."""
    login = raw("Forum 1990-02-03", ["https://forum.example.com/login?y=1990-02-03"])
    seen = []
    for items in ([login], [me(), login, me("me-2", "Forum 1990-02-03")]):
        vault.set(items)
        with bw.unlocked(bw.Bw(bw._dir() / "cli")) as b:
            seen.append(bw.folder_items(b))
        page = Page()
        seen.append((bw.cmd_login(["--check"]), bw.login("Forum 1990-02-03", lambda it: page), page.filled))
    assert seen[0] == seen[2] and seen[1] == seen[3] and seen[1][1]["ok"] and seen[1][0]["items"][0]["item"] == "Forum 1990-02-03"
    assert "0 items" in bw.login("me-1", lambda it: pytest.fail("a page was opened"))["reason"]
    assert PW not in json.dumps(seen[1][:2])
