# -*- coding: utf-8 -*-
"""Log in to a low-risk site with an item from ONE Bitwarden shared folder.

Setup: a separate Bitwarden account for the agent, member of a shared vault, assigned one shared
folder. Its master password and personal API key come from the normal [secrets] backend; the site
passwords stay in Bitwarden. Off until [bitwarden] shared_folder is set.

  deja-browser bw-login "<item name>" [--url U]    log in, once
  deja-browser bw-login --check                    names + hosts the agent account can use
  deja-browser bw-login --reset "<item name>"      allow another try after a failed / stopped one
  deja-browser bw-save <host> --user <account>     new account: make a password, save it, type it (see save())
  deja-browser bw-rotate "<item name>"             another password for an existing item: bw_rotate.py
  deja-browser bw-type --field password=<selector> the agent runs the login, only the secret is typed here: bw_type.py
  deja-browser bw-fill --field name=<selector>     the user's own details from an identity item: bw_fill.py
Not wired into a recipe's login block on purpose: a recipe run falls through its tiers and clears
CAPTCHAs, and neither may happen here. Run bw-login, then the recipe.

What it holds to:
- The vault is unlocked only while the item is read, and locked again before the page is touched.
  Secrets travel in memory and in the environment / pipes of the `bw` child: never in argv, a file,
  a log line, a return value or an exception (bw's stderr and Playwright's call logs are dropped).
- Only https. bw-login takes a host registered in the item, or another host of the same site (the same parent
  domain, same port: sites move their login page to another sub-domain), never on a domain whose names belong to
  different people (github.io). bw-save and bw-rotate need the registered host, character for character.
- A form does not put the password into an address: one that says GET is refused, one that says nothing (GET
  by default, when the page's script is late) is made to POST. A site's own script still can; then the tab is
  emptied afterwards. Nor can a server be kept from passing the POST on to another site (307 / 308 redirect).
- A tab left to a person holds the password in no field and not in its address.
- NEVER categories (banks, brokers, payments, mail / account sign-in, password managers, health) are
  refused even if someone puts them in the shared folder, whatever [recipes] deny_hosts_enabled says.
  Only "mail / account sign-in" can be lifted, by its owner: [bitwarden] allow_never = ["mail / account sign-in"].
- [bitwarden] accept_terms = true: the login form's "I have read the privacy policy / agree to the terms" box is
  ticked for its owner. Off by default; never a marketing or "remember me" box.
- A CAPTCHA, a two-step prompt or a security warning stops the login; nothing is solved or retried.
  "ok" needs positive evidence (a log-out link, also one in a closed menu, or an account menu that the login page did
  not have). "unsure" = the login form is gone and nothing stands in the way, but there is no such sign: whoever called
  looks at the tab and decides. An obstacle after the submit leaves the tab to a person.
  Sites that ask for the account first: when the page does not react to Enter in the account field, the form's own
  Continue / Next button is clicked, once; not when anything shows that the name was already taken.
  One submit per item: after "stopped" / "failed" the item is on hold until it is edited or --reset, and never more than
  TRIES submits in half an hour (shared with bw-type).

bw-save only ever adds one new item: no call in this module edits, moves or deletes one, though the folder permission it
needs ("Edit items") would allow it. The password is made in memory, saved and read back first, typed second; the
sign-up form is held to the same address, category and form-target rules and is never submitted. It stays in the
page's password fields, so the tab is marked private (browser.mark_private): not recorded, hidden in replies.

The real boundary is what the shared folder contains: any program running as the same OS user can
read the same secrets, so these checks prevent mistakes, not a hostile local program.
"""
import base64
import contextlib
import json
import os
import re
import secrets as _secrets
import subprocess
import time
import unicodedata
import urllib.parse
from datetime import datetime, timezone

from . import config, guard, recording, secretstore


class BwError(RuntimeError):
    """The Bitwarden CLI failed. Holds the sub-command and exit code only, never its output."""
    unfinished = False      # True: it gave no answer in time, so what it was doing may still have happened


class LoginStop(RuntimeError):
    """The login was refused or stopped. result: refused (no password sent) | stopped | failed."""
    def __init__(self, msg, result="refused"):
        super().__init__(msg)
        self.result = result


# ---------- sites that are never logged in to ----------

# category -> (substrings of the host, registrable domains, substrings of the item name or page title).
# No list can name every bank or hospital: the login page's title is checked too, and what goes in the
# shared folder stays the user's decision.
NEVER = {
    "bank": (("bank", "ctbc", "cathaybk", "fubon", "sinopac", "post.gov.tw", "hncb", "taishin", "esun", "citibank", "hsbc"),
             ("bot.com.tw", "chb.com.tw", "scsb.com.tw", "feib.com.tw", "ubot.com.tw", "tbb.com.tw", "ktb.com.tw",
              "bok.com.tw", "hwatai.com.tw", "dbs.com", "dbs.com.tw", "sc.com", "richart.tw", "jcb.tw", "jcb.co.jp",
              "nccc.com.tw", "citi.com", "chase.com", "americanexpress.com", "capitalone.com", "wellsfargo.com",
              "discover.com", "barclays.co.uk", "ing.com", "n26.com", "monzo.com", "visa.com", "mastercard.com"),
             ("bank", "銀行", "網銀", "商銀", "信用卡", "credit card", "郵局", "台銀", "臺銀", "彰銀", "遠銀", "一銀", "華銀",
              "土銀", "合庫", "世華", "玉山", "中信", "台新", "永豐", "富邦", "兆豐", "花旗", "匯豐", "滙豐", "渣打", "星展",
              "richart", "hsbc", "amex", "american express", "chase online")),
    "broker": (("securities", "sinotrade", "yuanta", "masterlink", "concords", "jihsun", "capital.com.tw",
                "kgi.com", "brokerage", "futures"),
               ("schwab.com", "fidelity.com", "interactivebrokers.com", "ibkr.com", "firstrade.com", "etrade.com",
                "robinhood.com", "binance.com", "coinbase.com", "kraken.com", "okx.com", "bybit.com",
                "maicoin.com", "bitopro.com", "pscnet.com.tw", "entrust.com.tw", "cathaysec.com.tw", "tdcc.com.tw",
                "honsec.com.tw", "tssco.com.tw", "emega.com.tw", "kgieworld.com.tw", "fundrich.com.tw", "anuefund.com",
                "vanguard.com", "webull.com", "moomoo.com", "etoro.com", "tdameritrade.com", "merrilledge.com"),
               ("證券", "券商", "投信", "期貨", "元大", "凱基", "集保", "基金", "securities", "brokerage")),
    "payment": (("paypal", "linepay", "jkopay", "pxpay", "ecpay", "newebpay", "payuni", "alipay", "icashpay",
                 "easycard", "ipassmoney", "taiwanpay", "allpay", "payeasy", "pluspay"),
                ("stripe.com", "wise.com", "venmo.com", "revolut.com", "payoneer.com", "jkos.com", "opay.tw",
                 "i-pass.com.tw", "line.me", "line.biz", "piapp.com.tw", "twmp.com.tw", "skrill.com", "klarna.com",
                 "squareup.com", "cash.app"),
                ("paypal", "line pay", "支付", "錢包", "街口", "悠遊付")),
    "mail / account sign-in": (
        ("gmail", "webmail", "accounts.google.", "login.live.", "appleid.", "protonmail"),
        ("google.com", "youtube.com", "live.com", "outlook.com", "hotmail.com", "microsoft.com",
         "microsoftonline.com", "office.com", "office365.com", "apple.com", "icloud.com", "yahoo.com", "yahoo.com.tw",
         "proton.me", "fastmail.com", "zoho.com", "gmx.com", "hey.com", "tuta.com",
         "tutanota.com", "mail.com", "hinet.net", "naver.com", "qq.com", "163.com"),
        ("gmail", "outlook", "hotmail", "icloud", "google 帳", "google account", "信箱", "webmail")),
    "password manager": (("bitwarden", "1password", "lastpass", "dashlane", "nordpass", "keepersecurity"), (),
                         ("bitwarden", "1password", "lastpass", "dashlane")),
    "health system": (("hosp", "mychart", "tzuchi", "healthcare", "clinic", "vghtpe", "vghtc", "vghks", "ntuh", "cgmh",
                       "cmuh", "kmuh"),
                      ("nhi.gov.tw", "mohw.gov.tw", "cdc.gov.tw", "hpa.gov.tw", "mmh.org.tw", "cch.org.tw",
                       "femh.org.tw", "skh.org.tw", "tmuh.org.tw", "wanfang.gov.tw", "chimei.org.tw", "kfsyscc.org",
                       "edah.org.tw", "shh.org.tw", "cgh.org.tw", "ndmctsgh.edu.tw", "csh.org.tw", "ktgh.com.tw",
                       "jah.org.tw", "cych.org.tw", "ptch.org.tw", "mch.org.tw", "pohai.org.tw", "stm.org.tw",
                       "tpech.gov.taipei", "kmsh.org.tw", "kmtth.org.tw"),
                      ("健保", "醫院", "病歷", "診所", "慈濟", "馬偕", "長庚", "榮總", "彰基", "亞東紀念", "奇美", "三總",
                       "掛號", "hospital")),
}

