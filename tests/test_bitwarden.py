# -*- coding: utf-8 -*-
"""bw-login: address and category rules, the vault is always locked, nothing secret leaves the process.
Fake bw (fixtures/fake_bw.py), fake page: no Bitwarden, no browser, no network."""
import json
import sys
import urllib.parse
from pathlib import Path

import pytest

from deja_browser import bitwarden as bw
from deja_browser import config, recipe, secretstore

FAKE = Path(__file__).parent / "fixtures" / "fake_bw.py"
sys.path.insert(0, str(FAKE.parent))
import fake_bw  # noqa: E402

real_run = bw.subprocess.run
USER, PW, NOTE, SEED = "alice-account", "Zx9-fake-password", "private-note-text", "FAKESEED234567"
SECRETS = {"BW_AI_PASSWORD": "master-pw", "BW_AI_CLIENTID": "cid", "BW_AI_CLIENTSECRET": "csec"}


def raw(name="Forum", uris=("https://forum.example.com/login",), id="item-1", folder="col-1", **kw):
    return {"id": id, "type": 1, "name": name, "notes": NOTE, "collectionIds": [folder], "organizationId": "org-1",
            "folderId": None, "revisionDate": "2026-01-01T00:00:00.000Z",
            "login": {"username": USER, "password": PW, "totp": None, "uris": [{"uri": u} for u in uris]}, **kw}


def item(*uris, name="Forum"):
    return bw._item(raw(name, uris))


@pytest.fixture
def vault(tmp_path, monkeypatch):
    path, calls = tmp_path / "vault.json", tmp_path / "calls.jsonl"
    calls.write_text("")
    monkeypatch.setenv("FAKE_BW_VAULT", str(path))
    monkeypatch.setenv("FAKE_BW_CALLS", str(calls))
    monkeypatch.setenv("DEJA_BROWSER_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(config, "CONFIG", {
        "recipes": {"deny_hosts_enabled": False},       # the user's real setting: must not matter here
        "bitwarden": {"shared_folder": "agent", "command": [sys.executable, str(FAKE)]}})
    monkeypatch.setattr(secretstore, "get", SECRETS.__getitem__)
    monkeypatch.setattr(bw.subprocess, "run", fake_bw.in_process_run)

    class V:
        def set(self, items, **kw):
            path.write_text(json.dumps({"items": items, "folders": [], "collections": [
                {"id": "col-1", "name": "agent", "organizationId": "org-1"}],
                "organizations": [{"id": "org-1", "type": 2}], **kw}), encoding="utf-8")

        def state(self):
            return json.loads(path.read_text(encoding="utf-8"))["state"]

        def calls(self):
            return [json.loads(x) for x in calls.read_text().splitlines()]

        def files(self):
            return "".join(p.read_text(encoding="utf-8") for p in (tmp_path / "data").rglob("*") if p.is_file())
    v = V()
    v.set([raw()])
    return v


class El:
    def __init__(self, page, kind):
        self.page, self.kind = page, kind

    def as_element(self):
        return None if self.kind == "none" else self

    def evaluate(self, js, *a):
        if js == bw._JS_GET:
            return self.page.sends_by_get()
        if js == bw._JS_PLACE:
            return self.page.place()
        if js == bw._JS_WANTS_EMAIL:
            return False        # a field that takes a user name
        return [self.page.action] if self.page.action else []

    def evaluate_handle(self, js):
        return El(self.page, "none")

    def fill(self, value, timeout=None):
        if self.page.fill_error:
            raise RuntimeError(f'Timeout. Call log: fill("{value}")')
        self.page.filled.append((self.kind, value, self.page.url))

    def press(self, key, timeout=None):
        self.page.submits += 1
        self.page.stage = self.page.after


class Page:
    """A login form; after the submit it becomes `after`: "in", "form", "unknown" (nothing recognised), or
    an obstacle's text."""
    name, shows, cleared = "Sign in", [], False

    def __init__(self, url="https://forum.example.com/login", after="in", before="form", action="", fill_error=False):
        self.url, self.after, self.stage, self.action, self.fill_error = url, after, before, action, fill_error
        self.filled, self.submits = [], 0

    def title(self):
        return self.name

    def sends_by_get(self):
        return False

    def place(self):
        return "form"

    def goto(self, url):
        self.url = url

    def wait_for_timeout(self, ms):
        pass

    def evaluate(self, js, *a):
        if js in (bw._JS_OBSTACLE, bw._JS_OBSTACLE_AFTER):
            return None if self.stage in ("in", "form", "unknown") else self.stage
        if js == bw._JS_EVIDENCE:
            return self.shows + (["log-out"] if self.stage == "in" else [])
        if js == bw._JS_CLEAR:
            self.cleared = a == (PW,)
        if js == bw._JS_PASSWORDS:
            return int(self.stage == "form")
        if js == bw._JS_GONE:
            return self.stage in ("in", "unknown")
        return None

    def evaluate_handle(self, js):
        return El(self, {bw._JS_USER: "account", bw._JS_PASSWORD: "password"}[js])


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(recipe, "challenge", lambda page: None)
    clock = [0.0]

    def tick():
        clock[0] += 0.5
        return clock[0]
    monkeypatch.setattr(bw.time, "monotonic", tick)


# ---------- account first, then the password (what is JavaScript here runs in bench/bitwarden/e2e_next.py) ----------

class Request:
    def __init__(self, url, data=None, method="POST", kind="fetch", nav=False, frame="main"):
        self.url, self.post_data_buffer, self.method, self.resource_type = url, data and data.encode(), method, kind
        self.nav, self.frame = nav, frame

    def is_navigation_request(self):
        return self.nav


