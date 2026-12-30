# -*- coding: utf-8 -*-
"""Type the user's own details from Bitwarden into the text boxes of an open page.

  deja-browser bw-fill --session S --field name=<selector> --field phone=<selector> ... [--item I] [--date FORMAT]
  deja-browser bw-fill --session S --id-field national_id=<selector>         only when the user said to fill that box
  deja-browser bw-fill --check            the identity and card items, which fields they have, the approved hosts; no values

Two kinds of fields, and they are treated differently (the user's decision):
- Contact details (CONTACT: name, birthday, phone, ...) are typed and that is all. The page stays open to the agent, which goes
  on with it; nothing is hidden or cut out of replies.
- Numbers of documents and cards (NUMBERS) are not typed when they are among the --field: the reply says so. --id-field types
  them, last, and before the first key of the first one the tab is sealed (sealed.py, browser.seal) until it is closed, however
  the fill ends: no action shows anything of it any more. A seal that can't be set means no number is typed. After the seal the
  reply is made of fixed words, never of text from the page, an address or a browser error.

For both, on top of bitwarden.py's rules (https, form target, categories, the vault locked before a key is typed). One
difference: a call that types contact details only does not touch a form without a method (it sends by GET, as after an
ordinary fill); a call that types a number makes it POST first.
- Only on a host the user has put in [bitwarden] fill_hosts; a number only where the host is in fill_id_hosts as well, and only
  into a box the page itself says is for one. Both lists are empty until the user edits the config: nothing here writes to it.
- Nothing is typed but the fields named in the call, no value is in an argument, file, log line, reply or error, and nothing is
  pressed: the user confirms before the form is sent.
- It writes nothing to Bitwarden. The login commands never see an identity item (bitwarden._shared).

The page itself can send what is typed before anyone presses a button, and the site keeps what it was sent: the two host
lists are the limit there. A program that goes around this package (the browser's own port, the vault) is not held back.
"""
import contextlib
import datetime
import os
import re

from . import bitwarden as B
from . import browser, config, sealed
from .bitwarden import BwError, LoginStop

CONTACT = ("name", "birthday", "phone", "email", "postcode", "address", "company", "job_title")
# field: what the box itself, or the text of its row, has to say
NUMBERS = {
    "national_id": r"身[分份]證|證件號|證號|居留證|national.?id|identity.?(card|no|num)|\bid.?(card|no\b|num)|idno|\bssn\b|\btwid\b",
    "passport": r"護照|證件號|passport",
    "license": r"駕照|駕駛執照|證件號|licen[cs]e",
    "card_number": r"卡號|card.?(no\b|num)|cc-?num",
    "card_expiry": r"有效|到期|expir|\bexp\b|cc-?exp",
    "card_code": r"安全碼|檢查碼|檢核碼|末三碼|後三碼|\bcv[cv]2?\b|\bcsc\b|security.?code|cc-?csc",
    "card_holder": r"持卡人|card.?holder|name.?on.?(the.?)?card|cc-?name",
}
CARD = tuple(f for f in NUMBERS if f.startswith("card_"))
FIELDS = (*CONTACT, *NUMBERS)
# Bitwarden's identity has no such fields: a custom field with one of these names
CUSTOM = {"birthday": ("生日", "出生日期", "birthday", "date of birth"), "job_title": ("職稱", "job title", "position")}
WRITTEN = {"birthday": "YYYY-MM-DD", "card_expiry": "MM/YY"}      # fields made of a date, and how it is written unless told otherwise
_TOKEN = re.compile(r"YYYY|RRR|R|MM|M|DD|D")
_CARD_TOKEN = re.compile(r"YYYY|YY|MM|M")
ASK_HOST = "only the user adds a host there, for a site they have named; ask, don't edit the config yourself"
FILLED, CHANGED, EMPTY = "filled", "changed by the page", "not filled"
LEFT_OUT = "not filled: 這格要證件號碼，沒填"
ASK_ID = ("a document or card number is typed only when the user has said to fill that very box: then --id-field, every such box in one call, as the last step, "
          "because it shuts the page to you")
TYPED_BY_USER = "If the user types the number themselves, do not read this page afterwards: what they type is not hidden from you"
MOVED = "the page changed its address, form or fields while it was filled in, so the rest was left out"
OPEN = "Nothing was submitted. The page is open to you as before: go on with it. The user confirms before the form is sent."
SHUT = ("The page is shut to you until its tab is closed. Nothing was submitted. Next: handoff {message}, so the user checks the page, "
        "completes it and sends it themselves; then close_session.")