# Ordinary phrases and sites that merely contain one of the words above. A phrase is only overlooked when
# nothing in the rest of the text hints at money or medicine (a co-branded card, a hospital's foundation).
_HARMLESS = re.compile(r"基金會(?![員議計友賺])|中信兄弟|玉山國家公園|\bfood bank\b")
_HINT = re.compile(r"治癌|癌症?(?:中心|防治)|[醫療診藥銀行證券卡貸款匯]|金控|金融|信託|投資|投顧|理財|保險|帳戶|支付|聯名|退撫|國泰|聯邦|辜公亮|敏盛|羅許|仁濟|好心肝|聖馬爾定|門諾|恩主公|行天宮|bank|hospital|clinic|medic|health"
                   r"|card|financ|invest|broker|credit|loan|fund")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_HARMLESS_HOSTS = ("databank.org", "clinicalkey.com", "clinicaltrials.gov")


LIFTABLE = ("mail / account sign-in",)


def lifted():
    """NEVER categories the owner lifted with [bitwarden] allow_never. Only LIFTABLE ones count:
    banks, brokers, payments, password managers and health stay refused whatever the config says."""
    return {c for c in (config.get("bitwarden", "allow_never", []) or []) if c in LIFTABLE}


def never_category(host="", name=""):
    """The NEVER category a host or an item name falls into, or None. Always on except for
    LIFTABLE categories named in [bitwarden] allow_never ([bitwarden] never_extra adds host substrings)."""
    off = lifted()
    h, n = (host or "").lower().rstrip("."), (name or "").casefold()
    # An address in the item name is the account's username (e.g. "springer (me@gmail.com)"), not the
    # site it logs in to, so it says nothing about the category.
    n = _EMAIL.sub(" ", n)
    rest = _HARMLESS.sub(" ", n)
    if not _HINT.search(rest):
        n = rest
    if any(h == d or h.endswith("." + d) for d in _HARMLESS_HOSTS):
        h = ""
    for cat, (subs, domains, names) in NEVER.items():
        if cat in off:
            continue
        if h and (any(s in h for s in subs) or any(h == d or h.endswith("." + d) for d in domains)):
            return cat
        if n and any(s in n for s in names):
            return cat
    first = h.split(".")[0]
    if first == "pay":
        return "payment"
    if first in ("mail", "owa") and "mail / account sign-in" not in off:
        return "mail / account sign-in"
    deny = guard.DENY_HOSTS_DEFAULT if "mail / account sign-in" not in off else \
        tuple(d for d in guard.DENY_HOSTS_DEFAULT if d not in guard.MAIL_HOSTS)
    if h and any(d in h for d in deny):
        return "mail / bank / broker"
    if h and any(str(x).lower() in h for x in config.get("bitwarden", "never_extra", []) or [] if str(x).strip()):
        return "never_extra"
    return None


# ---------- addresses ----------

def origin(uri):
    """(scheme, host, port) of an http(s) address as the browser would write it; None when it is
    anything else. "example.com" (no scheme) counts as https."""
    u = (uri or "").strip()
    if re.search(r"[\\\s\x00-\x1f]", u):      # browsers read a backslash as "/", urlsplit does not
        return None
    if "://" not in u:
        u = "https://" + u
    try:
        s = urllib.parse.urlsplit(u)
        if s.scheme.lower() not in ("http", "https") or not s.hostname:
            return None
        if re.search(r"[\u00df\u03c2\u200c\u200d]", s.hostname):     # Python and browsers disagree on the host these mean
            return None
        host = s.hostname.encode("idna").decode("ascii").lower() if not s.hostname.isascii() else s.hostname.lower()
        port = s.port
    except (ValueError, UnicodeError):
        return None
    if not re.fullmatch(r"[a-z0-9_.-]+", host):
        return None
    scheme = s.scheme.lower()
    return scheme, host, port or (443 if scheme == "https" else 80)


def registered(item):
    """{(host, port)} the item may be used on. An http:// entry stands for the https site of that host."""
    out = set()
    for u in item["uris"]:
        o = origin(u)
        if o:
            out.add((o[1], 443 if o[0] == "http" and o[2] == 80 else o[2]))
    return out


def odd_hosts(item):
    """Host-like words in the registered entries origin() can't read (a backslash, a space, an app id, a
    pattern): never used to log in, but they still say what the item is for. An app id is a host written
    backwards (com.chase.sig.android), or has the brand as one of its words (com.konylabs.capitalone)."""
    out = set()
    for u in item["uris"]:
        if origin(u) is None:
            t = re.sub(r"\s+", "", unicodedata.normalize("NFKC", urllib.parse.unquote(u))).lower()
            for v in (t.replace("\\", "/"), t.replace("\\", "")):
                for h in re.findall(r"[a-z0-9_-]+(?:\.[a-z0-9_-]+)+", v):
                    parts = h.split(".")
                    out.update([h, ".".join(parts[::-1]), *(p + ".com" for p in parts if len(p) >= 6)])
    return out


def _same_site(host, other):
    """Whether two hosts have one owner: the same registrable domain, and not one that hands out names."""
    s = recording.site(host)
    name, _, tld = s.rpartition(".")
    if not re.search("[a-z]", tld) or s != recording.site(other):       # an IP address or a bare name has no parent
        return False
    if len(tld) == 2 and "." not in name and len(name) <= 3:     # may be a public suffix site() does not know (waw.pl)
        return False
    return not any(s == d or s.endswith("." + d) or host.endswith("." + d) for d in _SHARED_HOSTS)


def assert_address(url, item, same_site=False):
    """Raise LoginStop unless url is https on a registered host:port and not in a NEVER category.
    same_site: another host of a registered host's site will do, on the same port."""
    o = origin(url)
    if o is None:
        raise LoginStop("the page has no usable web address")
    scheme, host, port = o
    cat = never_category(host)
    if cat:
        raise LoginStop(f"{host}: {cat} sites are never logged in to")
    if scheme != "https":
        raise LoginStop(f"{host}: not https, refusing to type a password")
    known = registered(item)
    if (host, port) not in known and not (same_site and any(p == port and _same_site(host, h) for h, p in known)):
        raise LoginStop(f"{host} is not an address registered in this Bitwarden item "
                        f"({'same site' if same_site else 'exact host'} and port; "
                        "add the login page's address to the item if it is the right site)")
    return host


# ---------- the CLI ----------

_PW_VAR = "DEJA_BROWSER_BW_MASTER"