class FirstPage(Page):
    """Asks for the account first. enter / click: what each does (called with the page); None = nothing."""
    main_frame, says, state = "main", None, '["/login", ["email"]]'

    def __init__(self, enter=None, click=None, button=True, enabled=True, **kw):
        super().__init__(before="account", **kw)
        self.enter, self.click, self.button, self.enabled = enter, click, button, enabled
        self.enters = self.clicks = 0
        self.on_request = self.on_done = None

    def on(self, name, f):
        if name in ("request", "requestfinished"):
            setattr(self, {"request": "on_request", "requestfinished": "on_done"}[name], f)

    def remove_listener(self, name, f):
        if name == "request":
            assert f == self.on_request
            self.on_request = None

    def evaluate(self, js, *a):
        if js == bw._JS_OBSTACLE:
            return None
        if js == bw._JS_OBSTACLE_AFTER and self.stage == "account":
            return self.says
        return super().evaluate(js, *a)

    def evaluate_handle(self, js):
        return FirstEl(self, {bw._JS_USER: "account", bw._JS_PASSWORD: "password"}[js])


class FirstEl(El):
    def evaluate(self, js, *a):
        if js == bw._JS_STATE:
            return self.page.state
        return self.page.enabled if js == bw._JS_ENABLED else super().evaluate(js)

    def evaluate_handle(self, js):
        return FirstEl(self.page, "next" if js == bw._JS_NEXT and self.page.button else "none")

    def press(self, key, timeout=None):
        if self.kind == "password":
            return super().press(key, timeout)
        self.page.enters += 1
        if self.page.enter:
            self.page.enter(self.page)

    def click(self, timeout=None):
        assert self.kind == "next"
        self.page.clicks += 1
        if self.page.click:
            self.page.click(self.page)


def go_on(page):
    page.stage = "form"


def sends(*a, **kw):
    return lambda page: page.on_request(Request(*a, **kw))


def changes(**kw):
    return lambda page: [setattr(page, k, v) for k, v in kw.items()]


API = "https://forum.example.com/api/"


def test_enter_that_works_is_not_followed_by_a_click(vault):
    page = FirstPage(enter=go_on)
    assert bw.login("Forum", lambda it: page)["ok"]
    assert (page.enters, page.clicks, page.submits) == (1, 0, 1) and page.on_request is None


@pytest.mark.parametrize("enter", [None, sends(API + "tracking", "{}"), sends("https://www.google-analytics.com/g/collect", "x"),
                                   sends(API + "x", "{}", kind="ping")])
def test_when_enter_does_nothing_continue_is_clicked_once(vault, enter):
    page = FirstPage(enter=enter, click=go_on)
    assert bw.login("Forum", lambda it: page)["ok"]
    assert (page.enters, page.clicks, page.submits) == (1, 1, 1)


@pytest.mark.parametrize("enter", [
    sends(API + "lookup", "{}"), sends(API + "login/events", "{}"), sends(API + "tracking", json.dumps({"u": USER})),
    sends(API + "who?u=" + USER.upper(), method="GET"), sends("https://forum.example.com/2", method="GET", kind="document", nav=True),
    sends(API + "token", method="GET"),                 # never answered: the name may follow
    changes(state='["/login", []]'), changes(url="https://forum.example.com/login/2", state='["/login/2", ["email"]]')])
def test_a_name_that_may_have_been_sent_is_not_sent_again(vault, enter):
    page = FirstPage(enter=enter, click=go_on)
    out = bw.login("Forum", lambda it: page)
    assert out["result"] == "refused" and "reacted to it" in out["reason"]
    assert page.clicks == 0 and page.submits == 0 and bw._holds() == {} and USER not in out["reason"]


def test_an_answered_get_without_the_name_does_not_count(vault):
    def enter(page):
        r = Request(API + "texts", method="GET")
        page.on_request(r)
        page.on_done(r)
    page = FirstPage(enter=enter, click=go_on)
    assert bw.login("Forum", lambda it: page)["ok"] and page.clicks == 1


@pytest.mark.parametrize("kw,say", [({"button": False}, "no single button"), ({"enabled": False}, "stayed disabled")])
def test_no_button_to_click_stops(vault, kw, say):
    page = FirstPage(click=go_on, **kw)
    out = bw.login("Forum", lambda it: page)
    assert out["result"] == "refused" and "did not react to Enter" in out["reason"] and say in out["reason"] and page.clicks == 0


def test_a_click_without_effect_is_not_repeated(vault):
    page = FirstPage()
    out = bw.login("Forum", lambda it: page)
    assert out["result"] == "refused" and "neither Enter nor a click" in out["reason"] and page.clicks == 1


def test_a_click_that_never_got_to_the_button_is_named_as_such(vault):
    from playwright.sync_api import TimeoutError

    def covered(page):
        raise TimeoutError("Timeout 2000ms exceeded")
    page = FirstPage(click=covered)
    out = bw.login("Forum", lambda it: page)
    assert out["result"] == "refused" and "could not be clicked" in out["reason"] and page.clicks == 1


@pytest.mark.parametrize("change,say", [
    (changes(url="https://evil.test/login"), "not an address"), (changes(name="某某商業銀行"), "title"),
    (changes(action="https://evil.test/x"), "another site"), (changes(sends_by_get=lambda: True), "GET"),
    (changes(says="two-step verification"), "a code or a confirmation"), (changes(says="a CAPTCHA or verification code"), "CAPTCHA")])
def test_everything_is_checked_again_before_the_click(vault, change, say):
    page = FirstPage(enter=change, click=go_on)
    out = bw.login("Forum", lambda it: page)
    assert out["result"] == "refused" and say in out["reason"] and page.clicks == 0 and [k for k, _, _ in page.filled] == ["account"]


def test_a_captcha_after_enter_is_not_clicked_past(vault, monkeypatch):
    monkeypatch.setattr(recipe, "challenge", lambda p: "recaptcha" if p.enters else None)
    page = FirstPage(click=go_on)
    out = bw.login("Forum", lambda it: page)
    assert out["result"] == "refused" and "CAPTCHA (recaptcha) before the password" in out["reason"] and page.clicks == 0