# ---------- the two lists ----------

def approved(key):
    """{(host, port)} of [bitwarden] fill_hosts / fill_id_hosts. Whole hosts only: no pattern, no http."""
    v = config.get("bitwarden", key, [])
    found = (B.origin(x) for x in (v if isinstance(v, list) else []) if isinstance(x, str))
    return {(o[1], o[2]) for o in found if o and o[0] == "https"}


def assert_approved(url, fields):
    o = B.origin(url)
    if o is None:
        raise LoginStop("the page has no usable web address")
    scheme, host, port = o
    cat = B.never_category(host)
    if cat:
        raise LoginStop(f"{host}: {cat} sites are never filled in")
    if scheme != "https":
        raise LoginStop(f"{host}: not https, nothing typed")
    if (host, port) not in approved("fill_hosts"):
        raise LoginStop(f"{host} is not in [bitwarden] fill_hosts (exact host and port): {ASK_HOST}")
    if any(f in NUMBERS for f in fields) and (host, port) not in approved("fill_id_hosts"):
        raise LoginStop(f"{host} is not in [bitwarden] fill_id_hosts, the separate list for document and card numbers: {ASK_HOST}")
    return host


# ---------- the item ----------

def _join(parts, spaced):
    """Chinese names and addresses are written without spaces."""
    parts = [p.strip() for p in parts if p and p.strip()]
    return ("" if any(re.search(r"[\u3400-\u9fff]", p) for p in parts) else spaced).join(parts)


def details(raw):
    """{field: value} of a raw identity or card item; a field it does not have is left out."""
    if raw.get("type") == 3:
        c = raw.get("card") or {}
        year, month = str(c.get("expYear") or "").strip(), str(c.get("expMonth") or "").strip()
        good = re.fullmatch(r"\d{4}", year) and re.fullmatch(r"0?[1-9]|1[0-2]", month)
        out = {"card_number": re.sub(r"[\s-]", "", c.get("number") or ""), "card_expiry": f"{year}-{int(month):02}" if good else "",
               "card_code": c.get("code"), "card_holder": c.get("cardholderName")}
        return {k: v.strip() for k, v in out.items() if v and v.strip()}
    i = raw.get("identity") or {}
    first, middle, last = (i.get(k) or "" for k in ("firstName", "middleName", "lastName"))
    lines = [i.get(k) or "" for k in ("address1", "address2", "address3")]
    chinese = re.search(r"[\u3400-\u9fff]", first + middle + last)
    area = [i.get("state") or "", i.get("city") or ""]
    out = {"name": _join([last, first, middle] if chinese else [first, middle, last], " "),
           **{k: next((f.get("value") for f in raw.get("fields") or [] if (f.get("name") or "").strip().casefold() in names and f.get("value")), "")
              for k, names in CUSTOM.items()},
           "phone": i.get("phone"), "email": i.get("email"), "postcode": i.get("postalCode"),
           "address": _join(area + lines if re.search(r"[\u3400-\u9fff]", "".join(area + lines)) else lines + area[::-1], ", "),
           "company": i.get("company"), "national_id": i.get("ssn"), "passport": i.get("passportNumber"), "license": i.get("licenseNumber")}
    return {k: v.strip() for k, v in out.items() if v and v.strip()}


def written(birthday, form):
    """The birthday, or a part of it, the way the page wants it: YYYY, R / RRR (Taiwan's year, RRR = three digits), M / MM, D / DD."""
    m = re.fullmatch(r"(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*日?", birthday) or re.fullmatch(r"(\d{4})(\d\d)(\d\d)", birthday)
    day = None
    if m:
        with contextlib.suppress(ValueError):
            day = datetime.date(*map(int, m.groups()))
    if day is None:
        raise LoginStop("the birthday in the identity item is not written as YYYY-MM-DD; the user has to change it in Bitwarden")
    roc = day.year - 1911
    parts = {"YYYY": f"{day.year:04}", "R": str(roc), "RRR": f"{roc:03}", "M": str(day.month), "MM": f"{day.month:02}", "D": str(day.day), "DD": f"{day.day:02}"}
    if roc < 1 and "R" in form:
        raise LoginStop("this birthday has no year in Taiwan's calendar")
    return _TOKEN.sub(lambda t: parts[t.group()], form)


