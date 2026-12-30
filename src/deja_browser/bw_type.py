# -*- coding: utf-8 -*-
"""The agent runs the login, this types the secret.

  deja-browser bw-type --session S --field username=<selector> --field password=<selector> [--field totp=<selector>]
                       [--item I] [--via shared-folder|agent-access]

bw-login knows what a login page looks like; sites change, and then it does not. Here the agent looks at the page, says which
box is which, presses the button and judges the outcome itself, over as many pages as the site wants. What stays in code is
what an agent can't be trusted with, or can be talked out of by a page: the value never reaches it, and it goes only to the site
it belongs to. The same split as in browser-use (sensitive_data), Skyvern and 1Password's agentic autofill.

Two sources:
- shared-folder: the item from the one Bitwarden shared folder (bitwarden.py). Without --item, the only one for this site.
- agent-access: Bitwarden's own Agent Access CLI (`aac`, https://github.com/bitwarden/agent-access, early preview, installed by the user).
  The user approves each request in their own `aac listen`; no second account, no shared folder. On with
  [bitwarden] agent_access = true (or the command as a list).

Held to bitwarden.py's rules: https, the item's site only, no refused category, the form's target, the vault locked before a key is
typed, nothing secret in argv, a file, a log line, a reply or an error. The password goes only into a password box. The tab is
private from before the first key until its session closes. A password is typed at most bitwarden.TRIES times in half an hour, so that
trying again does not lock the account out.
"""
import contextlib
import json
import os
import re
import subprocess

from . import bitwarden as B
from . import browser, config
from .bitwarden import BwError, LoginStop

FIELDS = ("username", "password", "totp")
SOURCES = ("shared-folder", "agent-access")
_AAC_WAIT = 120         # s the user has to approve the request
NOTE = ("typed, nothing pressed. Go on yourself: press the button, look at the page, type the next field when it asks for it. "
        "Never read a password box.")

_JS_BOX = "(e, field) => {" + B._JS_LIB + r"""
  if (e.tagName !== 'INPUT') return 'is not an input box';
  if (field === 'password' ? e.type !== 'password' : !['text','email','tel','number', ...(field === 'totp' ? ['password'] : []), ''].includes(e.type))
    return field === 'password' ? 'is not a password box' : 'is not a text box';
  if (e.disabled || e.readOnly) return 'can not be typed into';
  return vis(e) ? null : 'is not visible' }"""


# ---------- where the login comes from ----------

def _aac_command():
    v = config.get("bitwarden", "agent_access", False)
    return ["aac"] if v is True else [v] if isinstance(v, str) and v else [str(x) for x in v] if isinstance(v, list) else []


def source(via=None):
    on = [s for s, ok in zip(SOURCES, (config.get("bitwarden", "shared_folder"), _aac_command())) if ok]
    if via and via not in SOURCES:
        raise LoginStop(f"--via is one of: {', '.join(SOURCES)}")
    if not on or (via and via not in on):
        raise LoginStop(f"{via or 'Bitwarden login'} is off: the user sets [bitwarden] shared_folder or agent_access in the config")
    return via or on[0]


def _from_folder(name, url, fields):
    with B.unlocked(B.Bw(B._dir() / "cli")) as bw:
        items = B.folder_items(bw)
        if name:
            item = B._find(items, name)
        else:
            def fits(i):
                try:
                    return bool(B.assert_address(url, i, same_site=True))
                except LoginStop:
                    return False
            hit = [i for i in items if fits(i)]
            if len(hit) != 1:
                raise LoginStop(f"{len(hit)} items of the shared folder are for this site" + (
                    "; name one with --item: " + ", ".join(f"{B.public_name(i)} ({i['id']})" for i in hit) if hit else " (see bw-login --check)"))
            item = hit[0]
        if "totp" in fields:
            try:
                item["totp"] = bw.run("get", "totp", item["id"])
            except BwError:
                item["totp"] = ""
    return item