@pytest.mark.parametrize("state,say", [('["/login", ["code"]]', "a code or a confirmation"), ('["/login/2", ["email"]]', "reacted to it")])
def test_codes_the_login_page_mentioned_count_once_its_fields_are_others(vault, state, say):
    page = FirstPage(enter=changes(state=state))
    page.says = "two-step verification"             # a "Sign in with a passkey" button, on both pages
    out = bw.login("Forum", lambda it: page)
    assert out["result"] == "refused" and say in out["reason"] and page.clicks == 0


@pytest.mark.parametrize("by", ["enter", "click"])
def test_a_site_that_mails_a_code_instead_is_named_as_such(vault, by):
    page = FirstPage(**{by: changes(says="two-step verification", state='["/login", ["code"]]')})
    out = bw.login("Forum", lambda it: page)
    assert out["result"] == "refused" and "a code or a confirmation" in out["reason"] and page.clicks == (by == "click")


# ---------- addresses ----------

@pytest.mark.parametrize("url", ["https://forum.example.com/login", "https://FORUM.example.com:443/x?y=1"])
def test_registered_address_is_accepted(url):
    assert bw.assert_address(url, item("https://forum.example.com")) == "forum.example.com"


@pytest.mark.parametrize("url", [
    "https://forum.examp1e.com/login",                  # look-alike
    "https://forum-example.com/login",
    "https://forum.example.com.evil.test/login",        # registered name as a prefix
    "https://forum.example.com@evil.test/login",        # ... as userinfo
    "https://xn--frum-5qa.example.com/login",           # look-alike letter
    "https://example.com/login",                        # parent domain
    "https://a.forum.example.com/login",                # sub-domain
    "https://other.example.com/login",                  # sibling
    "https://forum.example.com:8443/login",             # other port
    "http://forum.example.com/login",                   # http
    "https://evil.test\\@forum.example.com/",         # a browser goes to evil.test
    "file:///C:/forum.example.com", "about:blank", "javascript:alert(1)", ""])
def test_any_other_address_is_refused(url):
    with pytest.raises(bw.LoginStop):
        bw.assert_address(url, item("https://forum.example.com"))


@pytest.mark.parametrize("url, uri", [
    ("https://dynasty-flyer.air.example.com/login", "https://members.air.example.com"),
    ("https://example.com/login", "https://forum.example.com"),
    ("https://a.forum.example.com/login", "http://forum.example.com"),
    ("https://login.shop.com.tw/", "https://www.shop.com.tw")])
def test_a_login_may_be_on_another_host_of_the_same_site(url, uri):
    assert bw.assert_address(url, item(uri), same_site=True) in url
    with pytest.raises(bw.LoginStop, match="exact host"):
        bw.assert_address(url, item(uri))


@pytest.mark.parametrize("url, uri", [
    ("https://forum.examp1e.com/login", "https://forum.example.com"),
    ("https://forum.example.com.evil.test/login", "https://forum.example.com"),
    ("https://forum.example.com@evil.test/login", "https://forum.example.com"),
    ("https://evilexample.com/", "https://example.com"),
    ("https://a.example.com:8443/", "https://b.example.com"),       # other port
    ("http://a.example.com/", "https://b.example.com"),
    ("https://evil.com.tw/", "https://shop.com.tw"),
    ("https://evil.waw.pl/", "https://shop.waw.pl"),                # a public suffix site() does not know
    ("https://evil.github.io/", "https://me.github.io"),
    ("https://evil.s3.amazonaws.com/", "https://me.s3.amazonaws.com"),
    ("https://github.io/", "https://me.github.io"),
    ("https://192.168.1.9/", "https://10.0.1.9"),
    ("https://nas/", "https://other"),
    ("https://pay.paypal.com/", "https://www.paypal.com")])         # a NEVER category
def test_another_site_is_refused_for_a_login_too(url, uri):
    with pytest.raises(bw.LoginStop):
        bw.assert_address(url, item(uri), same_site=True)


@pytest.mark.parametrize("uri", ["https://fa\u00df.de", "https://\u03bf\u03b4\u03bf\u03c2.gr", "https://a\u200db.example", "https://FA\u1e9e.de"])
def test_a_host_python_and_browsers_read_differently_is_not_registered(uri):
    assert bw.origin(uri) is None and bw.registered(item(uri)) == set()
    assert bw.registered(item("https://b\u00fccher.example/stra\u00dfe")) == {("xn--bcher-kva.example", 443)}


def test_registered_forms():
    assert bw.registered(item("example.com", "http://b.example/x", "androidapp://com.x", "https://c.example:444")) == {
        ("example.com", 443), ("b.example", 443), ("c.example", 444)}


# ---------- categories ----------

@pytest.mark.parametrize("host", [
    "www.esunbank.com.tw", "ebank.landbank.com.tw", "www.sinotrade.com.tw", "www.paypal.com", "accounts.google.com",
    "mail.google.com", "www.google.com", "login.microsoftonline.com", "mail.example.org", "vault.bitwarden.com",
    "www.nhi.gov.tw", "app.tzuchi.com.tw", "myhospital.example", "client.schwab.com", "pay.line.me",
    "www.bot.com.tw", "www.chb.com.tw", "richart.tw", "secure.chase.com", "online.citi.com", "www.americanexpress.com",
    "www.hsbc.com.tw", "www.cathaysec.com.tw", "www.entrust.com.tw", "www.pscnet.com.tw", "www.piapp.com.tw",
    "pay.amazon.com", "app.tuta.com", "www.femh.org.tw", "www.mmh.org.tw", "www.cch.org.tw", "www.chimei.org.tw"])
def test_never_hosts_even_with_the_deny_list_off(host, vault):
    assert bw.never_category(host)
    with pytest.raises(bw.LoginStop, match="never"):
        bw.assert_address(f"https://{host}/", item(f"https://{host}/"))