def expiry(value, form):
    """YYYY-MM the way the page wants it: MM/YY, MMYY, MM, YY, YYYY, ..."""
    year, month = value.split("-")
    parts = {"YYYY": year, "YY": year[2:], "MM": month, "M": str(int(month))}
    return _CARD_TOKEN.sub(lambda t: parts[t.group()], form)


def _check_date(field, form):
    token = _CARD_TOKEN if field == "card_expiry" else _TOKEN
    if not token.search(form) or re.search(r"[^-/. 年月日]", token.sub("", form)):
        raise LoginStop("a birthday is written with YYYY, R or RRR (Taiwan's year), M, MM, D, DD and - / . between them, a card's expiry with "
                        "YYYY, YY, M, MM")


def shown(raw):
    """The item's name, or its id when the name holds one of the values."""
    name, low = raw.get("name") or "", (raw.get("name") or "").casefold()
    values = {*details(raw).values(), *(v for k in ("identity", "card") for v in (raw.get(k) or {}).values() if isinstance(v, str))}
    hides = B.holds_secret(name, B.passwords_of(raw)) or any(v.strip().casefold() in low for v in values if len(v.strip()) >= 2)
    return f"(name hidden) {raw['id']}" if hides or not name else name


def _pick(raws, kind, name):
    what, option = {3: ("card", "--card"), 4: ("identity", "--item")}[kind]
    found = [r for r in raws if r.get("type") == kind]
    hit = [r for r in found if name in (r["id"], r.get("name"), shown(r))] if name else found
    if len(hit) != 1:
        raise LoginStop(f"{len(hit)} {what} items {'with that name or id ' if name else ''}in the shared folder; need exactly one"
                        + ("" if name else f" (or {option}; see --check)"))
    return hit[0]


# ---------- the page ----------

_JS_BOX = "e => {" + B._JS_LIB + r"""
  if (window.top !== window) return 'is inside a frame';
  if (!(e.tagName === 'TEXTAREA' || (e.tagName === 'INPUT' && ['text','tel','email','number','search','date'].includes(e.type)))) return 'is not a text box';
  if (e.disabled || e.readOnly) return 'can not be typed into';
  return vis(e) ? null : 'is not visible' }"""
_JS_KIND = "e => e.type"
_JS_ROOM = "e => e.maxLength"         # -1: no limit
# does the page ask for this number here? The box's own words, else the text of the row it stands in
_JS_ASKS = "(e, want) => {" + B._JS_LIB + r"""
  const ID = new RegExp(want, 'i');
  if (ID.test(words(e))) return true;
  for (let p = e.parentElement, n = 0; p && n < 4 && p.tagName !== 'FORM' && p.querySelectorAll('input,select,textarea').length === 1; p = p.parentElement, n++)
    if (ID.test(p.innerText)) return true;
  return false }"""
_JS_HOLDS = "(e, v) => !e.isConnected || e.value === '' ? 0 : e.value === v ? 2 : 1"


def _check_form(el, host, fields):
    """Where the form sends. A call that types contact details only leaves the form as it is; with a number to type, a form
    without a method is made to POST, as for a password."""
    B._check_form(el, host, "details", keep_method=not any(f in NUMBERS for f in fields))


def _boxes(page, targets):
    """(host, the elements), checked: approved address, title, exactly one text box each, form target. Before any seal: the
    reasons given here may name what the agent can see for itself."""
    fields = [f for f, _, _ in targets]
    host = assert_approved(page.url, fields)
    B._check_title(page, host)
    els = []
    for field, _, sel in targets:
        try:
            n = page.locator(sel).count()
        except Exception:
            n = None
        if n is None:
            raise LoginStop(f"the selector for {field} can not be used")
        if n != 1:
            raise LoginStop(f"{n} elements match the selector for {field}; need exactly one")
        el = page.locator(sel).element_handle(timeout=5000)
        why = el.evaluate(_JS_BOX)
        if why:
            raise LoginStop(f"the element for {field} {why}")
        if field in NUMBERS and not el.evaluate(_JS_ASKS, NUMBERS[field]):
            raise LoginStop(f"the page does not say that the box for {field} is for one; the user has to type it if it is")
        _check_form(el, host, fields)
        if any(el.evaluate("(a, b) => a === b", other) for other in els):
            raise LoginStop(f"the element for {field} is already used for another field")
        els.append(el)
    assert_approved(page.url, fields)       # after the elements are taken: if the page navigates now, they are dead
    return host, els