def _from_agent_access(url):
    """One credential for the page's own host, after the user said yes to it."""
    host = B.origin(url)[1]
    try:
        r = subprocess.run([*_aac_command(), "connect", "--domain", host, "--output", "json", "--timeout", str(_AAC_WAIT)],
                           stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=_AAC_WAIT + 30,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except FileNotFoundError:
        raise LoginStop("Bitwarden's Agent Access CLI (aac) is not installed or not on PATH") from None
    except (OSError, subprocess.SubprocessError) as ex:
        raise LoginStop(f"aac did not finish ({type(ex).__name__})") from None
    if r.returncode:
        raise LoginStop({2: "aac could not connect", 4: "the user's vault has no login for this host, or they said no"}.get(
            r.returncode, f"aac failed (exit {r.returncode})") + ". The user needs `aac listen` running, paired with this computer, and approves the request there")
    try:
        c = json.loads(r.stdout.decode("utf-8", "replace"))["credential"]
        c = {k: c.get(k) or "" for k in ("credentialId", "credential_id", "username", "password", "totp", "uri", "domain")}
    except (ValueError, KeyError, TypeError, AttributeError):
        raise LoginStop("aac's answer was not understood") from None
    return {"id": f"aac:{c['credentialId'] or c['credential_id'] or host}", "name": host, "uris": [c["uri"] or c["domain"] or host], "username": c["username"],
            "password": c["password"], "totp": c["totp"], "secrets": {c["password"]} - {""}}


# ---------- the page ----------

def _boxes(page, targets):
    els = []
    for field, sel in targets:
        try:
            loc = page.locator(sel)
            n = loc.count()
        except Exception:
            raise LoginStop(f"the selector for {field} can not be used") from None
        if n != 1:
            raise LoginStop(f"{n} elements match the selector for {field}; need exactly one")
        el = loc.element_handle(timeout=5000)
        why = el.evaluate(_JS_BOX, field)
        if why:
            raise LoginStop(f"the element for {field} {why}")
        els.append(el)
    return els


def _type(page, item, targets, els):
    host = B.assert_address(page.url, item, same_site=True)
    secret = any(f != "username" for f, _ in targets)
    try:
        for (field, _), el in zip(targets, els):
            B.assert_address(page.url, item, same_site=True)        # each time: the page's script runs on every key
            B._check_form(el, host, field, keep_method=not secret)
            B._put(el, item[field], field)
        for (field, _), el in zip(targets, els):
            if not B._holds_value(el, item[field]):
                raise LoginStop(f"the page changed or replaced the {field} box while it was typed into")
            B._check_form(el, host, field, keep_method=not secret)
        B.assert_address(page.url, item, same_site=True)
    except BaseException:
        if secret:
            for el in els:                      # also when the page made something else of the value
                with contextlib.suppress(Exception):
                    el.evaluate("e => { e.defaultValue = ''; e.value = '' }")
            for v in (item["password"], item.get("totp")):
                if v:
                    B._wipe(page, v)
        raise


def type_in(targets, page_for, name=None, via=None, mark=lambda page: None):
    """targets: [(field, selector)]. page_for(targets) -> (page, targets with their @eN looked up).
    -> {ok, item, host, result: ok | refused | error, typed?, reason?, note?}"""
    out = {"ok": False, "item": "(item not read)", "host": "", "result": "refused"}
    try:
        via = source(via)
    except LoginStop as ex:         # off: no secret read, nothing written, not even the log
        return {**out, "reason": str(ex)}
    fields = [f for f, _ in targets]
    try:
        with B._one_at_a_time():
            if os.environ.get("DEBUG"):
                raise LoginStop("the DEBUG environment variable is set, which can log what is typed; unset it")
            if not fields or set(fields) - set(FIELDS) or len(set(fields)) != len(fields):
                raise LoginStop(f"--field is <field>=<selector>, each once, with a field of: {', '.join(FIELDS)}")
            page, targets = page_for(targets)
            o = B.origin(page.url)
            if not o:
                raise LoginStop("the page has no usable web address")
            out["host"] = o[1]
            B.assert_address(page.url, {"uris": [page.url]})        # https and category, before anyone is asked for anything
            B._check_title(page, o[1])
            _boxes(page, targets)
            if via == "agent-access" and name:
                raise LoginStop("--item is for the shared folder; with agent-access the page's host decides")
            item = _from_folder(name, page.url, fields) if via == "shared-folder" else _from_agent_access(page.url)
            out["item"] = B.public_name(item)
            why = B.refusal(item)
            if why:
                raise LoginStop(why)
            B.assert_address(page.url, item, same_site=True)
            missing = [f for f in fields if not item.get(f)]
            if missing:
                raise LoginStop(f"the item has no {', '.join(missing)}; nothing was typed")
            els = _boxes(page, targets)         # again: the vault took seconds, or the user minutes
            B._check_title(page, B.assert_address(page.url, item, same_site=True))
            mark(page)
            if "password" in fields:
                B.count_try(item["id"])
            _type(page, item, targets, els)
            out.update(result="ok", typed=fields, note=NOTE)
    except (LoginStop, BwError) as ex:
        out["reason"] = str(ex)
    except Exception as ex:         # a browser error may quote what was typed: name its type only
        out["result"], out["reason"] = "error", f"unexpected {type(ex).__name__}"
    out["ok"] = out["result"] == "ok"
    B._log(out["item"], out["host"], f"type {','.join(f for f in fields if f in FIELDS)}: {out['result']}")
    return out


def cmd_type(argv):
    """`deja-browser bw-type`: works on the tab the session has open."""
    import argparse
    ap = argparse.ArgumentParser(prog="deja-browser bw-type", add_help=False)
    ap.add_argument("--field", action="append", default=[])
    ap.add_argument("--item")
    ap.add_argument("--via")
    ap.add_argument("--session", default="cli")
    a = ap.parse_args(argv)

    def page_for(targets):
        page, found = B.session_page(a.session, "login"), []
        browser._tls.session = a.session        # whose snapshot an @eN comes from
        for field, sel in targets:
            if not sel:
                raise LoginStop(f"no selector for {field}")
            try:
                found.append((field, browser._sel(page, sel)))
            except browser.WbError as ex:
                raise LoginStop(re.sub(r"\S*://\S*", "(address)", str(ex))[:200]) from None
        return page, found
    targets = [(f.strip(), s.strip()) for f, _, s in (x.partition("=") for x in a.field)]
    out = type_in(targets, page_for, a.item, a.via, lambda page: browser.mark_private(a.session, page))
    if out["ok"]:
        B.daemon_look(a.session)
    return out
