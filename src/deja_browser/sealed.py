# -*- coding: utf-8 -*-
"""Which tabs are closed to the agent because bw-fill typed a number of the user's documents or cards into them.
Contact details (name, phone, address, ...) seal nothing.

The whole tab is sealed, not the values: nothing here knows, compares or stores a value. A seal is set before the
first key and lasts until the tab is gone. It is a file in the browser profile the tab belongs to, so another process,
a restarted daemon or an edited config changes nothing about it.

  <profile>/.deja-filled/seal-<targetId>.json   a sealed tab: {site, session, browser, at, known: [...], closed}
                         ok-<targetId>          a tab opened after a seal by an ordinary session or an ordinary tab
                         sealing                a seal is being set: new tabs of ordinary sessions leave an ok file

While there is a seal, every tab of the browser is one of three:
  sealed    it has a seal file: filled in, related to such a tab by "opened by" when it was sealed, or opened by one later
  ordinary  every seal lists it as known (it was there before, and unrelated), or it has an ok file
  unknown   anything else counts as sealed: a pop-up whose opener is gone, a duplicated or restored tab, one the user
            opened by hand meanwhile
Also shut while a sealed tab is open: tabs on the site it was filled in on (they share its storage and its account).
And, once bw-fill was ever used in the profile, the browser's own pages (history lists titles and addresses).

settle() keeps this up to date from the browser's list of tabs and lifts the seals when nothing shut is left open.
Anything that can't be read counts as sealed. Stdlib only, no browser calls.
"""
import json
import os
import time
import urllib.parse
from pathlib import Path

from .recording import site

DIR = ".deja-filled"
LIFT_AFTER = 1.0            # s a sealed tab must have been gone: a list of tabs can be a moment old
RESTORE_HOLD = 24 * 3600    # s seals outlast their browser: it may offer to restore the tabs, contents included
OWN_PAGES = ("edge", "chrome", "brave", "devtools", "chrome-devtools", "chrome-extension", "extension")


class Sealing(RuntimeError):
    """A seal could not be set; nothing may be typed."""


def _bare(url):
    """The address inside view-source: / blob:, and about:history and the like as the browser rewrites them."""
    u = (url or "").strip()
    while u.lower().startswith(("view-source:", "blob:")):
        u = u.split(":", 1)[1]
    if u.lower().startswith("about:") and u.lower().split("?")[0].split("#")[0] not in ("about:blank", "about:srcdoc"):
        u = "chrome://" + u[6:]
    return u


def _split(url):
    try:
        s = urllib.parse.urlsplit(_bare(url))
        return s.scheme.lower(), (s.hostname or "").lower(), s.port
    except ValueError:
        return "", "", None


def site_of(url):
    return site(_split(url)[1])


class State:
    """What the files say. broken: they could not be read, so every tab counts as sealed."""

    def __init__(self, seals=None, ok=(), broken=False):
        self.seals, self.ok, self.broken = seals or {}, set(ok), broken

    @property
    def active(self):
        return self.broken or bool(self.seals)

    def tab(self, tid):
        """Is this tab sealed (or can't it be told)?"""
        if not self.active:
            return False
        if self.broken or not tid or tid in self.seals:
            return True
        return tid not in self.ok and not all(tid in r["known"] for r in self.seals.values())

    def on_site(self, url):
        """Is the address on the site of a sealed tab that is still open?"""
        s = site_of(url)
        return bool(s) and any(r["site"] == s and not r["closed"] for r in self.seals.values())

    def own_page(self, url, port=None):
        """A page of the browser itself, or its remote-control port, that lists other tabs' titles and addresses."""
        scheme, host, p = _split(url)
        return scheme in OWN_PAGES or (port is not None and p == port and host in ("127.0.0.1", "localhost", "::1"))

    def shut(self, tid, urls=(), port=None):
        """None for a tab the agent may see, else why not: "filled" | "site" | "own page"."""
        if self.tab(tid):
            return "filled"
        if any(self.on_site(u) for u in urls):
            return "site"
        return "own page" if any(self.own_page(u, port) for u in urls) else None


def load(d):
    """None: bw-fill was never used in this profile. Otherwise the State."""
    try:
        names = os.listdir(d)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:
        return State(broken=True)
    seals, ok = {}, set()
    for n in names:
        if n.startswith("ok-"):
            ok.add(n[3:])
        elif n.startswith("seal-") and n.endswith(".json"):
            r = _read(Path(d) / n)
            if r is not None:
                seals[n[5:-5]] = r
    return State(seals, ok)