def _ready(targets, els, values):
    """What to type into each box, all of it settled before the first key."""
    out = []
    for (field, form, _), el in zip(targets, els):
        v = values[field]
        if field == "birthday":
            v = written(v, "YYYY-MM-DD" if el.evaluate(_JS_KIND) == "date" else form)
        elif field == "card_expiry":
            v = expiry(v, form)
        room = el.evaluate(_JS_ROOM)
        if 0 <= room < len(v):
            raise LoginStop(f"the box for {field} does not take the whole value; look at how the page wants it written (--date for a "
                            "birthday), or leave this field to the user")
        out.append(v)
    return out


def _type(page, host, targets, els, ready, seal):
    """Type, contact details first; the tab is sealed before the first number. No errors from here on, only
    -> ([state of each target], the page moved?, why no number was typed or None)"""
    fields = [f for f, _, _ in targets]

    def same_page():
        assert_approved(page.url, fields)
        for el in els:
            _check_form(el, host, fields)
    states, moved, no_seal, shut = [EMPTY] * len(els), False, None, False
    order = sorted(range(len(els)), key=lambda i: fields[i] in NUMBERS)
    try:
        for i in order:
            try:                            # each time: the page's script runs on every key
                assert_approved(page.url, fields)
                _check_form(els[i], host, fields)
                gone = els[i].evaluate(B._JS_PLACE) == "gone"
            except Exception:
                moved = True
                break
            if gone:
                continue
            if fields[i] in NUMBERS and not shut:
                try:
                    seal()
                except sealed.Sealing as ex:
                    no_seal = f"the page could not be shut to you, so no document or card number was typed: {ex}"
                    break
                except Exception as ex:
                    no_seal = f"the page could not be shut to you, so no document or card number was typed ({type(ex).__name__})"
                    break
                shut = browser._tls.typing = True       # a dialog the page raises meanwhile is answered at once and not kept
            with contextlib.suppress(Exception):
                B._put(els[i], ready[i], "")
        for i, (el, v) in enumerate(zip(els, ready)):
            with contextlib.suppress(Exception):    # it can't be asked: counts as not filled
                states[i] = (EMPTY, CHANGED, FILLED)[int(el.evaluate(_JS_HOLDS, v))]
        if not moved:
            try:
                same_page()
            except Exception:
                moved = True
        return states, moved, no_seal
    finally:
        browser._tls.typing = False


# ---------- the command ----------