@pytest.mark.parametrize("name", ["玉山銀行", "XX證券", "My Gmail", "健保署", "某某醫院", "Bitwarden", "街口支付",
                                  "台銀", "彰銀", "國泰世華", "中信", "元大", "凱基", "Richart", "馬偕"])
def test_never_names(name):
    assert bw.refusal(item("https://plain.example", name=name))


@pytest.mark.parametrize("host", ["www.reddit.com", "www.booking.com", "github.com", "chatgpt.com", "forum.example.com"])
def test_ordinary_hosts_are_not_in_a_category(host):
    assert bw.never_category(host) is None


@pytest.mark.parametrize("name", ["某某癌症基金會 會員登入", "中信兄弟 球迷會", "玉山國家公園 入園申請",
                                  "Food Bank volunteer login"])
def test_harmless_phrases(name):
    assert bw.never_category("", name) is None


@pytest.mark.parametrize("phrase", ["基金會", "中信兄弟", "玉山國家公園", "Food Bank"])
def test_a_harmless_phrase_never_lets_a_refused_name_through(phrase):
    for cat, (_, _, names) in bw.NEVER.items():
        for n in names:
            assert bw.never_category("", f"{n} {phrase}") and bw.never_category("", f"{phrase} {n}"), (n, phrase)


@pytest.mark.parametrize("name", ["以信箱登入 - 國泰 CUBE", "中信兄弟聯名卡", "中信基金會員", "先鋒基金會友", "敏盛基金會", "羅許基金會", "辜公亮基金會", "XX醫療基金會", "和信治癌基金會", "XX金控基金會"])
def test_harmless_phrase_next_to_money_or_medicine(name):
    assert bw.never_category("", name)


@pytest.mark.parametrize("host", ["www.databank.org", "www.clinicalkey.com", "clinicaltrials.gov"])
def test_harmless_hosts(host):
    assert bw.never_category(host) is None and bw.never_category(host.replace(".", "-") + ".example")


@pytest.mark.parametrize("odd", ["https:\\\\www.esunbank.com.tw/", "https://www.esun bank.com.tw/", "androidapp://com.esunbank.app",
                                 "androidapp://com.chase.sig.android", "androidapp://com.citi.citimobile", "androidapp://tw.com.chb.mobile",
                                 "androidapp://com.konylabs.capitalone", "androidapp://com.schwab.mobile",
                                 "https://.*\\.esunbank\\.com", "https://myhospital.example\\@plain.example/"])
def test_an_unreadable_address_still_counts_for_the_category(odd):
    assert "never used" in bw.refusal(item(odd, "https://plain.example"))
    assert bw.refusal(item("androidapp://com.reddit.frontpage", "https://plain.example")) is None


# ---------- the account field wants an e-mail address, the item's account is none ----------

class Typed(El):
    def evaluate(self, js, *a):
        if js == bw._JS_WANTS_EMAIL:
            return self.page.wants_email
        return super().evaluate(js)

    def evaluate_handle(self, js):
        return El(self.page, "none")


class EmailPage(Page):
    """wants_email: what _JS_WANTS_EMAIL answers (the JavaScript itself runs in bench/bitwarden/e2e_next.py)."""
    def __init__(self, wants_email=True, **kw):
        super().__init__(**kw)
        self.wants_email = wants_email

    def evaluate_handle(self, js, *a):
        return Typed(self, {bw._JS_USER: "account", bw._JS_PASSWORD: "password"}[js])


def account(user):
    it = raw()
    it["login"]["username"] = user
    return [it]


@pytest.mark.parametrize("user", ["pc-ubuntu", "", "a b@example.com", "someone@", "0912345678"])
def test_an_account_that_is_no_email_is_not_typed_into_an_email_field(vault, user):
    vault.set(account(user))
    page = EmailPage()
    out = bw.login("Forum", lambda it: page)
    assert (out["ok"], out["result"], out["reason"]) == (False, "refused", "這筆的帳號不是 e-mail，可能不是這個網站的帳號")
    assert page.filled == [] and page.submits == 0 and not bw._holds()
    if user:
        assert user not in json.dumps(out, ensure_ascii=False) + bw.log_path().read_text(encoding="utf-8")


@pytest.mark.parametrize("user", ["me@example.com", " me+x@localhost ", "me@bücher.example"])
def test_an_email_account_is_typed_into_an_email_field(vault, user):
    vault.set(account(user))
    page = EmailPage()
    assert bw.login("Forum", lambda it: page)["ok"] and page.submits == 1


def test_a_field_that_takes_a_user_name_is_not_affected(vault):
    vault.set(account("pc-ubuntu"))
    page = EmailPage(wants_email=False)
    assert bw.login("Forum", lambda it: page)["ok"] and page.filled[0][:2] == ("account", "pc-ubuntu")


# ---------- one login ----------

def test_login_ok_locks_before_the_page_and_leaks_nothing(vault, capfd):
    page, seen = Page(), []

    def page_for(it):
        seen.append(vault.state())
        return page
    out = bw.login("Forum", page_for)
    print(out)
    assert out == {"ok": True, "item": "Forum", "host": "forum.example.com", "result": "ok"}
    assert seen == ["locked"] and vault.state() == "locked"
    assert [(k, v) for k, v, _ in page.filled] == [("account", USER), ("password", PW)] and page.submits == 1
    everything = json.dumps(vault.calls()) + vault.files() + "".join(capfd.readouterr())
    for s in (USER, PW, NOTE, "SESSION-KEY", *SECRETS.values()):
        assert s not in everything
    line = json.loads(bw.log_path().read_text(encoding="utf-8"))
    assert set(line) == {"at", "item", "host", "result"}
    assert not any("serve" in c["args"] for c in vault.calls())


