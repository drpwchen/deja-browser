# -*- coding: utf-8 -*-
"""Another password for an item of the shared folder, one item at a time, in two steps.

  deja-browser bw-rotate "<item>" --session S     make a password, save it, type old and new into the open
                                                  change-password page. The form is not submitted.
  deja-browser bw-rotate "<item>" --confirm       after the submit: log in afresh with the new password. Only that ends it.
  deja-browser bw-rotate "<item>" --restore       the site kept the old password: make it the item's password again
  deja-browser bw-rotate "<item>" --accept        the user says that what Bitwarden has now is what the site takes
  deja-browser bw-rotate --status                 what is half done, and the next step

What it holds to, on top of bitwarden.py's rules (address, https, form target, categories, nothing secret shown):
- The new password is in Bitwarden, and the old one is in the item's password history, both read back from the
  server, before a key is typed. From then on both can be found there, wherever this stops. Bitwarden itself moves
  a replaced password into the history (the last five are kept).
- _set_password() holds the only call that changes an item. It sends the item back as it was read with another
  password, and compares everything else afterwards. Nothing here deletes, moves or creates an item.
- What is half done is noted in rotating.json before the first change: times and a stage, no password and no hash.
  Which password is the old one is told by the time Bitwarden put it into the history.
- A CAPTCHA or a code on the change-password page: refused before anything is saved.
"""
import contextlib
import os
import time

from . import bitwarden as B
from .bitwarden import BwError, LoginStop

ASK_EDIT = ("The agent account needs the permission 'Edit items' on the shared folder: ask the user to change it in the "
            "Bitwarden web vault (shared folder > Edit access)")
WAIT = B._WAIT_AFTER_LOST       # s: how long an unanswered `bw edit` may still arrive


# ---------- the one write ----------

def _norm(x):
    if isinstance(x, dict):
        return {k: _norm(v) for k, v in x.items() if v not in (None, "", [], {}, False)}
    return [_norm(v) for v in x] if isinstance(x, list) else x


def other_changes(before, after):
    """Names of the fields that differ, apart from the password, its date and its history."""
    def fields(raw):
        out = {k: raw.get(k) for k in ("type", "name", "notes", "fields", "favorite", "reprompt", "folderId", "organizationId")}
        out["collectionIds"] = sorted(raw.get("collectionIds") or [])
        out.update({f"login.{k}": v for k, v in (raw.get("login") or {}).items() if k not in ("password", "passwordRevisionDate")})
        return _norm(out)
    a, b = fields(before), fields(after)
    return sorted(k for k in a.keys() | b.keys() if a.get(k) != b.get(k))


def _read(bw, item_id):
    bw.run("sync", "--force")
    return bw.json("get", "item", item_id)


def _edit(bw, raw):
    """The only call in this module that changes anything in Bitwarden. The item travels on stdin."""
    bw.run("edit", "item", raw["id"], stdin=B.b64(raw))


def _set_password(bw, raw, password):
    """Give the item another password and read it back from the server. -> the raw item. LoginStop "refused" = the item
    is as it was; "unknown" = it may not be."""
    old, err = raw["login"]["password"], None
    # bw writes the history itself and ignores this one; it is sent in case some version doesn't
    history = [{"lastUsedDate": B._utc().isoformat(timespec="milliseconds").replace("+00:00", "Z"), "password": old},
               *(raw.get("passwordHistory") or [])][:5]
    try:
        _edit(bw, {**raw, "login": {**raw["login"], "password": password}, "passwordHistory": history})
    except BwError as ex:
        err = ex
    try:
        for wait in (0, 3, 6):      # a call that failed or timed out may still have reached the server
            time.sleep(wait)
            after = _read(bw, raw["id"])
            now = after["login"].get("password")
            if now != old:
                break
    except BwError as ex:
        raise LoginStop(f"{ex}, so it is not known whether Bitwarden took the change", "unknown") from None
    diff = other_changes(raw, after)
    kept = old == now or old in {h.get("password") for h in after.get("passwordHistory") or []}
    if diff or not kept:            # only this process still knows the item as it was: write it back at once
        what = "changed other fields too (" + ", ".join(diff) + ")" if diff else "did not keep the replaced password"
        with contextlib.suppress(BwError):
            _edit(bw, raw)
            last = _read(bw, raw["id"])
            if last["login"].get("password") == old and not other_changes(raw, last):
                raise LoginStop(f"Bitwarden {what}. That was undone: the item is as it was")
        raise LoginStop(f"Bitwarden {what}, and it is not certain that this was undone: the user has to look at item "
                        f"{raw['id']}", "unknown")
    if now == password:
        return after
    if now != old:
        raise LoginStop("the item holds another password than the one just saved; the one before is in its password "
                        "history", "unknown")
    if err and err.unfinished:
        raise LoginStop("Bitwarden gave no answer and the item is unchanged so far; the change may still arrive", "unknown")
    raise LoginStop("Bitwarden did not take the change; the item is as it was. " + (
        f"The permission is right, so the cause is something else ({err})"
        if B.permission(bw, raw["collectionIds"][0]) in B.CAN_SAVE else ASK_EDIT))