class Bw:
    """The `bw` command line, with its own data directory so accounts never mix."""
    def __init__(self, appdata, command=None):
        cmd = command or config.get("bitwarden", "command", ["bw"])
        self.cmd = [cmd] if isinstance(cmd, str) else [str(c) for c in cmd]
        self.appdata = appdata
        self.key = None

    def run(self, *args, env=None, stdin=None, interactive=False, timeout=90):
        """stdout of `bw <args>`. args hold ids and object names only: secrets go in env or stdin."""
        self.appdata.mkdir(parents=True, exist_ok=True)
        e = {k: v for k, v in os.environ.items() if not k.upper().startswith(("BW_", "BITWARDENCLI_"))}
        e["BITWARDENCLI_APPDATA_DIR"] = str(self.appdata)
        if self.key:
            e["BW_SESSION"] = self.key
        if not interactive:
            e["BW_NOINTERACTION"] = "true"
        e.update(env or {})
        kw = {"stdout": subprocess.PIPE, "env": e}
        if interactive:      # bw prompts on stderr and reads the terminal itself
            kw["timeout"] = 900
        else:
            kw.update(stderr=subprocess.DEVNULL, timeout=timeout,
                      creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            kw.update({"input": stdin.encode()} if stdin is not None else {"stdin": subprocess.DEVNULL})
        try:
            r = subprocess.run([*self.cmd, *args], **kw)
        except FileNotFoundError:
            raise BwError("the Bitwarden CLI (bw) is not installed or not on PATH") from None
        except (OSError, subprocess.SubprocessError) as ex:
            err = BwError(f"bw {args[0]} did not finish ({type(ex).__name__})")
            err.unfinished = True
            raise err from None
        if r.returncode:
            raise BwError(f"bw {args[0]} failed (exit {r.returncode})")
        return r.stdout.decode("utf-8", "replace").strip()

    def json(self, *args, **kw):
        out = self.run(*args, **kw)
        try:
            return json.loads(out)
        except ValueError:
            pass
        raise BwError(f"bw {args[0]} returned something that is not JSON")   # outside except: no context kept

    def lock(self):
        """Always tried, also after an error. If lock itself fails, log out instead."""
        held, ok = self.key is not None, False
        for cmd in ("lock", "logout"):
            with contextlib.suppress(BwError):
                self.run(cmd)
                ok = True
                break
        self.key = None
        if held and not ok:
            raise BwError("could not lock the Bitwarden CLI (bw lock and bw logout both failed)")


def b64(obj):
    return base64.b64encode(json.dumps(obj, ensure_ascii=False).encode()).decode()


def _secret(key, default):
    name = config.get("bitwarden", key, default)
    try:
        return secretstore.get(name)
    except secretstore.SecretMissing as ex:
        raise LoginStop(str(ex)) from None


@contextlib.contextmanager
def unlocked(bw):
    """The agent account, logged in by API key and unlocked; locked on the way out, error or not."""
    try:
        if bw.json("status").get("status") == "unauthenticated":
            bw.run("login", "--apikey", env={"BW_CLIENTID": _secret("clientid_secret", "BW_AI_CLIENTID"),
                                             "BW_CLIENTSECRET": _secret("clientsecret_secret", "BW_AI_CLIENTSECRET")})
        bw.key = bw.run("unlock", "--passwordenv", _PW_VAR, "--raw",
                        env={_PW_VAR: _secret("password_secret", "BW_AI_PASSWORD")})
        bw.run("sync")
        yield bw
    finally:
        bw.lock()


def shared_folder():
    name = config.get("bitwarden", "shared_folder")
    if not name:
        raise LoginStop("Bitwarden login is off: set [bitwarden] shared_folder in the config")
    return name


def folder_items(bw):
    return _shared(bw)[1]


def _shared(bw):
    """(the one shared folder, its login items). An identity item (bw_fill.py) changes nothing here: neither it nor
    its hidden fields reach a login."""
    folder, raws = _open_folder(bw)
    every = set().union(*(passwords_of(i) for i in raws if i.get("type") != 4))
    return folder, [{**_item(i), "secrets": every} for i in raws if i.get("type") == 1]


def _open_folder(bw):
    """(the one shared folder, its raw items of every type). Refuses an account that can see more than that: an owner /
    admin (= a person's own account), another shared folder, or personal items."""
    want = shared_folder()
    if any(o.get("type") in (0, 1) for o in bw.json("list", "organizations")):
        raise LoginStop("this Bitwarden account is an owner / admin: use the agent's own account, a plain member")
    folders = bw.json("list", "collections")
    if [f.get("name") for f in folders] != [want]:
        raise LoginStop(f"the agent account must see exactly one shared folder, {want!r}; it sees {len(folders)}")
    items = bw.json("list", "items")
    if any(folders[0]["id"] not in (i.get("collectionIds") or []) for i in items):
        raise LoginStop("the agent account holds items outside the shared folder; it must not have any of its own")
    return folders[0], items


CAN_SAVE = ("Edit items", "Manage")
ASK_EDIT = ("The agent account needs the permission 'Edit items' on the shared folder ('View items' can't add one): ask "
            "the user to change it in the Bitwarden web vault (shared folder > Edit access), then run bw-save again")


def permission(bw, folder_id):
    """The account's permission on the shared folder, by the name the web vault uses, or None when unknown. No `bw`
    command prints it; it is read from the CLI's own data file, where the flags are kept in the clear."""
    try:
        data = json.loads((bw.appdata / "data.json").read_text(encoding="utf-8"))
        flags = next(v[folder_id] for k, v in data.items()
                     if k.startswith("user_") and k.endswith("_collection_collections") and folder_id in (v or {}))
        read_only, hidden, manage = (flags.get(k) for k in ("readOnly", "hidePasswords", "manage"))
    except (OSError, ValueError, StopIteration, AttributeError, TypeError):
        return None
    if not isinstance(read_only, bool):
        return None
    return "Manage" if manage else ("View items" if read_only else "Edit items") + (", hidden passwords" if hidden else "")


def _item(raw):
    login = raw.get("login") or {}
    return {"id": raw["id"], "name": raw.get("name") or "", "revision": raw.get("revisionDate") or "",
            "uris": [u.get("uri") or "" for u in login.get("uris") or []],
            "username": login.get("username") or "", "password": login.get("password") or "",
            "secrets": passwords_of(raw), "changed": login.get("passwordRevisionDate") or "",
            "history": [(h.get("lastUsedDate") or "", h.get("password") or "") for h in raw.get("passwordHistory") or []]}


def passwords_of(raw):
    """Every secret value of a raw item: the password, earlier ones, the code seed, hidden fields."""
    login = raw.get("login") or {}
    return {x for x in (login.get("password"), login.get("totp"),
                        *(h.get("password") for h in raw.get("passwordHistory") or []),
                        *(f.get("value") for f in raw.get("fields") or [] if f.get("type") == 1)) if x}


_TWID = re.compile(r"(?<![A-Za-z0-9])[A-Za-z][A-Da-d1289]\d{8}(?!\d)")
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")


def _passwordish(word):
    if len(word) < 8 or not word.isascii():
        return False
    lower, upper, digit = (any(f(c) for c in word) for f in (str.islower, str.isupper, str.isdigit))
    symbol = bool(re.search(r"[^\w.:/@-]", word))
    return digit and (lower or upper) and (symbol or (lower and upper and len(word) >= 10))


def holds_secret(name, passwords=()):
    """Whether an item's name contains one of the passwords, or something that looks like a password, a
    national id or a card number. Such a name is never shown."""
    low = name.casefold()
    return bool(_TWID.search(name) or _CARD.search(name) or any(p.casefold() in low for p in passwords if len(p) >= 4)
                or any(_passwordish(w) for w in name.split()))


def public_name(item):
    """The item's name without the account name some people put in it; only the id when it holds a password."""
    if holds_secret(item["name"], item["secrets"]):
        return f"(name hidden) {item['id']}"
    u = item.get("username")
    return item["name"].replace(u, "***") if u and len(u) >= 3 else item["name"]


def refusal(item):
    """Why this item may never be used, or None."""
    for h in ["", *sorted({h for h, _ in registered(item)} | odd_hosts(item))]:
        cat = never_category(h, item["name"])
        if cat:
            return f"{cat} items are never used"
    if not item["password"]:
        return "the item has no password this account can see (give it the 'View items' permission)"
    if not registered(item):
        return "the item has no web address to check the page against"
    return None


# ---------- hold after a failure, one-line log ----------

def _dir():
    d = config.data_dir() / "bitwarden"
    d.mkdir(parents=True, exist_ok=True)
    return d


def log_path():
    return _dir() / "login.log"


def _log(name, host, result):
    with open(log_path(), "a", encoding="utf-8") as f:
        f.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), "item": name, "host": host,
                            "result": result}, ensure_ascii=False) + "\n")


def _holds(update=None):
    return _state("holds.json", update)


def _rotating(update=None):
    """{item id: a password change bw-rotate has begun and not finished}. See bw_rotate.py."""
    return _state("rotating.json", update)


def _state(file, update=None):
    p = _dir() / file
    h = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    if update:
        update(h)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(h, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, p)
    return h


def _utc(s=None):
    if s is None:
        return datetime.now(timezone.utc)
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)


def check_hold(item):
    h = _holds().get(item["id"])
    if h and _utc(item["revision"]) <= _utc(h["at"]):
        raise LoginStop("an earlier login with this item did not succeed; not trying again until the item is "
                        "edited in Bitwarden or the user agrees to `bw-login --reset`")


TRIES, TRY_WINDOW = 3, 1800     # how often one password may be sent or typed, in how many seconds


def count_try(item_id):
    """Raise when the password was used too often lately, else note one more time. Trying again must not lock the account."""
    def add(s):
        for k in list(s):
            s[k] = [t for t in s[k] if (_utc() - _utc(t)).total_seconds() < TRY_WINDOW]
            if not s[k]:
                del s[k]
        if len(s.get(item_id, [])) >= TRIES:
            raise LoginStop(f"this password was used {TRIES} times in half an hour; another wrong try could lock the account. Wait, or let the user log in")
        s.setdefault(item_id, []).append(_utc().isoformat())
    _state("tries.json", add)


def reset(name):
    gone = []

    def drop(h):
        for k in [k for k, v in h.items() if name in (k, v.get("name"))]:
            gone.append(h.pop(k))
    _holds(drop)
    return {"ok": bool(gone), "reset": len(gone)}


@contextlib.contextmanager
def _one_at_a_time():
    # a lock of the operating system, not a marker file: it goes away with the process, however that ends
    with open(_dir() / "busy.lock", "a+") as f:
        try:
            if os.name == "nt":
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise LoginStop("another Bitwarden command is running") from None
        try:
            yield
        finally:
            if os.name == "nt":
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


# ---------- is the account an e-mail address ----------

_LOCAL = r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+"
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
NOT_EMAIL = "這筆的帳號不是 e-mail，可能不是這個網站的帳號"


def is_email(text):
    """What a browser takes in a type=email field (HTML's rule; an international domain in its punycode form)."""
    local, at, domain = (text or "").replace("\r", "").replace("\n", "").strip(" \t\f").partition("@")
    try:
        domain = domain.encode("idna").decode("ascii")
    except UnicodeError:
        return False
    return bool(at and re.fullmatch(_LOCAL, local) and re.fullmatch(f"{_LABEL}(?:[.]{_LABEL})*", domain))


# ---------- the page ----------

_JS_LIB = r"""
const vis = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
  return r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && s.display !== 'none' && !e.disabled };
const words = e => [e.name, e.id, e.placeholder, e.getAttribute('aria-label'), e.autocomplete,
  ...[...(e.labels || [])].map(l => l.innerText)].join(' ').toLowerCase();
const typed = [...document.querySelectorAll('input')].filter(vis)
  .filter(e => !['hidden','checkbox','radio','submit','button','image','file','range','color'].includes(e.type));
const OTP = /one-time|\botp|otp\b|totp|2fa|mfa|two.?(factor|step)|authenticator|security.?code|動態密碼|一次性|兩步驟|二階段|兩階段|簡訊/;
const CAP = /captcha|check.?code|valid(ate|ation)?.?code|verif(y|ication).?code|驗證碼|驗証碼|圖形/;
"""
_JS_PASSWORDS = "() => {" + _JS_LIB + "return typed.filter(e => e.type === 'password' && !OTP.test(words(e))).length }"
_JS_PASSWORD = "() => {" + _JS_LIB + "return typed.find(e => e.type === 'password' && !OTP.test(words(e))) || null }"
# Without a password field (sites that ask for the account first) the field must belong to a sign-in: the page
# or the form says so, and the form is no newsletter box.
_JS_USER = "() => {" + _JS_LIB + r"""
  const pw = typed.find(e => e.type === 'password');
  const SIGNIN = /(^|[^a-z])(log|sign)[-_ ]?(in|on)(form|page|user|name|btn|button|box)?(?![a-z])|\b(sso|auth)\b|登入|登錄/, NEWS = /subscribe(?!r)|newsletter|mailing.?list|訂閱|電子報/;
  const about = e => { const f = e.form || e.parentElement;
    return [words(e), f.id, f.className, f.getAttribute('name'), f.getAttribute('action'), f.innerText,
      ...[...f.querySelectorAll('input[type=submit],input[type=button],input[type=image],button')].map(b => [b.value, b.alt, b.getAttribute('aria-label')].join(' '))].join(' ').toLowerCase() };
  const page = [document.title, location.host + location.pathname, ...[...document.querySelectorAll('h1,h2')].filter(vis).map(e => e.innerText)].join(' ').toLowerCase();
  const c = typed.filter(e => ['text','email','tel',''].includes(e.type) && !/search|搜尋/.test(words(e))
    && (pw || (!NEWS.test(about(e)) && (SIGNIN.test(page) || SIGNIN.test(about(e)))))
    && (!pw || (e.form === pw.form && (e.compareDocumentPosition(pw) & Node.DOCUMENT_POSITION_FOLLOWING))));
  return (pw ? c[c.length - 1] : c.length === 1 ? c[0] : c.find(e => /user|mail|account|login|帳號/.test(words(e)))) || null }"""