def test_account_name_inside_the_item_name_is_not_logged(vault):
    vault.set([raw(f"Forum ({USER})")])
    out = bw.login("item-1", lambda it: Page())
    assert out["item"] == "Forum (***)" and USER not in bw.log_path().read_text(encoding="utf-8")


@pytest.mark.parametrize("by", ["item-1", "Forum (***)", f"Forum ({USER})"])
def test_what_check_shows_works_for_login_and_reset(vault, by):
    vault.set([raw(f"Forum ({USER})")])
    assert bw.cmd_login(["--check"])["items"][0] == {"id": "item-1", "item": "Forum (***)", "hosts": ["forum.example.com"]}
    assert bw.login(by, lambda it: Page(after="form"))["result"] == "failed"
    shown = by if by == "item-1" else "Forum (***)"
    assert bw.cmd_login(["--reset", shown]) == {"ok": True, "reset": 1} and USER not in vault.files()


@pytest.mark.parametrize("prefix,secret", [("Forum ", PW), ("論壇 密碼", PW.upper()), ("Forum ", "old-pass-1"), ("Forum ", "A123456789"),
                                           ("Forum ", "hidden-field-value"), ("Forum ", "other-item-pw")])
def test_a_password_inside_the_item_name_is_never_shown(vault, capfd, prefix, secret):
    vault.set([raw(prefix + secret, passwordHistory=[{"password": "old-pass-1"}], fields=[{"type": 1, "value": "hidden-field-value"}]),
               raw("Other", id="item-2", login={"username": "u", "password": "other-item-pw", "uris": []})])
    seen = [bw.cmd_login(["--check"]), bw.login("item-1", lambda it: Page(after="form"))]
    files = vault.files()       # log and holds.json while the hold is there
    shown = seen[1]["item"]
    assert "item-1" in shown and seen[0]["items"][0]["item"] == shown and seen[1]["result"] == "failed"
    seen += [bw.login(shown, lambda it: None), bw.cmd_login(["--reset", shown]), bw.login(shown, lambda it: Page())]
    assert "earlier" in seen[2]["reason"] and seen[3] == {"ok": True, "reset": 1} and seen[4]["ok"]
    everything = json.dumps(seen, ensure_ascii=False) + files + vault.files() + "".join(capfd.readouterr())
    assert secret not in everything and PW not in everything


def test_account_name_is_not_logged_when_the_item_was_never_read(vault, monkeypatch):
    monkeypatch.setenv("FAKE_BW_FAIL", "sync")
    out = bw.login(f"Forum ({USER})", lambda it: None)
    assert USER not in json.dumps(out) + vault.files()


@pytest.mark.parametrize("kinds, want", [(["turnstile", "turnstile", None], None), (["turnstile"], "a CAPTCHA (turnstile)"),
                                         (["recaptcha", None], "a CAPTCHA (recaptcha)")])
def test_only_a_turnstile_gets_time_to_pass_by_itself(monkeypatch, kinds, want):
    from types import SimpleNamespace as NS
    from deja_browser import recipe
    now, left = [0.0], list(kinds)
    monkeypatch.setattr(recipe, "challenge", lambda page: left.pop(0) if len(left) > 1 else left[0])
    monkeypatch.setattr(bw.time, "monotonic", lambda: now[0])
    page = NS(evaluate=lambda js: None, wait_for_timeout=lambda ms: now.__setitem__(0, now[0] + ms / 1000))
    assert bw._first_obstacle(page) == want
    assert now[0] == {2: 0, 3: 1.0, 1: 25.0}[len(kinds)]


@pytest.mark.parametrize("url", ["https://evil.test/login", "http://forum.example.com/login",
                                 "https://a.forum.examp1e.com/login"])
def test_redirected_page_gets_nothing(vault, url):
    page = Page(url)
    out = bw.login("Forum", lambda it: page)
    assert out["result"] == "refused" and page.filled == [] and page.submits == 0


def test_redirect_between_account_and_password(vault):
    page = Page()
    orig = page.evaluate_handle

    def moved(js):
        if js == bw._JS_PASSWORD:
            page.url = "https://evil.test/login"
        return orig(js)
    page.evaluate_handle = moved
    out = bw.login("Forum", lambda it: page)
    assert out["result"] == "refused" and [k for k, _, _ in page.filled] == ["account"]


@pytest.mark.parametrize("action", ["https://evil.test/collect", "http://forum.example.com/login"])
def test_form_that_posts_elsewhere(vault, action):
    page = Page(action=action)
    out = bw.login("Forum", lambda it: page)
    assert out["result"] == "refused" and "password" not in [k for k, _, _ in page.filled]


@pytest.mark.parametrize("late", [False, True])     # late: the page's script changes the form after the typing
def test_form_that_sends_by_get(vault, late):
    page = Page()
    page.sends_by_get = lambda: not late or any(k == "password" for k, _, _ in page.filled)
    out = bw.login("Forum", lambda it: page)
    assert out["result"] == "refused" and "GET" in out["reason"] and page.submits == 0
    assert page.cleared if late else "password" not in [k for k, _, _ in page.filled]
    assert bw._holds() == {}


@pytest.mark.parametrize("now", ["gone", "no form"])
def test_a_field_replaced_while_typing_is_not_sent(vault, now):
    page = Page()
    page.place = lambda: now if any(k == "password" for k, _, _ in page.filled) else "form"
    out = bw.login("Forum", lambda it: page)
    assert out["result"] == "refused" and "replaced" in out["reason"] and page.submits == 0 and page.cleared
    assert bw._holds() == {}


@pytest.mark.parametrize("pw", [PW, "a+b%41 c&d/密"])
@pytest.mark.parametrize("quote", [str, urllib.parse.quote, urllib.parse.quote_plus])
def test_a_tab_with_the_password_in_its_address_is_emptied(vault, pw, quote):
    vault.set([raw(login={"username": USER, "password": pw, "uris": [{"uri": "https://forum.example.com/login"}]})])
    page = Page(after="form")
    page.wait_for_timeout = lambda ms: setattr(page, "url", "https://forum.example.com/login?pass=" + quote(pw))
    out = bw.login("Forum", lambda it: page)
    assert out["result"] == "failed" and page.url == "about:blank" and "history" in out["reason"] and pw not in out["reason"]