def _read(p):
    """A seal's record; one that can't be read knows no other tab. None: it was lifted this moment."""
    for _ in range(10):
        try:
            r = json.loads(p.read_text(encoding="utf-8"))
            return {"site": str(r["site"]), "session": str(r["session"]), "browser": str(r["browser"]),
                    "known": set(r["known"]), "closed": float(r["closed"] or 0)}
        except FileNotFoundError:
            return None
        except OSError:                     # being replaced by another process
            time.sleep(0.02)
        except (ValueError, KeyError, TypeError):
            break
    return {"site": "", "session": "", "browser": "", "known": set(), "closed": 0.0}


def _write(d, tid, rec):
    p = Path(d) / f"seal-{tid}.json"
    tmp = p.with_name(f"tmp-{tid}.{os.getpid()}.{time.monotonic_ns()}")
    tmp.write_text(json.dumps({**rec, "known": sorted(rec["known"])}), encoding="utf-8")
    for i in range(10):
        try:
            os.replace(tmp, p)
            return
        except PermissionError:
            if i == 9:
                raise
            time.sleep(0.02 * (i + 1))


def _drop(p):
    try:
        Path(p).unlink(missing_ok=True)
    except OSError:
        pass


def opened(d, tid):
    """An ordinary session opened this tab itself. Nothing to note unless there is a seal, or one is being set."""
    if (Path(d) / "sealing").exists() or (load(d) or State()).active:
        (Path(d) / f"ok-{tid}").touch()


def _family(tid, targets):
    """tid and every open tab related to it by "opened by", in either direction: they can write into each other."""
    out, grew = {tid}, True
    while grew:
        grew = False
        for t, i in targets.items():
            o = i.get("openerId")
            if o and (t in out) != (o in out):
                out |= {t, o}
                grew = True
    return out


def put(d, tid, url, session, browser, tabs):
    """Seal the tab. tabs() -> ({targetId: info} now open, [targetIds the sessions file names]); called after new tabs
    have begun to leave a note, so none falls in between. Raises Sealing unless the seal is in place afterwards."""
    d = Path(d)
    if not (tid and browser):
        raise Sealing("the browser or the tab could not be identified")
    try:
        d.mkdir(parents=True, exist_ok=True)
        (d / "sealing").touch()
        try:
            targets, named = tabs()
            if targets is None or tid not in targets or named is None:
                raise Sealing("the browser's tabs could not be listed")
            st, family = load(d) or State(), _family(tid, targets)
            rec = {"site": site_of(url), "session": session, "browser": browser, "at": round(time.time(), 3), "closed": 0,
                   "known": {t for t in (*targets, *named) if t not in family and not st.tab(t)}}
            for t in (tid, *(family & set(targets) - {tid})):
                _write(d, t, rec)
        finally:
            _drop(d / "sealing")
    except OSError as ex:
        raise Sealing(f"the seal could not be written ({type(ex).__name__})") from None
    st = load(d)
    if st is None or not st.tab(tid) or tid not in st.seals:
        raise Sealing("the seal could not be read back")


def settle(d, st, targets, browser):
    """Bring the files up to date. st: load()ed BEFORE targets was asked for, so a tab sealed since is not taken for a
    closed one. browser: id of the running browser, "" when unknown."""
    if st is None or st.broken or not st.seals:
        return
    d, grew = Path(d), True
    while grew:                             # what a tab opened is what the tab is
        grew = False
        for t, i in targets.items():
            o = i.get("openerId")
            if not o or t in st.seals or not st.tab(t):
                continue
            if o in st.seals:
                st.seals[t] = {**st.seals[o], "closed": 0.0}
                _write(d, t, st.seals[t])
                grew = True
            elif not st.tab(o):
                st.ok.add(t)
                (d / f"ok-{t}").touch()
                grew = True
    now = time.time()
    for t, r in st.seals.items():
        if t not in targets and not r["closed"] and (d / f"seal-{t}.json").exists():    # gone: lifted by another process
            r["closed"] = now
            _write(d, t, r)
    if any(t in targets for t in st.seals):
        return
    shut = [t for t in targets if st.tab(t)]

    def over(r):
        gone = now - r["closed"]
        if browser and r["browser"] == browser:
            return gone >= LIFT_AFTER and not shut
        return gone >= RESTORE_HOLD and not any(site_of(targets[t].get("url")) == r["site"] for t in shut)
    if not all(over(r) for r in st.seals.values()):
        return
    for t in st.seals:                      # the seals first: without them the ok files mean nothing
        _drop(d / f"seal-{t}.json")
    if not (d / "sealing").exists():
        for t in st.ok:
            _drop(d / f"ok-{t}")