# Asked only for an account that is no e-mail address: does the field take nothing else? type=email, or a pattern that
# an address meets and the account does not. The account is tried on a copy that is not part of the page.
_JS_WANTS_EMAIL = r"""(e, account) => {
  if (e.type === 'email') return true;
  if (!e.hasAttribute('pattern')) return false;
  const misses = v => { const c = e.cloneNode(); c.value = v; return c.validity.patternMismatch };
  return misses(account) && !misses('name@example.com') }"""
_JS_BUTTON = "e => {" + _JS_LIB + r"""
  const b = [...(e.form || document).querySelectorAll('button[type=submit],input[type=submit],input[type=image],button:not([type])')].filter(vis);
  return e.isConnected && b.length === 1 ? b[0] : null }"""
# Account first: the one Continue / Next button of the account field's own form. The whole label has to say so, and
# nothing about the button may name another way in ("Continue with Google"), a sign-up or a lost password.
_JS_NEXT = r"""e => {
  const shown = b => { const r = b.getBoundingClientRect(), s = getComputedStyle(b);
    return r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && s.display !== 'none' };
  const NEXT = /^(continue|next( step)?|proceed|submit|(log|sign)[ -]?in|(continue|(log|sign)[ -]?in) with (your )?e-?mail( address)?|繼續|下一步|下一頁|送出|確認|確定|登入|(以|用|使用)(電子郵件|電郵|email)(繼續|登入)|继续|登录|次へ|続ける|続行)$/;
  const OTHER = /google|apple|facebook|microsoft|twitter|github|linkedin|yahoo|amazon|discord|twitch|\b(line|sso|saml|passkey|qr)\b|sign[-_ ]?up|regist|create|forg[oe]t|reset|註冊|登記|建立|忘記|注册|忘记/;
  if (!e.isConnected || !e.form) return null;
  const f = e.form, all = new Set([...f.elements, ...f.querySelectorAll('[role=button]'),
    ...[...document.querySelectorAll('input[type=image]')].filter(b => b.form === f)]);
  const c = [...all].filter(b => (b.tagName === 'BUTTON' ? b.type !== 'reset' : b.tagName === 'INPUT'
    ? ['submit','button','image'].includes(b.type) : b.getAttribute('role') === 'button') && shown(b)).filter(b => {
    const text = b.tagName === 'INPUT' ? (b.type === 'image' ? b.alt : b.value || (b.type === 'submit' ? 'submit' : '')) : b.innerText;
    const aria = b.getAttribute('aria-label') || '', label = (text || '').trim() || aria;
    const about = [text, aria, b.id, b.name, b.title, b.getAttribute('data-tag'), b.getAttribute('data-provider'),
      ...[...b.querySelectorAll('img,svg')].map(i => i.getAttribute('alt') || i.getAttribute('aria-label') || i.textContent)].join(' ').toLowerCase();
    const looks = [b, ...b.querySelectorAll('*')].map(i => i.getAttribute('class')).join(' ').toLowerCase();     // an icon only
    return !/google|apple|facebook|microsoft|twitter|github|linkedin/.test(looks) && NEXT.test(label.toLowerCase().replace(/[^\p{L}\p{N}-]+/gu, ' ').trim()) && !OTHER.test(about) });
  return c.length === 1 ? c[0] : null }"""
_JS_ENABLED = "b => b.isConnected && !b.matches(':disabled') && b.getAttribute('aria-disabled') !== 'true'"
# what a page changes when it takes the account name: the address, the fields one can see, the account field itself
_JS_STATE = "e => {" + _JS_LIB + r"""
  return JSON.stringify([location.href, e.isConnected, e.value, e.disabled, e.readOnly, typed.map(x => [x.type, x.name, x.id])]) }"""
_JS_SENDERS = r"""  // form.elements leaves out image buttons
  const senders = f => [...f.elements, ...[...document.querySelectorAll('input[type=image]')].filter(b => b.form === f)];
"""
# every address the form can send to: its action and any button's formaction, resolved as the browser does (<base>)
_JS_ACTIONS = "e => {" + _JS_SENDERS + r"""
  return !e.form ? [] : [e.form.getAttribute('action'), ...senders(e.form).map(b => b.getAttribute('formaction'))]
    .filter(Boolean).map(a => new URL(a, document.baseURI).href) }"""
# GET puts the fields in the address. A form without a (valid) method, usually one whose script does the sending,
# is made to POST in case that script is not there yet, unless keep (contact details of bw-fill: no secret, the page stays
# as it is). true = the form or a button says GET, which is the site's choice.
_JS_GET = "(e, keep) => {" + _JS_SENDERS + r"""
  if (!e.form) return false;
  const low = v => (v || '').toLowerCase(), m = low(e.form.getAttribute('method'));
  if (!keep && !['get','post','dialog'].includes(m)) e.form.setAttribute('method', 'post');
  return m === 'get' || senders(e.form).some(b => ['submit','image'].includes(b.type) && b.hasAttribute('formmethod')
    && !['post','dialog'].includes(low(b.getAttribute('formmethod')))) }"""
# what stands in the way before the submit: an input for a code, or (short pages only, so that a settings link on a
# normal page does not count) text that asks for one or warns
_JS_OBSTACLE = "() => {" + _JS_LIB + r"""
  if (typed.some(e => OTP.test(words(e)))) return 'two-step verification';
  if (typed.some(e => CAP.test(words(e)))) return 'a CAPTCHA or verification code';
  const t = (document.body ? document.body.innerText : '').toLowerCase();
  if (t.length > 3000) return null;
  if (/unusual (activity|sign|login)|suspicious|unrecogni[sz]ed|new device|verify (it'?s|that it'?s) you|too many|account (is |has been )?locked|異常登入|異常活動|可疑|新裝置|不明裝置|帳號已?(被)?鎖|嘗試次數/.test(t))
    return 'a security warning';
  // a link or button that merely mentions codes ("Two-factor settings", "Sign in with a code") is no obstacle
  let own = t;
  for (const e of document.querySelectorAll('a,button')) { const x = e.innerText.toLowerCase().trim(); if (x) own = own.replace(x, ' ') }
  if (/two-?(step|factor)|2-step|verification code|authenticator app|兩步驟|二階段|兩階段|雙重驗證|一次性密碼|動態密碼/.test(own))
    return 'two-step verification';
  return null }"""

# The same after the submit, where a wrong "nothing" would report a login that did not happen: wording on
# buttons and links counts, more of it, and so do the page's address and any input for a code. A long page is
# judged by its title and headings.
_JS_OBSTACLE_AFTER = "() => {" + _JS_LIB + r"""
  if (typed.some(e => OTP.test(words(e)))) return 'two-step verification';
  if (typed.some(e => CAP.test(words(e)))) return 'a CAPTCHA or verification code';
  if (typed.some(e => e.type !== 'search' && /(^|[^a-z])(pass)?(code|token|pin)([^a-z]|$)/.test(words(e))
      && !/zip|post|promo|coupon|discount|gift|invit|country|area|search/.test(words(e)))) return 'two-step verification';
  if (typed.filter(e => e.maxLength === 1).length >= 3) return 'two-step verification';      // one box per digit
  if (/2fa|mfa|otp|two[-_]?(factor|step)|[/_-](verify|verification|challenge|checkpoint)([/_.-]|$)/i.test(location.pathname))
    return 'two-step verification';
  if ([...document.querySelectorAll('iframe')].filter(vis).some(f => /duosecurity|2fa|mfa|\botp\b/i.test(f.src))) return 'two-step verification';
  const all = document.body ? document.body.innerText : '';
  const t = (document.title + '\n' + (all.length > 3000
    ? [...document.querySelectorAll('h1,h2,h3,[role=heading]')].filter(vis).map(e => e.innerText).join('\n') : all)).toLowerCase();
  if (/unusual (activity|sign|login)|suspicious|unrecogni[sz]ed|new device|too many|account (is |has been )?locked|異常登入|異常活動|可疑|新裝置|不明裝置|帳號已?(被)?鎖|嘗試次數/.test(t))
    return 'a security warning';
  if (/two-?\s?(step|factor)|2-step|\b[2m]fa\b|multi-?\s?factor|authenticat(or|ion) (app|code)|passcode|one-time|\b(\d|four|six|eight)[- ]?digit|(verification|security|login|sign-?in|confirmation) code|(enter|use|sent|resend|send)( you)?( a| the| your)? code/.test(t)
      || /(verify|confirm)( that)? (your identity|it'?s (really )?you|you'?re|your (account|login|sign-?in|device|email|phone))|check your (phone|email|inbox|device|messages)|approve (the|this|your)? ?(sign|log|request|notification)|(sent|send)( you)? an? (push|notification|text|email)|security key|\bpasskey/.test(t)
      || /(texted|emailed|sent|messaged)( you)? (a|the|your) (\d.{0,8})?(code|link)|like to (verify|confirm|sign in|receive)|(was|is) (this|that|it) (really )?you\b|on your (phone|mobile|iphone|device|other device)|(one )?(last|more|final) step|try another way|(call|text) me\b/.test(t)
      || /位數字?|(在|至|到|用|從)(您|你)?的?(手機|裝置|行動裝置)|(登入|驗證)(要求|請求)|最後一步|(寄|傳|發)(到|至|給)(您|你)|是(您|你)本人/.test(t)
      || /驗證碼|驗証碼|認證碼|確認碼|安全碼|兩步驟|二步驟|二階段|兩階段|雙重(驗證|認證)|雙因[素子]|多因[素子]|多重(要素|驗證|認證)|一次性|動態密碼|(驗證|確認)(您|你)?的?(身分|身份)|身[分份](驗證|確認)|(驗證|認證)方式|\d ?位數|推播|(查看|檢查)(您|你)?的?(手機|信箱|電子郵件)/.test(t))
    return 'two-step verification';
  return null }"""