def test_a_tab_that_can_not_be_emptied_is_closed():
    page, closed = Page("https://forum.example.com/login?p=" + PW), []
    page.goto = lambda url: (_ for _ in ()).throw(RuntimeError(PW))
    page.close = lambda: closed.append(1)
    assert bw._wipe(page, PW) and closed
    assert not bw._wipe(Page(), PW)


@pytest.mark.parametrize("host,action,ok", [
    ("www.forum.example", "https://sso.forum.example/x", True), ("alice.github.io", "https://alice.github.io/x", True),
    ("alice.github.io", "https://mallory.github.io/x", False), ("a.pages.dev", "https://b.pages.dev/x", False)])
def test_shared_hosting_needs_the_same_host(vault, host, action, ok):
    vault.set([raw(uris=(f"https://{host}/login",))])
    page = Page(f"https://{host}/login", action=action)
    assert bw.login("Forum", lambda it: page)["ok"] == ok and page.submits == ok


@pytest.mark.parametrize("value", ["*", "pw*", "pw:api", "foo,*", "1"])
def test_debug_logging_is_refused_before_anything_is_typed(vault, monkeypatch, value):
    monkeypatch.setenv("DEBUG", value)
    page = Page()
    out = bw.login("Forum", lambda it: page)
    assert out["result"] == "refused" and "DEBUG" in out["reason"] and page.filled == [] and page.submits == 0


@pytest.mark.parametrize("query", [PW, "".join(f"%{ord(c):02x}" for c in PW), "old-pass-1", "hidden-field-value", "other-item-pw"])
def test_an_address_that_contains_the_password_is_never_opened(vault, monkeypatch, query):
    from deja_browser import browser
    monkeypatch.setattr(browser, "wb", lambda *a, **k: pytest.fail("a page was opened"))
    vault.set([raw(uris=("https://forum.example.com/login?p=" + query,), passwordHistory=[{"password": "old-pass-1"}],
                   fields=[{"type": 1, "value": "hidden-field-value"}, {"type": 1, "value": "in"}]),
               raw("Other", id="item-2", login={"username": "u", "password": "other-item-pw", "uris": []})])
    out = bw.cmd_login(["Forum"])
    assert out["result"] == "refused" and "address itself" in out["reason"] and query not in json.dumps(out)


@pytest.mark.parametrize("error,shown", [
    ("Page.goto: net::ERR_CONNECTION_RESET at {}\nCall log:\n  - navigating to \"{}\"", "net::ERR_CONNECTION_RESET"),
    ('Page.goto: Navigation to "{}" is interrupted by another navigation to "{}"', "interrupted"), ("", "navigate failed")])
@pytest.mark.parametrize("kind", ["WbError", "Error"])      # browser.wb lets Playwright's own errors through
def test_a_page_that_does_not_open_is_reported_without_its_address(vault, monkeypatch, error, shown, kind):
    from playwright.sync_api import Error

    from deja_browser import browser
    url = f"https://forum.example.com/login?u={USER}&t=in"

    def wb(act, args=None, session=None):
        if act == "navigate":
            raise {"WbError": browser.WbError, "Error": Error}[kind](error.replace("{}", url))
    monkeypatch.setattr(browser, "wb", wb)
    vault.set([raw(uris=(url,), fields=[{"type": 1, "value": "in"}])])      # a hidden value too short to look for
    out = bw.cmd_login(["Forum"])
    assert out["result"] == "refused" and shown in out["reason"]
    assert USER not in json.dumps(out) and "://" not in json.dumps(out)


def test_when_the_hold_can_not_be_written_the_password_is_not_left_in_the_field(vault, monkeypatch):
    page, holds = Page(), bw._holds

    def busy(update=None):
        if update:
            raise PermissionError("in use by another program")
        return holds()
    monkeypatch.setattr(bw, "_holds", busy)
    out = bw.login("Forum", lambda it: page)
    assert out["result"] == "error" and page.submits == 0 and page.cleared


@pytest.mark.parametrize("title", ["某某商業銀行 登入", "XX綜合證券", "某某紀念醫院 員工入口"])
def test_unlisted_site_is_refused_by_its_title(vault, title):
    page = Page()
    page.name = title
    out = bw.login("Forum", lambda it: page)
    assert out["result"] == "refused" and "title" in out["reason"] and page.filled == []


def test_title_is_checked_again_on_the_password_page(vault):
    page, seen = Page(), []

    def title():
        seen.append(1)
        return "Sign in" if len(seen) == 1 else "某某商業銀行"
    page.title = title
    out = bw.login("Forum", lambda it: page)
    assert out["result"] == "refused" and "title" in out["reason"] and [k for k, _, _ in page.filled] == ["account"]


def test_never_item_is_refused_before_a_page_opens(vault):
    vault.set([raw("Bank", ["https://www.esunbank.com.tw/"])])
    out = bw.login("Bank", lambda it: pytest.fail("a page was opened"))
    assert out["result"] == "refused" and "bank" in out["reason"]


@pytest.mark.parametrize("why", ["two-step verification", "a CAPTCHA or verification code", "a security warning"])
def test_obstacles_stop(vault, why):
    before = Page(before=why)
    out = bw.login("Forum", lambda it: before)
    assert out["result"] == "refused" and before.filled == []
    after = Page(after=why)
    out = bw.login("Forum", lambda it: after)
    assert out["result"] == "stopped" and why in out["reason"] and after.submits == 1