# ---------- what is half done ----------

# {id: {name, host, at, stage, before, old_at?, new_at?, given?}}. given: typed into the form before
# --restore began. stage: saving > saved > typing > typed; not_typed; restoring
def _note(item_id, **kw):
    B._rotating(lambda r: r.setdefault(item_id, {}).update(kw))


def _drop(item_id):
    B._rotating(lambda r: r.pop(item_id, None))


def _same(a, b):
    return a == b or (B._utc(a) == B._utc(b) != B._utc(""))


def _dates(item):
    return [item["changed"], item["history"][0][0] if item["history"] else ""]


def _where(mark, item):
    """-> (state, the old password or None). State of the item in Bitwarden: old = still / again the old password,
    new = the new one, changed = somebody else has changed it since."""
    if "old_at" not in mark:        # stopped before the read-back was noted
        if all(map(_same, _dates(item), mark["before"])):
            return "old", item["password"]
        return "new", item["history"][0][1] if item["history"] else None
    old = next((p for at, p in item["history"] if _same(at, mark["old_at"])), None)
    if item["password"] == old:
        return "old", old
    return ("new" if _same(item["changed"], mark["new_at"]) else "changed"), old


def _fresh(mark):
    return (B._utc() - B._utc(mark["at"])).total_seconds() < WAIT


def _next(mark, state):
    """What the site takes, as far as is known, and what to do."""
    stage = mark["stage"]
    if state == "gone":
        return "the item is no longer in the shared folder; when the user has sorted it out: --accept"
    if state == "changed":
        return ("somebody changed the item in Bitwarden since: ask the user which password the site takes; when Bitwarden "
                "has that one: --accept")
    if state == "old":
        return ("Bitwarden has the old password" + (", the change may still arrive: look again in ten minutes" if stage == "saving" and _fresh(mark)
                                                     else "; nothing is lost. --restore clears this note"))
    if stage in ("typing", "typed"):
        return ("Bitwarden has the new password, the old one is in the item's password history. If the form was submitted: "
                "--confirm. If it was not, or the site refused it: --restore")
    if mark.get("given"):
        return ("a --restore was interrupted: Bitwarden still has the new password, the old one is in the item's password "
                "history. Run --restore again; if the form had been submitted, the site may have taken the new one")
    return ("Bitwarden has the new password, the old one is in the item's password history. The site was never given the "
            "new one: --restore")


def _marked(name):
    marks = B._rotating()
    hit = [k for k, m in marks.items() if name in (k, m["name"])]
    if marks and not hit:       # the note has the name as it is shown; the item's own may have an account name in it
        with B.unlocked(B.Bw(B._dir() / "cli")) as bw:
            hit = [i["id"] for i in B.folder_items(bw) if i["name"] == name and i["id"] in marks]
    if len(hit) != 1:
        raise LoginStop("no half-done password change for that item (see --status)")
    return hit[0]


def _by_id(items, item_id):
    return next((i for i in items if i["id"] == item_id), None)


# ---------- the page ----------