# evidence of being logged in: visible log-out controls and account menus. "Not you?" links to /logout
# and "sign out and use another account" also stand on half-finished logins, so they don't count.
_JS_EVIDENCE = "() => {" + _JS_LIB + r"""
  const seen = e => vis(e) && (!e.checkVisibility || e.checkVisibility({opacityProperty: true, visibilityProperty: true}));
  const out = new Set();       // 'log-out link' = there is one, maybe in a closed menu; 'log-out' = one can see it
  for (const e of document.querySelectorAll('a,button,summary,input[type=submit],input[type=button],[role=button],[role=menuitem],[role=link]')) {
    const shown = seen(e);
    const text = (e.innerText || '').trim(), alt = (e.getAttribute('aria-label') || e.title || (e.tagName === 'INPUT' ? e.value : '') || '').trim();
    const l = [text, alt].filter(Boolean).map(x => x.toLowerCase().replace(/[\[\]()【】［］]/g, ' ').replace(/登\s+出/, '登出').replace(/\s+/g, ' ').trim());
    if (l.some(x => /another|different|other|switch|cancel|not you|其他|別的|切換|更換|取消/.test(x))) continue;
    if (l.some(x => x.length <= 40 && /^(log|sign)[ -]?(out|off)\b|^(會員|帳號|安全)?登出/.test(x))
        || (!l.length && /[/_=-](log|sign)[-_]?(out|off)\b/i.test(e.getAttribute('href') || ''))) { out.add('log-out link'); if (shown) out.add('log-out') }
    else if (shown && l.some(x => x.length <= 60 && /\b(user|account|profile)( navigation)? menu\b|(使用者|帳號|帳戶|會員|個人)(功能)?選單/.test(x))) out.add('account menu');
  }
  return [...out] }"""
# every password field, and any field a page turned into plain text or wrote the password back into (defaultValue = the HTML)
_JS_CLEAR = """pw => { for (const e of document.querySelectorAll('input,textarea'))
  if (e.type === 'password' || e.value === pw || e.defaultValue === pw) { e.defaultValue = ''; e.value = '' } }"""
# where a field is; a page that swaps the field or its form while it is typed into changes this
_JS_PLACE = "e => !e.isConnected ? 'gone' : e.form ? 'form' : 'no form'"

# e = the password field. Ticks the unticked "I have read the privacy policy / agree to the terms" boxes of its form,
# never one that also speaks of marketing or of staying signed in. -> how many were ticked
_JS_TERMS = r"""e => {
  if (!e.form) return 0;
  let n = 0;
  for (const c of e.form.querySelectorAll('input[type=checkbox]')) {
    if (c.checked || c.disabled) continue;
    const l = (c.labels && c.labels[0]) || c.parentElement, t = (l && l !== e.form ? l.innerText || '' : '').trim();
    if (!t || t.length > 300) continue;
    const zh = /閱讀|阅读|同意|接受|遵守/.test(t) && /隱私|隐私|條款|条款|政策/.test(t);
    const en = /\b(read|agree|accept|consent)\b/i.test(t) && /\b(privacy|terms|conditions)\b/i.test(t);
    if (!(zh || en) || /行銷|营销|電子報|訂閱|订阅|優惠|推播|第三方|記住|记住|newsletter|marketing|promotion|offers|subscribe|partners|third part|remember|keep me/i.test(t)) continue;
    c.click(); if (c.checked) n++;
  }
  return n }"""

_JS_GONE = "() => {" + _JS_LIB + r"""
  const t = (document.body ? document.body.innerText : '').toLowerCase();
  return document.readyState !== 'loading' && !typed.some(e => e.type === 'password')
    && !(t.length <= 3000 && /incorrect|invalid|wrong|錯誤|不正確|失敗/.test(t)) }"""


def _obstacle(page, js=_JS_OBSTACLE):
    from . import recipe
    k = recipe.challenge(page)
    return f"a CAPTCHA ({k})" if k else page.evaluate(js)


def _first_obstacle(page, seconds=25):
    """_obstacle() of a page nothing was typed into yet. A Turnstile widget often passes by itself within
    seconds: it gets that time, and is not touched."""
    end = time.monotonic() + seconds
    while (why := _obstacle(page)) == "a CAPTCHA (turnstile)" and time.monotonic() < end:
        page.wait_for_timeout(500)
    return why


# "none" = no Turnstile on the page, "empty" = it has not passed yet, "passed" = it holds its token
_JS_TURNSTILE = """() => { const t = [...document.querySelectorAll('[name="cf-turnstile-response"]')];
  return !t.length ? 'none' : t.every(e => e.value) ? 'passed' : 'empty' }"""


def _let_turnstile_settle(page, seconds=25, pause=2.5):
    """Wait, like a person would, until a Turnstile has passed and the page's own script has taken the token over.
    China Airlines does that a second later: a click before it is ignored without a word."""
    end = time.monotonic() + seconds
    while (state := page.evaluate(_JS_TURNSTILE)) == "empty" and time.monotonic() < end:
        page.wait_for_timeout(500)
    if state == "passed":
        page.wait_for_timeout(int(pause * 1000))


def _check_title(page, host):
    cat = never_category("", page.title())
    if cat:
        raise LoginStop(f"{host}: the page's title says this is a {cat} site; never logged in to")


def _el(page, js, *arg):
    return page.evaluate_handle(js, *arg).as_element()


def _put(el, value, what):
    try:
        el.fill(value, timeout=10000)
        return el
    except Exception:
        pass                    # Playwright's message quotes the value it was typing: drop it entirely
    raise LoginStop(f"could not type into the {what} field")


def _type(page, js, value, item, what):
    """Type into the element js finds. The address is checked after the element is taken: if the page
    navigates in between, the element is dead and nothing is typed."""
    el = _el(page, js)
    if el is None:
        raise LoginStop(f"no {what} field found on the login page")
    assert_address(page.url, item, same_site=True)
    if what == "account" and not is_email(value) and el.evaluate(_JS_WANTS_EMAIL, value):
        raise LoginStop(NOT_EMAIL)      # the site would not take it, and it may be another site's account
    return _put(el, value, what)


# hosts where every name under the domain belongs to somebody else
_SHARED_HOSTS = ("github.io", "gitlab.io", "pages.dev", "workers.dev", "netlify.app", "vercel.app", "web.app",
                 "firebaseapp.com", "herokuapp.com", "onrender.com", "fly.dev", "azurewebsites.net", "amazonaws.com",
                 "cloudfront.net", "blogspot.com", "wordpress.com", "weebly.com", "wixsite.com", "myshopify.com",
                 "synology.me", "duckdns.org", "ngrok.io", "ngrok-free.app", "trycloudflare.com")


def _check_form(el, host, what="password", keep_method=False):
    """Raise LoginStop when the form around el would send the password elsewhere or in the address."""
    if el.evaluate(_JS_GET, keep_method):
        raise LoginStop(f"the form sends by GET, which puts the {what} in the address; not sent")
    for action in el.evaluate(_JS_ACTIONS):
        a = origin(action)
        shared = any(host.endswith("." + d) for d in _SHARED_HOSTS)
        if not a or a[0] != "https" or (a[1] != host and (shared or recording.site(a[1]) != recording.site(host))):
            raise LoginStop(f"the form sends to another site or without https; {what} not sent")


def _in_address(url, values):
    """Whether an address holds one of the values, as they are or URL-encoded."""
    plain = urllib.parse.unquote_plus
    return any(v in url or v in plain(url) or plain(v) in plain(url) for v in values)


def _wipe(page, password):
    """The tab may stay open for a person, and an agent can read it: leave the password neither in a field nor in
    the tab's address. True = it was in the address, so the tab was emptied."""
    with contextlib.suppress(Exception):
        page.evaluate(_JS_CLEAR, password)
    if not _in_address(page.url, [password]):
        return False
    try:
        page.goto("about:blank")
    except Exception:
        with contextlib.suppress(Exception):
            page.close()
    return True