def test_captcha_widget_stops(vault, monkeypatch):
    monkeypatch.setattr(recipe, "challenge", lambda page: "turnstile")
    page = Page()
    assert bw.login("Forum", lambda it: page)["result"] == "refused" and page.filled == []


def test_captcha_that_comes_up_while_typing_is_not_sent(vault, monkeypatch):
    page = Page()
    monkeypatch.setattr(recipe, "challenge", lambda p: "recaptcha-images" if ("password", PW) in [f[:2] for f in p.filled] else None)
    out = bw.login("Forum", lambda it: page)
    assert out["result"] == "refused" and "recaptcha-images" in out["reason"]
    assert page.submits == 0 and page.cleared
    monkeypatch.setattr(recipe, "challenge", lambda p: None)
    assert bw.login("Forum", lambda it: Page())["ok"]          # nothing was sent, so the item is not on hold


def test_captcha_that_comes_up_after_the_submit_stops(vault, monkeypatch):
    page = Page()
    monkeypatch.setattr(recipe, "challenge", lambda p: "recaptcha-images" if p.submits else None)
    out = bw.login("Forum", lambda it: page)
    assert out["result"] == "stopped" and page.submits == 1 and page.cleared


@pytest.mark.parametrize("after,result", [("form", "failed"), ("two-step verification", "stopped")])
def test_one_try_only(vault, after, result):
    page = Page(after=after)
    assert bw.login("Forum", lambda it: page)["result"] == result
    assert page.submits == 1 and page.cleared
    again = bw.login("Forum", lambda it: pytest.fail("tried again"))
    assert again["result"] == "refused" and "earlier" in again["reason"]
    vault.set([raw(revisionDate="2099-01-01T00:00:00.000Z")])       # the user edited the item
    assert bw.login("Forum", lambda it: Page())["ok"]


def test_evidence_the_login_page_already_had_does_not_count(vault):
    page = Page()
    page.shows = ["log-out"]
    assert bw.login("Forum", lambda it: page)["result"] == "unsure"


def test_no_sign_of_a_login_is_for_the_caller_to_judge_but_not_without_end(vault):
    for _ in range(bw.TRIES):
        page = Page(after="unknown")
        out = bw.login("Forum", lambda it, page=page: page)
        assert out["result"] == "unsure" and page.submits == 1 and page.cleared and bw._holds() == {}
    page = Page()
    out = bw.login("Forum", lambda it: page)
    assert out["result"] == "refused" and "3 times" in out["reason"] and page.submits == 0 and page.cleared
    bw._state("tries.json", lambda s: s.update({k: ["2026-01-01T00:00:00+00:00"] * 3 for k in s}))      # half an hour later
    assert bw.login("Forum", lambda it: Page())["ok"]


def test_a_log_out_link_in_a_closed_menu_counts(vault):
    page = Page(after="unknown")
    page.evaluate = (lambda inner: lambda js, *a: (["log-out link"] if page.submits else []) if js == bw._JS_EVIDENCE else inner(js, *a))(page.evaluate)
    assert bw.login("Forum", lambda it: page)["ok"]


def test_error_after_the_submit_is_left_to_a_person(vault, monkeypatch):
    monkeypatch.setattr(bw, "_outcome", lambda *a: (_ for _ in ()).throw(RuntimeError(PW)))
    out = bw.login("Forum", lambda it: Page())
    assert out["result"] == "stopped" and PW not in json.dumps(out)
    assert bw.login("Forum", lambda it: pytest.fail("tried again"))["result"] == "refused"


@pytest.mark.parametrize("after,kept", [("in", False), ("form", True), ("unknown", True)])
def test_the_tab_stays_open_unless_logged_in(vault, monkeypatch, after, kept):
    from deja_browser import browser
    done = []
    monkeypatch.setattr(browser, "wb", lambda act, args=None, session=None: done.append(act))
    monkeypatch.setattr(browser, "_ctx", lambda: None)
    monkeypatch.setattr(browser, "_current", lambda c, s: Page(after=after))
    out = bw.cmd_login(["Forum"])
    assert ("session" in out) == kept and ("close_session" in done) == (not kept)


def test_reset_lifts_the_hold(vault):
    bw.login("Forum", lambda it: Page(after="form"))
    assert bw.cmd_login(["--reset", "Forum"]) == {"ok": True, "reset": 1}
    assert bw.login("Forum", lambda it: Page())["ok"]


def test_a_killed_submit_counts_as_a_try(vault):
    page = Page()
    page.after = "form"

    class Killed(BaseException):
        pass

    def boom(*a):
        raise Killed
    page.evaluate = lambda js, *a, _e=page.evaluate: boom() if page.submits else _e(js, *a)
    with pytest.raises(Killed):
        bw.login("Forum", lambda it: page)
    assert bw.login("Forum", lambda it: pytest.fail("tried again"))["result"] == "refused"


def test_typing_error_does_not_quote_the_value(vault):
    out = bw.login("Forum", lambda it: Page(fill_error=True))
    assert out["result"] == "refused" and USER not in json.dumps(out) and PW not in json.dumps(out)


def test_exception_chain_holds_no_value():
    page = Page(fill_error=True)
    with pytest.raises(bw.LoginStop) as e:
        bw._type(page, bw._JS_PASSWORD, PW, item("https://forum.example.com"), "password")
    assert e.value.__context__ is None and e.value.__cause__ is None


def test_recipe_login_error_does_not_quote_the_value(monkeypatch):
    class P:
        url = "https://forum.example.com/login"

        def fill(self, sel, value, timeout=None):
            raise RuntimeError(f'Call log: fill("{value}")')
    monkeypatch.setattr(recipe, "challenge_gate", lambda page: {"challenge": None})
    monkeypatch.setattr(secretstore, "get", {"U": USER, "P": PW}.__getitem__)
    with pytest.raises(Exception) as e:
        recipe.login_gate(P(), {"user_secret": "U", "pass_secret": "P", "user_selector": "#u", "pass_selector": "#p",
                                "submit_selector": "#go"})
    assert USER not in str(e.value) and PW not in str(e.value) and e.value.__context__ is None