# The change-password form: exactly one form with one field for the current password and one new one, or one and its
# confirmation. Anything that can't be told apart is not filled.
_JS_CHANGE = B._JS_PICK + r"""
const NEW = /new|新/, isOld = e => e.autocomplete === 'current-password' || (e.autocomplete !== 'new-password'
  && OLD.test(words(e)) && !NEW.test([e.name, e.id].join(' ').toLowerCase()));
const change = () => {
  const groups = new Map(), good = [], why = [];
  for (const e of typed.filter(e => e.type === 'password' && !OTP.test(words(e)))) groups.set(e.form, [...(groups.get(e.form) || []), e]);
  const page = [document.title, location.pathname, textOf([...document.querySelectorAll('h1,h2,h3')].filter(vis))].join(' ').toLowerCase();
  for (const [form, f] of groups) {
    const root = form || document, old = f.filter(isOld), fresh = f.filter(e => !isOld(e)), isNew = e => e.autocomplete === 'new-password';
    const about = [form ? [form.id, form.className, form.getAttribute('name'), form.getAttribute('action')].join(' ') : '',
      textOf([...root.querySelectorAll('h1,h2,h3,legend,button,input[type=submit],input[type=button]')].filter(vis))].join(' ').toLowerCase();
    if (!old.length) why.push('no field for the current password');
    else if (!fresh.length) why.push('no field for a new password (a log-in form?)');
    else if (old.length > 1 || fresh.length > 2) why.push('more password fields than old, new and confirmation');
    else if (!(isNew(fresh[0]) || NEW.test(words(fresh[0])) || CHANGE.test(about) || CHANGE.test(page))) why.push('it does not say that it changes the password');
    else if (fresh.length === 2 && !(fresh.every(isNew) || AGAIN.test(words(fresh[1])))) why.push('its two other fields do not look like a new password and its confirmation');
    else if (typed.some(e => root.contains(e) && !f.includes(e) && (OTP.test(words(e)) || CAP.test(words(e))))) why.push('it also asks for a code; a person has to do this one');
    else good.push([old[0], ...fresh]);
  }
  return good.length === 1 ? {fields: good[0]} : {fields: [], why: good.length ? 'more than one change-password form on this page'
    : why.length ? 'no change-password form that can be filled: ' + why.join('; ') : 'no password field on this page'} };
"""
_JS_COUNT = "() => {" + _JS_CHANGE + "const c = change(); return {n: c.fields.length, why: c.why || null} }"
_JS_FIELD = "i => {" + _JS_CHANGE + "return change().fields[i] || null }"


def _fields(page, item, sample=None):
    """[current, new(, confirmation)], checked: address, title, no CAPTCHA, form target, length and pattern rules."""
    from . import recipe
    host = B.assert_address(page.url, item)
    B._check_title(page, host)
    kind = recipe.challenge(page)
    if kind:
        raise LoginStop(f"a CAPTCHA ({kind}) on the change-password page; a person has to do this one")
    form = page.evaluate(_JS_COUNT)
    if not form["n"]:
        raise LoginStop(form["why"])
    els = [B._el(page, _JS_FIELD, i) for i in range(form["n"])]
    if not all(els):
        raise LoginStop("the change-password form changed while it was looked at")
    B.assert_address(page.url, item)        # after the elements are taken: if the page navigates now, they are dead
    for n, el in enumerate(els):
        B._check_form(el, host)
        why = n and sample and el.evaluate(B._JS_FITS, sample)
        if why:
            raise LoginStop(f"the new-password field {why}: use other --length / --chars")
    return els


def _type(page, item, old):
    """Type both passwords. Nothing is pressed. On any doubt the fields are emptied."""
    new = item["password"]
    try:
        els = _fields(page, item)
        host, values = B.assert_address(page.url, item), [old, *[new] * (len(els) - 1)]
        places = [el.evaluate(B._JS_PLACE) for el in els]
        for el, v in zip(els, values):
            B._put(el, v, "password")
        if [el.evaluate(B._JS_PLACE) for el in els] != places or not all(map(B._holds_value, els, values)):
            raise LoginStop("the page replaced or changed a password while it was typed")
        B.assert_address(page.url, item)
        for el in els:
            B._check_form(el, host)     # again: the page's script may have changed the form meanwhile
        if B._in_address(page.url, [old, new]):
            raise LoginStop("the page put a password in its address")
        return len(els)
    except BaseException:
        for v in (new, old):
            B._wipe(page, v)
        raise


# ---------- the commands ----------