# requests that go out whether or not the form was taken: page statistics, error reports
_TRACKING = re.compile(r"/(track(ing|er)?|analytics|telemetry|beacon|collect|logs?|logging|metrics|events?|rum|pixel|sentry|envelope|stats|tr)(?=[/.]|$)")
_ACCOUNT_CALL = re.compile(r"log[-_]?in|sign[-_]?in|auth|session|identi|password|lookup")
_QUIET = 4      # s without any reaction to Enter before the button is clicked


class _Reaction:
    """Whether the page took the account name, from just before the Enter on. In doubt it did: the name is then
    not sent a second time."""
    def __init__(self, page, el, account):
        self.page, self.el, self.account = page, el, account.lower()
        self.seen, self.missed, self.open = False, False, set()
        self.state = el.evaluate(_JS_STATE)
        self.on = {"request": self._request, "requestfinished": self._closed, "requestfailed": self._closed,
                   "popup": self._popup}

    def __enter__(self):
        for name, f in self.on.items():
            self.page.on(name, f)
        return self

    def __exit__(self, *_):
        for name, f in self.on.items():
            with contextlib.suppress(Exception):
                self.page.remove_listener(name, f)

    def _closed(self, req):
        self.open.discard(req)

    def _popup(self, _):
        self.seen = True

    def _request(self, req):
        try:
            url, kind = req.url.lower(), req.resource_type
            text = url + " " + (req.post_data_buffer or b"").decode("utf-8", "replace").lower()
            path = urllib.parse.urlsplit(url).path
            if self.account and _in_address(text, [self.account, json.dumps(self.account)[1:-1]]):
                self.seen = True
            elif req.is_navigation_request():
                self.seen = self.seen or req.frame == self.page.main_frame
            elif req.method not in ("GET", "HEAD", "OPTIONS"):
                if kind != "ping" and not (_TRACKING.search(path) and not _ACCOUNT_CALL.search(path)):
                    self.seen = True
            elif kind in ("xhr", "fetch"):
                self.open.add(req)      # may fetch a token first and send the name with it afterwards
        except Exception:
            self.seen = True

    def other_fields(self):
        try:
            return json.loads(self.el.evaluate(_JS_STATE))[-1] != json.loads(self.state)[-1]
        except Exception:               # the page went away
            return True

    def took(self):
        if not self.seen:
            try:
                self.seen = self.el.evaluate(_JS_STATE) != self.state
            except Exception:           # the page went away
                self.seen = True
        return self.seen


def _click_next(page, el, host, item, reaction, codes):
    """Click the account form's Continue button, unless something speaks against it. -> None = clicked, else why not."""
    try:
        btn = _el(el, _JS_NEXT)
        if btn is None:
            return "its form has no single button that says Continue or Next"
        if not btn.evaluate(_JS_ENABLED):
            return "the form's Continue button stayed disabled"
        assert_address(page.url, item, same_site=True)
        _check_title(page, host)
        _check_form(el, host, "account name")
        why = _obstacle(page) or codes()
    except LoginStop:
        raise
    except Exception:
        return "the page changed before its Continue button could be clicked"
    if why:
        raise LoginStop(_wants(why))
    if reaction.took() or reaction.open:
        return "the page was still busy"
    try:
        btn.click(timeout=2000)
    except Exception as ex:         # a click that navigates may raise; a timeout = it never got to the button
        reaction.missed = "Timeout" in type(ex).__name__
    return None


def _wants(why):
    if why == "two-step verification":
        why = "a code or a confirmation, e.g. sent by mail or phone (two-step verification)"
    return f"{why} before the password: that is what the site shows after the account name; no password typed"


def _await_password(page, el, host, item, seconds=10):
    """Sign-in pages that ask for the account first: Enter in the account field el, then wait for the password field.
    When the page does not react to the Enter (a button that is enabled a moment after the typing swallows it), the
    form's own Continue button is clicked, once."""
    known = page.evaluate(_JS_OBSTACLE_AFTER)

    def codes():
        """The stricter look. What the login page itself already said ("Sign in with a passkey") does not count, as
        long as it still shows the same fields."""
        why = page.evaluate(_JS_OBSTACLE_AFTER)
        return None if why == known and not reaction.other_fields() else why

    with _Reaction(page, el, item["username"]) as reaction:
        el.press("Enter")
        clicked, held = False, None
        start = time.monotonic()
        while (now := time.monotonic()) < start + seconds:
            page.wait_for_timeout(400)
            try:
                n, why = page.evaluate(_JS_PASSWORDS), _obstacle(page)
            except Exception:
                continue            # mid-navigation
            if why:
                raise LoginStop(_wants(why))
            if n:
                return
            if not clicked and now >= start + _QUIET and not reaction.took() and not reaction.open:
                held = _click_next(page, el, host, item, reaction, codes)
                if held is None:
                    clicked, start = True, time.monotonic()
        why = None
        with contextlib.suppress(Exception):
            why = codes()
        if why:
            raise LoginStop(_wants(why))
        none = "no password field appeared after the account name: "
        if reaction.took() or reaction.open:
            raise LoginStop(none + "the site reacted to it, but shows neither a password field nor a request for a code")
        if clicked and reaction.missed:
            raise LoginStop(none + "the page did not react to Enter, and its Continue button could not be clicked (something "
                            "may be covering it)")
        if clicked:
            raise LoginStop(none + "the page reacted to neither Enter nor a click on its Continue button")
        raise LoginStop(none + f"the page did not react to Enter, and {held or 'was busy'}; nothing clicked")


def login_page(page, item, before_submit=None, wait=20):
    """Fill and submit the login form on `page`, once. Returns the host; raises LoginStop otherwise."""
    if os.environ.get("DEBUG"):     # *, pw*, pw:api, ...: the browser driver would print what is typed
        raise LoginStop("the DEBUG environment variable is set, which can log what is typed; unset it")
    host = assert_address(page.url, item, same_site=True)
    _check_title(page, host)
    why = _first_obstacle(page)
    if why:
        raise LoginStop(f"{why} on the login page; not touched")
    assert_address(page.url, item, same_site=True)      # again: the wait gave the page time to go elsewhere
    if not page.evaluate(_JS_PASSWORDS):
        el = _type(page, _JS_USER, item["username"], item, "account")
        el.evaluate(_JS_GET)        # for its POST default only: an account name in the address is the site's choice
        _await_password(page, el, host, item)
    elif _el(page, _JS_USER) is not None:
        _type(page, _JS_USER, item["username"], item, "account")
    if page.evaluate(_JS_PASSWORDS) != 1:
        raise LoginStop("the page has more than one password field (sign-up or change-password form?)")
    el = _el(page, _JS_PASSWORD)
    place = el and el.evaluate(_JS_PLACE)
    if el:
        _check_form(el, host)
    _check_title(page, host)    # again: this may be the second page, or a title set late
    before = set(page.evaluate(_JS_EVIDENCE))
    el = _type(page, _JS_PASSWORD, item["password"], item, "password")
    try:
        if el.evaluate(_JS_PLACE) != place:
            raise LoginStop("the page replaced the password field or its form while it was typed into; not sent")
        if config.get("bitwarden", "accept_terms", False) is True:      # the owner's standing consent
            el.evaluate(_JS_TERMS)
        _let_turnstile_settle(page)
        _check_form(el, host)       # again: the page's script may have changed the form meanwhile
        why = _obstacle(page)       # again: a widget that was hidden or not there yet may have come up
        if why:
            raise LoginStop(f"{why} came up while the form was filled; not sent")
        if before_submit:
            before_submit()
        try:
            btn = el.evaluate_handle(_JS_BUTTON).as_element()
            btn.click(timeout=10000) if btn else el.press("Enter", timeout=10000)
        except Exception:
            pass                    # a click that navigates may raise; the outcome is judged below
        _outcome(page, wait, before)
    except BaseException as ex:
        if _wipe(page, item["password"]) and isinstance(ex, LoginStop):
            raise LoginStop(f"{ex}. The site put the password in the address: the tab was emptied, but the browser "
                            "history may still hold it", ex.result) from None
        raise
    return host


def shows_login(page):
    """Whether one can see on the page that somebody is logged in."""
    return bool(set(page.evaluate(_JS_EVIDENCE)) - {"log-out link"})


def _outcome(page, wait, before=frozenset()):
    """Logged in = for 3 s: evidence the login page did not show, no password field, no obstacle, no error text."""
    end, clear, gone = time.monotonic() + wait, 0, False
    while time.monotonic() < end:
        page.wait_for_timeout(500)
        try:
            why, gone = _obstacle(page, _JS_OBSTACLE_AFTER), page.evaluate(_JS_GONE)
            proof = set(page.evaluate(_JS_EVIDENCE)) - before
        except Exception:
            clear = 0           # mid-navigation
            continue
        if why:
            raise LoginStop(f"{why} after the password was sent; a person has to finish it", "stopped")
        clear = clear + 1 if gone and proof else 0
        if clear >= 6:
            return
    if gone:
        raise LoginStop("the password was sent and the login form is gone, but the page shows no log-out link or account menu: look at "
                        "it in this session. Logged in: go on. Not logged in: see what it asks for", "unsure")
    raise LoginStop("the site did not accept the login (still a login form or an error message)", "failed")


# ---------- one login, start to end ----------

def _find(items, name):
    hit = [i for i in items if name in (i["id"], i["name"], public_name(i))]
    if len(hit) != 1:
        raise LoginStop(f"{len(hit)} items with that name or id in the shared folder; need exactly one (see --check)")
    return hit[0]