# ---------- the vault ----------

@pytest.mark.parametrize("fail", ["sync", "list", "unlock"])
def test_cli_failure_still_locks_and_hides_stderr(vault, monkeypatch, capfd, fail):
    monkeypatch.setenv("FAKE_BW_FAIL", fail)
    out = bw.login("Forum", lambda it: pytest.fail("a page was opened"))
    assert out["result"] == "refused" and vault.state() == "locked"
    assert vault.calls()[-1]["args"] == ["lock"]
    assert PW not in json.dumps(out) + "".join(capfd.readouterr())


def test_lock_failure_logs_out(vault, monkeypatch):
    monkeypatch.setenv("FAKE_BW_FAIL", "lock")
    assert bw.login("Forum", lambda it: Page())["ok"] and vault.state() == "unauthenticated"


@pytest.mark.parametrize("kw,word", [
    ({"organizations": [{"id": "org-1", "type": 0}]}, "owner"),
    ({"collections": [{"id": "col-1", "name": "agent"}, {"id": "col-2", "name": "other"}]}, "exactly one"),
    ({"collections": [{"id": "col-1", "name": "renamed"}]}, "exactly one")])
def test_account_that_sees_too_much_is_refused(vault, kw, word):
    vault.set([raw()], **kw)
    out = bw.login("Forum", lambda it: pytest.fail("a page was opened"))
    assert out["result"] == "refused" and word in out["reason"] and vault.state() == "locked"


def test_personal_items_are_refused(vault):
    vault.set([raw(), raw(id="mine", collectionIds=[])])
    assert "outside the shared folder" in bw.login("Forum", lambda it: None)["reason"]


def test_off_by_default(vault, monkeypatch):
    monkeypatch.setattr(config, "CONFIG", {"bitwarden": {"command": [sys.executable, str(FAKE)]}})
    assert "off" in bw.login("Forum", lambda it: None)["reason"] and "off" in bw.cmd_login(["--check"])["error"]
    assert "off" in bw.cmd_login(["Forum"])["reason"] and "off" in bw.cmd_login(["--reset", "Forum"])["error"]
    assert vault.calls() == []      # no secret read, no unlock
    assert not (config.data_dir() / "bitwarden").exists()       # nothing written, not even the log


def test_ambiguous_or_missing_name(vault):
    vault.set([raw(), raw(id="item-2")])
    assert "2 items" in bw.login("Forum", lambda it: None)["reason"]
    assert "0 items" in bw.login("forum", lambda it: None)["reason"]


def test_check_lists_names_and_hosts_only(vault):
    vault.set([raw(), raw("Bank", ["https://www.esunbank.com.tw/"], id="i2")])
    out = bw.cmd_login(["--check"])
    assert out["ok"] and [i["item"] for i in out["items"]] == ["Forum", "Bank"] and "refused" in out["items"][1]
    assert USER not in json.dumps(out) and PW not in json.dumps(out) and vault.state() == "locked"


@pytest.mark.parametrize("fail,result", [("", "ok"), ("list", "refused")])
def test_with_a_real_child_process(vault, monkeypatch, capfd, fail, result):
    """The same through a real pipe: argv, env, encoding, and a CLI that prints a password on stderr."""
    monkeypatch.setattr(bw.subprocess, "run", real_run)
    monkeypatch.setenv("FAKE_BW_FAIL", fail)
    vault.set([raw("論壇")])
    out = bw.login("論壇", lambda it: Page())
    assert out["result"] == result and vault.state() == "locked"
    shown = json.dumps(out) + "".join(capfd.readouterr()) + json.dumps(vault.calls()) + vault.files()
    assert PW not in shown and USER not in shown and "master-pw" not in shown


def test_missing_cli(vault, monkeypatch):
    monkeypatch.setattr(bw.subprocess, "run", real_run)
    monkeypatch.setitem(config.CONFIG["bitwarden"], "command", ["no-such-bw-program"])
    assert "not installed" in bw.login("Forum", lambda it: None)["reason"]


@pytest.mark.parametrize("name", ["idp-personal-authenticator.springernature.com (me@gmail.com)", "Wiley me@outlook.com"])
def test_an_address_in_the_name_is_only_the_username(name):
    assert bw.never_category("", name) is None


def test_an_address_in_the_name_does_not_hide_a_bank():
    assert bw.never_category("", "玉山銀行 (me@gmail.com)")


# ---------- [bitwarden] allow_never (2026-12-24) ----------

@pytest.mark.parametrize("host,name", [("accounts.google.com", ""), ("mail.google.com", ""), ("login.live.com", ""),
                                       ("mail.example.org", ""), ("", "Google 帳號"), ("", "Gmail")])
def test_allow_never_lifts_mail_sign_in(monkeypatch, host, name):
    assert bw.never_category(host, name)
    monkeypatch.setattr(config, "CONFIG", {"bitwarden": {"allow_never": ["mail / account sign-in"]}})
    assert bw.never_category(host, name) is None


@pytest.mark.parametrize("cat", ["bank", "broker", "payment", "password manager", "health system", "never_extra"])
def test_allow_never_cannot_lift_the_rest(monkeypatch, cat):
    monkeypatch.setattr(config, "CONFIG", {"bitwarden": {"allow_never": ["mail / account sign-in", cat],
                                                        "never_extra": ["example.org"]}})
    assert bw.lifted() == {"mail / account sign-in"}
    for host, name in [("www.esunbank.com.tw", ""), ("www.paypal.com", ""), ("vault.bitwarden.com", ""),
                       ("www.nhi.gov.tw", ""), ("", "玉山銀行"), ("", "元大證券"), ("x.example.org", "")]:
        assert bw.never_category(host, name), (host, name)