def fill(targets, page_for, seal, ids=(), name=None, card=None, date=None):
    """targets, ids: [(field, how a date is written or None, selector)]; a number among the targets is left out and reported, one
    among the ids is typed. page_for(all of them) -> (page, the same with their @eN looked up). seal(page) shuts the tab to the
    agent; it runs before the first number is typed.
    -> {ok, item, host, result: ok | check | refused | error, fields?, reason?, note?}"""
    out = {"ok": False, "item": "(item not read)", "host": "", "result": "refused"}
    try:
        B.shared_folder()
    except LoginStop as ex:         # off: no secret read, nothing written, not even the log
        return {**out, "reason": str(ex)}
    shut = []
    number_asked = any(f in NUMBERS for f, _, _ in (*targets, *ids))
    try:
        with B._one_at_a_time():
            if os.environ.get("DEBUG"):
                raise LoginStop("the DEBUG environment variable is set, which can log what is typed; unset it")
            if not (targets or ids) or any(f not in FIELDS or (form and f not in WRITTEN) for f, form, _ in (*targets, *ids)):
                raise LoginStop(f"--field is <field>=<selector>, with a field of: {', '.join(CONTACT)} (a part of the birthday: "
                                f"birthday:MM=<selector>); --id-field the same with: {', '.join(NUMBERS)}")
            if any(f not in NUMBERS for f, _, _ in ids):
                raise LoginStop(f"--id-field is for {', '.join(NUMBERS)}; the other fields go with --field")
            left = [f for f, _, _ in targets if f in NUMBERS]
            targets = [(f, form or (date if f == "birthday" and date else WRITTEN.get(f)), sel)
                       for f, form, sel in (*(t for t in targets if t[0] not in NUMBERS), *ids)]
            if not targets:
                raise LoginStop(f"{', '.join(left)}: 這格要證件號碼，沒填 ({ASK_ID})")
            for f, form, _ in targets:
                if f in WRITTEN:
                    _check_date(f, form)
            page, targets = page_for(targets)
            out["host"] = (B.origin(page.url) or ("", ""))[1]
            _boxes(page, targets)
            fields = [f for f, _, _ in targets]
            with B.unlocked(B.Bw(B._dir() / "cli")) as bw:
                raws = B._open_folder(bw)[1]
                items = [_pick(raws, 4, name)] if any(f not in CARD for f in fields) else []
                items += [_pick(raws, 3, card)] if any(f in CARD for f in fields) else []
            out["item"] = ", ".join(shown(r) for r in items)
            values = {k: v for r in items for k, v in details(r).items()}
            missing = list(dict.fromkeys(f for f in fields if f not in values))
            if missing:
                raise LoginStop(f"Bitwarden has no {', '.join(missing)} for this; nothing was typed. The user can add it there"
                                + "".join(f" ({f}: a custom field named {CUSTOM[f][0]})" for f in missing if f in CUSTOM) + ", or type it into the page")

            def seal_first():
                seal(page)
                shut.append(True)
            host, els = _boxes(page, targets)
            states, moved, no_seal = _type(page, host, targets, els, _ready(targets, els, values), seal_first)
            out["fields"] = [{"field": f if form in (None, WRITTEN.get(f), date) else f"{f}:{form}", "state": st} for (f, form, _), st in zip(targets, states)]
            out["fields"] += [{"field": f, "state": LEFT_OUT} for f in left]
            why = [no_seal, MOVED + (": the user should not send it as it is" if shut else "; look at the page before you go on") if moved else None,
                   "not every field holds what was typed (see fields)" if any(st != FILLED for st in states) and not (moved or no_seal) else None,
                   f"{', '.join(left)}: 這格要證件號碼，沒填 ({ASK_ID})" if left else None]
            out["result"] = "check" if any(why) else "ok"
            if any(why):
                out["reason"] = "; ".join(filter(None, why))
            out["note"] = SHUT if shut else OPEN
    except (LoginStop, BwError) as ex:
        out["reason"] = str(ex)
    except Exception as ex:         # a browser error may quote what was typed: name its type only
        out["result"], out["reason"] = "error", f"unexpected {type(ex).__name__}"
        if shut:
            out["note"] = SHUT
    out["ok"] = out["result"] == "ok"
    if number_asked and not out["ok"] and not shut:     # a number was not typed and the page is open: the user may type it
        out["reason"] = f"{out['reason']}. {TYPED_BY_USER}"
    B._log(out["item"], out["host"], f"fill {','.join(f for f, _, _ in (*targets, *ids) if f in FIELDS)}: {out['result']}")
    return out


def check():
    """Read only."""
    try:
        B.shared_folder()
        with B._one_at_a_time(), B.unlocked(B.Bw(B._dir() / "cli")) as bw:
            raws = B._open_folder(bw)[1]
    except (LoginStop, BwError) as ex:
        return {"ok": False, "error": str(ex)}

    def hosts(key):
        return sorted(h if p == 443 else f"{h}:{p}" for h, p in approved(key))

    def items(kind):
        return [{"id": r["id"], "item": shown(r), "has": [f for f in FIELDS if f in details(r)]} for r in raws if r.get("type") == kind]
    return {"ok": True, "locked": True, "fill_hosts": hosts("fill_hosts"), "fill_id_hosts": hosts("fill_id_hosts"),
            "identities": items(4), "cards": items(3)}


def cmd_fill(argv):
    """`deja-browser bw-fill`: works on the tab the session has open."""
    import argparse
    ap = argparse.ArgumentParser(prog="deja-browser bw-fill", add_help=False)
    ap.add_argument("--field", action="append", default=[])
    ap.add_argument("--id-field", action="append", default=[])
    ap.add_argument("--item")
    ap.add_argument("--card")
    ap.add_argument("--date")
    ap.add_argument("--session", default="cli")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)
    if a.check:
        return check()

    def page_for(targets):
        page, found = B.session_page(a.session, "form"), []
        browser._tls.session = a.session        # whose snapshot an @eN comes from, whose dialogs are ours to answer
        for field, form, sel in targets:
            if not sel:
                raise LoginStop(f"no selector for {field}")
            try:
                found.append((field, form, browser._sel(page, sel)))
            except browser.WbError as ex:
                raise LoginStop(re.sub(r"\S*://\S*", "(address)", str(ex))[:200]) from None
        return page, found

    def parse(given):
        out = []
        for x in given:
            what, _, sel = x.partition("=")
            field, _, form = what.partition(":")
            out.append((field.strip(), form.strip() or None, sel.strip()))
        return out
    return fill(parse(a.field), page_for, lambda page: browser.seal(a.session, page), parse(a.id_field), a.item, a.card, a.date)