def login(name, page_for, check=None):
    """Read the item, lock the vault, then log in on page_for(url) -> page. -> {ok, item, host, result[, reason]}
    check(item, page): bw-rotate's own conditions, asked once with the item (page None) and once with the page."""
    # until the item is read its name can't be cleaned of an account name, so neither log nor reply holds it
    host, shown, result, reason, sent = "", "(item not read)", "refused", None, []
    try:
        shared_folder()
    except LoginStop as ex:         # off: no secret read, nothing written, not even the log
        return {"ok": False, "item": shown, "host": host, "result": result, "reason": str(ex)}
    try:
        with _one_at_a_time():
            with unlocked(Bw(_dir() / "cli")) as bw:
                item = _find(folder_items(bw), name)
            shown = public_name(item)
            hosts = sorted(h for h, _ in registered(item))
            host = hosts[0] if hosts else ""
            why = refusal(item)
            if why:
                raise LoginStop(why)
            if check:
                check(item, None)
            elif item["id"] in _rotating():
                raise LoginStop("a password change for this item is half done (bw-rotate --status), so it is not known which "
                                "password the site takes")
            check_hold(item)
            page = page_for(item)
            if check:
                check(item, page)
            host = (origin(page.url) or ("", ""))[1] or host

            def hold():     # before the submit, so a killed run counts as a try
                count_try(item["id"])
                _holds(lambda h: h.update({item["id"]: {"name": shown, "at": _utc().isoformat()}}))
                sent.append(True)
            host = login_page(page, item, hold)
            _holds(lambda h: h.pop(item["id"], None))
            result = "ok"
    except LoginStop as ex:
        result, reason = ex.result, str(ex)
        if result == "unsure":
            _holds(lambda h: h.pop(item["id"], None))
    except BwError as ex:
        reason = str(ex)
    except Exception as ex:     # a browser error may quote page content: name its type only
        result, reason = "stopped" if sent else "error", f"unexpected {type(ex).__name__}"
    _log(shown, host, result)
    out = {"ok": result == "ok", "item": shown, "host": host, "result": result}
    return {**out, "reason": reason} if reason else out


# ---------- a new password for a new account ----------

KINDS = {"lower": "abcdefghijkmnopqrstuvwxyz", "upper": "ABCDEFGHJKLMNPQRSTUVWXYZ", "digits": "23456789",
         "symbols": "!@#$%*-_=+?"}         # nothing HTML, YAML or a shell reads as more than itself
_WAIT_AFTER_LOST = 600      # s: how long an unanswered `bw create` may still arrive


def new_password(length=20, kinds=tuple(KINDS)):
    """Random, at least one character of every kind."""
    while True:
        pw = "".join(_secrets.choice("".join(KINDS[k] for k in kinds)) for _ in range(length))
        if all(set(pw) & set(KINDS[k]) for k in kinds):
            return pw


# The sign-up form: the one form (or the page, for fields outside a form) with one new password field, or one and
# its confirmation. Log-in forms next to it and change-password forms don't count.
_JS_PICK = _JS_LIB + r"""
const OLD = /current|(^|[^a-z])(old|existing|original)([^a-z]|$)|old[-_]?(pass|pwd|pw)|目前|舊|原(本|有|來|始)?的?密碼|現在的?密碼/;
const AGAIN = /confirm|again|repeat|re-?_?(enter|type)|verify|match|確認|再次|再輸入|再打|重複|重新輸入|(pass(word|wd)?|pwd|pw)[-_]?2\b/;
const SIGNUP = /sign(ing)?[-_ ]?up|regist(er|ration)|(create|open|new)[-_ ](an?[-_ ]|your[-_ ]|new[-_ ]|free[-_ ])*account|\bjoin\b|enroll|註冊|申請(帳號|會員)|(建立|新增|開立)(新)?帳[號戶]|加入會員|成為會員/;
const SIGNIN = /^\s*(log|sign)[ -]?in\b|登入/, CHANGE = /(change|reset|update|recover)[-_ ]?(your |my |the )?password|(變更|修改|更改|重設)(您的|你的)?密碼/;
const textOf = list => list.map(e => [e.innerText, e.value, e.getAttribute('aria-label')].join(' ')).join(' ').toLowerCase();
const pick = () => {
  const groups = new Map(), good = [], why = [];
  for (const e of typed.filter(e => e.type === 'password' && !OTP.test(words(e)))) groups.set(e.form, [...(groups.get(e.form) || []), e]);
  const page = [document.title, location.pathname, textOf([...document.querySelectorAll('h1,h2')].filter(vis))].join(' ').toLowerCase();
  for (const [form, f] of groups) {
    const root = form || document, buttons = textOf([...root.querySelectorAll('button,input[type=submit],input[type=button]')].filter(vis));
    const about = form ? [form.id, form.className, form.getAttribute('name'), form.getAttribute('action'), buttons,
      textOf([...form.querySelectorAll('h1,h2,h3,legend')])].join(' ').toLowerCase() : buttons;
    const fresh = f.filter(e => e.autocomplete === 'new-password').length;
    const signup = SIGNUP.test(about) || (groups.size === 1 && SIGNUP.test(page));
    if (f.some(e => e.autocomplete === 'current-password' || OLD.test(words(e)))) why.push('it asks for a current password (log-in or change-password form)');
    else if (CHANGE.test(about) || (groups.size === 1 && CHANGE.test(page))) why.push('it is a change-password form');
    else if (f.length > 2) why.push('it has more than two password fields');
    else if (f.length === 2 && !(fresh === 2 || signup || AGAIN.test(words(f[1])))) why.push('its two password fields do not look like a password and its confirmation');
    else if (f.length === 1 && !(fresh || (signup && !SIGNIN.test(buttons)))) why.push('it looks like a log-in form');
    else good.push(f);
  }
  return good.length === 1 ? {fields: good[0]} : {fields: [], why: good.length ? 'more than one sign-up form on this page'
    : why.length ? 'no sign-up form on this page: ' + why[0] : 'no password field on this page'} };
"""
_JS_SIGNUP = "() => {" + _JS_PICK + "const p = pick(); return {n: p.fields.length, why: p.why || null} }"
_JS_NEW_PASSWORD = "i => {" + _JS_PICK + "return pick().fields[i] || null }"
_JS_FITS = r"""(e, sample) => { if (e.maxLength >= 0 && sample.length > e.maxLength) return 'takes at most ' + e.maxLength + ' characters';
  if (sample.length < e.minLength) return 'needs at least ' + e.minLength + ' characters';
  try { if (e.pattern && !new RegExp('^(?:' + e.pattern + ')$', 'u').test(sample)) return 'has a rule (pattern) this kind of password does not meet' } catch {}
  return null }"""
_JS_HOLDS = "(e, pw) => e.value === pw"


def _new_password_fields(page, item, sample=None):
    """The sign-up form's password fields, checked: address, form target and (with a sample of the same make) the
    fields' own length and pattern rules."""
    host = assert_address(page.url, item)
    _check_title(page, host)
    form = page.evaluate(_JS_SIGNUP)
    if not form["n"]:
        raise LoginStop(form["why"])
    els = [_el(page, _JS_NEW_PASSWORD, i) for i in range(form["n"])]
    if not all(els):
        raise LoginStop("the sign-up form changed while it was looked at")
    assert_address(page.url, item)      # after the elements are taken: if the page navigates now, they are dead
    for el in els:
        _check_form(el, host)
        why = sample and el.evaluate(_JS_FITS, sample)
        if why:
            raise LoginStop(f"the password field {why}: use other --length / --chars")
    return els


def _type_new(page, item):
    """Type the saved password into the sign-up form's fields. Nothing is pressed. On any doubt they are emptied."""
    host, pw = assert_address(page.url, item), item["password"]
    try:
        els = _new_password_fields(page, item)
        places = [el.evaluate(_JS_PLACE) for el in els]
        for el in els:
            _put(el, pw, "password")
        if [el.evaluate(_JS_PLACE) for el in els] != places or not all(_holds_value(el, pw) for el in els):
            raise LoginStop("the page replaced or changed the password while it was typed")
        assert_address(page.url, item)
        for el in els:
            _check_form(el, host)       # again: the page's script may have changed the form meanwhile
        if _in_address(page.url, [pw]):
            raise LoginStop("the page put the password in its address")
        return len(els)
    except BaseException:
        _wipe(page, pw)
        raise


def _holds_value(el, value):
    try:
        return el.evaluate(_JS_HOLDS, value)
    except Exception:
        return False


def _saving(update=None):
    """{"host:port": when a `bw create` was started that has no known end}. No account name, no password."""
    return _state("saving.json", update)


def _same_account(items, host, user):
    return [i for i in items if host in {h for h, _ in registered(i)}
            and i["username"].strip().casefold() == user.strip().casefold()]