def _run(name, step, act):
    """Common frame: switched on, one at a time, no DEBUG, nothing but a type name out of an unexpected error."""
    out = {"ok": False, "item": "(item not read)", "host": "", "result": "refused"}
    try:
        B.shared_folder()
    except LoginStop as ex:
        return {**out, "reason": str(ex)}
    try:
        with B._one_at_a_time():
            if os.environ.get("DEBUG"):
                raise LoginStop("the DEBUG environment variable is set, which can log what is typed; unset it")
            act(out)
            out["result"] = "ok"
    except LoginStop as ex:
        out["reason"] = str(ex)
        if out["result"] != "saved_not_typed":
            out["result"] = ex.result
    except BwError as ex:
        out["reason"] = str(ex)
    except Exception as ex:         # a browser error may quote what was typed: name its type only
        out["reason"] = f"unexpected {type(ex).__name__}"
        if out["result"] != "saved_not_typed":
            out["result"] = "error"
    out["ok"] = out["result"] == "ok"
    if out["result"] == "saved_not_typed":
        out["reason"] += (". The new password is in Bitwarden, the old one in the item's password history, and the site still "
                          "has the old one: run bw-rotate --restore before another try")
    elif out["result"] in ("unknown", "error"):
        out["reason"] += ". See bw-rotate --status"
    B._log(out["item"], out["host"], f"rotate {step}: {out['result']}")
    return out


def prepare(name, page_for, length=20, kinds=tuple(B.KINDS), mark=lambda page: None):
    """Step one. mark(page) runs before anything is saved, and again before the typing."""
    def act(out):
        if not 8 <= length <= 128 or len(set(kinds)) < 2 or set(kinds) - set(B.KINDS):
            raise LoginStop(f"--length is 8 to 128, --chars at least two of {', '.join(B.KINDS)}")
        page = page_for()
        # looked at before the vault is opened; whether the address is the item's is checked as soon as that is known
        _fields(page, {"uris": [page.url]}, B.new_password(length, kinds))
        out["host"] = B.origin(page.url)[1]
        mark(page)
        with B.unlocked(B.Bw(B._dir() / "cli")) as bw:
            folder, items = B._shared(bw)
            item = B._find(items, name)
            out["item"], out["id"] = B.public_name(item), item["id"]
            why = B.refusal(item)
            if why:
                raise LoginStop(why)
            B.assert_address(page.url, item)
            for k, m in B._rotating().items():
                state = _where(m, _by_id(items, k))[0] if _by_id(items, k) else "gone"
                if state != "old" or (m["stage"] == "saving" and _fresh(m)):
                    raise LoginStop(f"one password change at a time: {m['name']} is half done. {_next(m, state)}")
                _drop(k)
            B.check_hold(item)
            if B.permission(bw, folder["id"]) not in (None, *B.CAN_SAVE):
                raise LoginStop(ASK_EDIT)
            raw = bw.json("get", "item", item["id"])
            if raw["login"].get("totp") or raw["login"].get("fido2Credentials"):
                raise LoginStop("the item has a two-step code or a passkey; the user has to change this one")
            _note(item["id"], name=out["item"], host=out["host"], at=B._utc().isoformat(), stage="saving", before=_dates(B._item(raw)))
            try:
                item = B._item(_set_password(bw, raw, B.new_password(length, kinds)))
            except LoginStop as ex:
                if ex.result == "refused":
                    _drop(raw["id"])
                raise
            out["result"], old = "saved_not_typed", raw["login"]["password"]
            _note(item["id"], stage="saved", old_at=next(at for at, p in item["history"] if p == old), new_at=item["changed"])
        try:
            mark(page)
            _note(item["id"], stage="typing")
            out["fields"] = _type(page, item, old)
        except Exception:
            _note(item["id"], stage="not_typed")
            raise
        _note(item["id"], stage="typed")
    return _run(name, "prepare", act)


def restore(name):
    """The old password becomes the item's password again; the new one goes to the history."""
    def act(out):
        k = _marked(name)
        m = B._rotating()[k]
        out.update(item=m["name"], id=k, host=m["host"])
        with B.unlocked(B.Bw(B._dir() / "cli")) as bw:
            item = _by_id(B.folder_items(bw), k)
            state, old = _where(m, item) if item else ("gone", None)
            if state in ("gone", "changed") or (state == "old" and m["stage"] == "saving" and _fresh(m)):
                raise LoginStop(_next(m, state))
            if state == "new":
                if not old:
                    raise LoginStop("the old password is not in the item's password history any more; the user has to look", "unknown")
                # which one is the old one is noted first: the change itself puts the new one on top of the history
                _note(k, stage="restoring", given=m.get("given") or m["stage"] in ("typing", "typed"), new_at=item["changed"], old_at=next(at for at, p in item["history"] if p == old))
                _set_password(bw, bw.json("get", "item", k), old)
        _drop(k)
        out["note"] = ("Bitwarden has the old password again; the new one is in the item's password history, in case the site took "
                       "it after all. bw-login tells whether the site takes the old one.")
    return _run(name, "restore", act)