def _create(bw, folder, item):
    """Add the item to the shared folder, once, and read it back from the server. -> its id. The only place that
    writes to Bitwarden; nothing here (or elsewhere in this module) edits, moves or deletes an item."""
    (host, port), = registered(item)
    key, err = f"{host}:{port}", None
    _saving(lambda s: s.update({key: _utc().isoformat()}))      # before the call, so a killed run counts too
    try:
        bw.run("create", "item", stdin=b64({
            "organizationId": folder["organizationId"], "collectionIds": [folder["id"]], "folderId": None, "type": 1,
            "name": item["name"], "notes": None, "favorite": False, "fields": [], "reprompt": 0, "passwordHistory": [],
            "login": {"username": item["username"], "password": item["password"], "totp": None,
                      "uris": [{"match": None, "uri": u} for u in item["uris"]]}}))
    except BwError as ex:
        err = ex
    found, unread = [], None
    for wait in (0, 3, 6, 15):      # a call that failed or timed out may still have reached the server
        if wait == 15 and not unread:
            break                   # the vault was read and the item is not in it
        time.sleep(wait)
        try:                        # reading back is safe to repeat; giving up leaves an item nobody has typed
            bw.run("sync", "--force")
            found, unread = _same_account(_shared(bw)[1], host, item["username"]), None
        except BwError as ex:
            unread = ex
        if found:
            break
    if unread:
        raise LoginStop(f"{unread}, so it is not known whether Bitwarden kept the new item: look in the shared folder "
                        "before another try. Nothing was typed into the page", "unknown") from None
    if not found and err and not err.unfinished:
        _saving(lambda s: s.pop(key, None))
        raise LoginStop("Bitwarden did not take the new item; nothing was saved or typed. " + (
            f"The permission is right, so the cause is something else ({err})" if permission(bw, folder["id"]) in CAN_SAVE else ASK_EDIT))
    if not found:
        raise LoginStop("Bitwarden gave no answer and the new item is not there (yet). Nothing was typed into the page; "
                        f"another try for {host} is refused for {_WAIT_AFTER_LOST // 60} minutes in case it still arrives", "unknown")
    _saving(lambda s: s.pop(key, None))
    if len(found) != 1 or any(found[0][k] != item[k] for k in ("name", "username", "password", "uris")):
        raise LoginStop("what Bitwarden holds for this host and account is not what was just saved; nothing was typed "
                        f"into the page. The user has to look at item {found[0]['id']}", "unknown")
    return found[0]["id"]


def save(where, user, page_for, name=None, length=20, kinds=tuple(KINDS), mark=lambda page: None):
    """New account: make a password, save it as a NEW item in the shared folder, read it back, lock the vault, then
    type it into the sign-up form page_for() returns. The form is not submitted. mark(page) runs before anything is
    saved, and again before the typing in case another process has written the session file since.
    -> {ok, item, host, result, id?, fields?, reason?}"""
    host, shown, result, reason, more, item = "", "(not saved)", "refused", None, {}, None
    try:
        shared_folder()
    except LoginStop as ex:
        return {"ok": False, "item": shown, "host": host, "result": result, "reason": str(ex)}
    try:
        with _one_at_a_time():
            if os.environ.get("DEBUG"):
                raise LoginStop("the DEBUG environment variable is set, which can log what is typed; unset it")
            o = origin(where)
            if not o or o[0] != "https":
                raise LoginStop("give the sign-up page's own host, https only (for example forum.example.com)")
            if not (user or "").strip():
                raise LoginStop("--user is needed: the account name or e-mail typed into the sign-up form")
            if not 8 <= length <= 128 or len(set(kinds)) < 2 or set(kinds) - set(KINDS):
                raise LoginStop(f"--length is 8 to 128, --chars at least two of {', '.join(KINDS)}")
            host = o[1]
            address = f"https://{host}{'' if o[2] == 443 else f':{o[2]}'}/"
            item = {"id": "", "name": (name or host).strip(), "revision": "", "uris": [address], "username": user.strip(),
                    "password": new_password(length, kinds), "secrets": set()}
            if holds_secret(item["name"]):
                raise LoginStop("the item name looks as if it holds a password, a national id or a card number")
            why = refusal(item)
            if why:
                raise LoginStop(why)
            shown = public_name(item)
            page = page_for()
            _new_password_fields(page, item, new_password(length, kinds))
            mark(page)
            with unlocked(Bw(_dir() / "cli")) as bw:
                folder, items = _shared(bw)
                if permission(bw, folder["id"]) not in (None, *CAN_SAVE):
                    raise LoginStop(ASK_EDIT)
                if _same_account(items, host, item["username"]):
                    raise LoginStop("the shared folder already has an item for this host and account; bw-save only adds "
                                    "new ones. Use bw-login, or let the user change the item in Bitwarden")
                if any(item["name"] == i["name"] for i in items):
                    raise LoginStop("the shared folder already has an item with that name; give another --name")
                at = _saving().get(f"{host}:{o[2]}")
                if at and (_utc() - _utc(at)).total_seconds() < _WAIT_AFTER_LOST:
                    raise LoginStop(f"an earlier bw-save for {host} did not finish and its item may still arrive; "
                                    f"try again {_WAIT_AFTER_LOST // 60} minutes after it")
                more["id"], result = _create(bw, folder, item), "saved_not_typed"
            mark(page)
            more["fields"] = _type_new(page, item)
            result = "ok"
    except LoginStop as ex:
        reason = str(ex)
        result = result if "id" in more else ex.result
    except BwError as ex:
        reason = str(ex)
    except Exception as ex:     # a browser error may quote what was typed: name its type only
        reason, result = f"unexpected {type(ex).__name__}", result if "id" in more else "error"
    if result == "saved_not_typed":
        reason += (". The item is in Bitwarden, but the page does not have its password: the user has to delete the item "
                   "before another try")
    _log(shown, host, f"save: {result}")
    out = {"ok": result == "ok", "item": shown, "host": host, "result": result, **more}
    return {**out, "reason": reason} if reason else out


def session_page(session, kind):
    """The tab the session has open; never one it borrowed."""
    from . import browser
    try:
        ctx = browser._ctx()
        page = browser._current(ctx, session)
    except browser.WbError as ex:
        raise LoginStop(re.sub(r"\S*://\S*", "(address)", (str(ex).splitlines() or ["no tab"])[0])[:200]) from None
    if browser.is_borrowed(session, page):
        raise LoginStop(f"this tab belongs to somebody else; open the {kind} page in your own session")
    return page


def daemon_look(session):
    """One empty action, so that the daemon reads the fields itself and still knows what to cut out when the form
    is submitted and the next page prints a password. No value is sent."""
    from . import client
    with contextlib.suppress(Exception):
        if client.enabled():
            client.call("evaluate", {"code": "0"}, session)


def cmd_save(argv):
    """`deja-browser bw-save`: works on the tab the session has open."""
    import argparse
    ap = argparse.ArgumentParser(prog="deja-browser bw-save", add_help=False)
    ap.add_argument("host")
    ap.add_argument("--user", required=True)
    ap.add_argument("--name")
    ap.add_argument("--session", default="cli")
    ap.add_argument("--length", type=int, default=20)
    ap.add_argument("--chars", default=",".join(KINDS))
    a = ap.parse_args(argv)
    from . import browser
    out = save(a.host, a.user, lambda: session_page(a.session, "sign-up"), a.name, a.length,
               tuple(k.strip() for k in a.chars.split(",") if k.strip()), lambda page: browser.mark_private(a.session, page))
    if out["ok"]:
        daemon_look(a.session)
        out["note"] = ("saved and typed into the page; the form was NOT submitted. Registering is a separate step: only "
                       "when the user asks for it. Leave the password fields alone and never read their values.")
    return out


def cmd_login(argv):
    """`deja-browser bw-login`."""
    import argparse
    ap = argparse.ArgumentParser(prog="deja-browser bw-login", add_help=False)
    ap.add_argument("item", nargs="?")
    ap.add_argument("--url")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--reset", action="store_true")
    a = ap.parse_args(argv)
    if a.check:
        try:
            shared_folder()
            with _one_at_a_time(), unlocked(Bw(_dir() / "cli")) as bw:
                folder, items = _shared(bw)
                can = permission(bw, folder["id"])
        except (LoginStop, BwError) as ex:
            return {"ok": False, "error": str(ex)}
        return {"ok": True, "shared_folder": shared_folder(), "locked": True, "permission": can or "unknown",
                "bw_save": "can add items" if can in CAN_SAVE else "not known" if can is None else ASK_EDIT,
                "items": [{"id": i["id"], "item": public_name(i), "hosts": sorted(h for h, _ in registered(i)),
                           **({"refused": refusal(i)} if refusal(i) else {})} for i in items]}
    if not a.item:
        return {"ok": False, "error": "bw-login needs an item name (see deja-browser help bw-login)"}
    if a.reset:
        try:
            shared_folder()
        except LoginStop as ex:
            return {"ok": False, "error": str(ex)}
        return reset(a.item)
    return login_in_new_tab(a.item, a.url)


def login_in_new_tab(name, address=None, check=None):
    """login() in a tab of its own, closed again unless a person has to finish the login in it."""
    from . import browser
    session = "bw-login-" + _secrets.token_hex(4)     # never a session the daemon records
    opened = []

    def page_for(item):
        url = address or next(u for u in item["uris"] if origin(u))
        o = origin(url)
        if not address and o[0] == "http":
            url = "https://" + url.split("://", 1)[1]
        elif "://" not in url:
            url = "https://" + url
        assert_address(url, item, same_site=True)
        if _in_address(url, [item["password"], *(p for p in item["secrets"] if len(p) >= 4)]):
            raise LoginStop("the login address itself contains a password or hidden value from the shared folder; "
                            "take it out of the item's address")
        opened.append(session)
        try:
            browser.wb("navigate", {"url": url}, session=session)
        except Exception as ex:     # the message quotes the address, which may hold an account name: cut it out
            raise LoginStop(re.sub(r"\S*://\S*", "(address)", (str(ex).splitlines() or ["navigate failed"])[0])[:200]) from None
        page = browser._current(browser._ctx(), session)
        page.wait_for_timeout(1500)
        return page
    out = login(name, page_for, check)
    if out["result"] in ("stopped", "failed", "unsure"):      # the password was sent: somebody looks at the tab
        out["session"] = session
    elif opened:
        with contextlib.suppress(Exception):
            browser.wb("close_session", {}, session=session)
    return out