def accept(name):
    """The user's word instead of a login: what Bitwarden has now is what the site takes."""
    def act(out):
        k = _marked(name)
        m = B._rotating()[k]
        out.update(item=m["name"], id=k, host=m["host"])
        if m["stage"] == "saving" and _fresh(m):
            raise LoginStop("the change may still arrive in Bitwarden; look again in ten minutes")
        _drop(k)
        B._holds(lambda h: h.pop(k, None))
    return _run(name, "accept", act)


def status():
    """Read only."""
    try:
        B.shared_folder()
        marks = B._rotating()
        if not marks:
            return {"ok": True, "half_done": []}
        with B._one_at_a_time(), B.unlocked(B.Bw(B._dir() / "cli")) as bw:
            items = B.folder_items(bw)
    except (LoginStop, BwError) as ex:
        return {"ok": False, "error": str(ex)}
    out = []
    for k, m in marks.items():
        item = _by_id(items, k)
        state = _where(m, item)[0] if item else "gone"
        out.append({"id": k, "item": m["name"], "host": m["host"], "since": m["at"], "stage": m["stage"],
                    "bitwarden_has": state, "next": _next(m, state)})
    return {"ok": True, "half_done": out}


def confirm(name, address=None):
    """Step two: one ordinary bw-login with the new password, in a tab of its own."""
    try:
        B.shared_folder()
        with B._one_at_a_time():
            k = _marked(name)
    except (LoginStop, BwError) as ex:
        return {"ok": False, "result": "refused", "reason": str(ex)}

    def check(item, page):
        m = B._rotating().get(k) or {}
        if page is None:
            state = _where(m, item)[0] if m else "old"
            if state != "new" or m["stage"] not in ("typing", "typed"):
                raise LoginStop(_next(m, state) if m else "no half-done password change for that item")
        elif B.shows_login(page):
            raise LoginStop("the site still shows a logged-in page, which proves nothing about the new password: log out there "
                            "first, then --confirm again")
    out = B.login_in_new_tab(k, address, check)
    if out["ok"]:
        _drop(k)
        return {**out, "note": "the site takes the new password: the change is finished"}
    out["note"] = {
        "failed": "the site did not take the new password, so it most likely still has the old one: --restore, then bw-login",
        "unsure": "the new password was sent. Look at the tab: logged in = --accept; the site refused the password = --restore",
        "stopped": "the new password was sent and the tab is left to the user. When the login is seen to have worked: --accept. "
                   "When the site refused the password: --restore",
    }.get(out["result"], "not finished; both passwords are in Bitwarden (the item and its password history). If the site is still logged in, log "
                             "out there first. --status tells the next step")
    return out


def cmd_rotate(argv):
    """`deja-browser bw-rotate`."""
    import argparse
    ap = argparse.ArgumentParser(prog="deja-browser bw-rotate", add_help=False)
    ap.add_argument("item", nargs="?")
    how = ap.add_mutually_exclusive_group()
    for x in ("--confirm", "--restore", "--accept", "--status"):
        how.add_argument(x, action="store_true")
    ap.add_argument("--url")
    ap.add_argument("--session", default="cli")
    ap.add_argument("--length", type=int, default=20)
    ap.add_argument("--chars", default=",".join(B.KINDS))
    a = ap.parse_args(argv)
    if a.status:
        return status()
    if not a.item:
        return {"ok": False, "error": "bw-rotate needs an item name or id (see deja-browser help bw-rotate)"}
    if a.confirm:
        return confirm(a.item, a.url)
    if a.restore or a.accept:
        return (restore if a.restore else accept)(a.item)
    from . import browser
    out = prepare(a.item, lambda: B.session_page(a.session, "change-password"), a.length,
                  tuple(k.strip() for k in a.chars.split(",") if k.strip()), lambda page: browser.mark_private(a.session, page))
    if out["ok"]:
        B.daemon_look(a.session)
        out["note"] = ("saved and typed; the form was NOT submitted, and nothing is finished yet. Submit it, then log out of the site and "
                       "run --confirm. If the site asks for a code, a CAPTCHA or an e-mail confirmation, leave the tab to the user. "
                       "If it refuses the change: --restore. Never read the password fields.")
    return out
