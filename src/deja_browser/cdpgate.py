# -*- coding: utf-8 -*-
"""`deja-browser gate <url> --driver nodriver`: open a page and clear a Cloudflare / Turnstile check through
nodriver (plain CDP, no Playwright) in the same agent browser. Only when asked for; nothing falls back to it.

nodriver is AGPL-3.0 and is NOT bundled or a dependency: `pip install nodriver` yourself. It runs in a process
of its own (this file, `python -m deja_browser.cdpgate`), so its event loop and exit hooks never meet
Playwright's, and a hang ends with that process while the browser goes on.

Not zendriver (its fork): stop() and its exit hook send Browser.close also to a browser it only attached to
(0.20.1, read 2026-12-30), which would close the agent browser for every session.

recipe.cmd_gate opens the (blank) tab first and drops its own Playwright connection before this runs. A daemon
serving other sessions stays connected to the browser.
"""
import asyncio
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

BUDGET = 40            # seconds for the page to clear, clicks included
FIRST_CLICK = 8        # give it time to pass by itself first
CLICK_EVERY = 9
MAX_CLICKS = 2
FRAME = "challenges.cloudflare.com"


def available():
    return importlib.util.find_spec("nodriver") is not None


def run(endpoint, target_id, url, js_challenge, budget=BUDGET):
    """Parent side. -> {"ok": True, "clicks": n, "cleared": bool} | {"ok": False, "error": str}."""
    job = {"endpoint": endpoint, "target": target_id, "url": url, "js": js_challenge, "budget": budget}
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]), PYTHONIOENCODING="utf-8")
    try:
        # -P: nothing importable from the current directory. The url goes over stdin, not the command line.
        r = subprocess.run([sys.executable, "-P", "-m", "deja_browser.cdpgate"], input=json.dumps(job), env=env,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=budget + 30)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"nodriver did not finish within {budget + 30} s"}
    for line in reversed((r.stdout or "").splitlines()):
        try:
            out = json.loads(line)
        except ValueError:
            continue
        if isinstance(out, dict) and "ok" in out:
            return out
    return {"ok": False, "error": f"nodriver ended with exit code {r.returncode} and no result"}


def widget_box(doc):
    """The Turnstile <iframe> node in a pierced DOM tree (it sits in a closed shadow root), or None."""
    todo = [doc]
    while todo:
        n = todo.pop()
        a = n.attributes or []
        if n.node_name == "IFRAME" and FRAME in dict(zip(a[::2], a[1::2])).get("src", ""):
            return n
        todo += (n.children or []) + (n.shadow_roots or []) + ([n.content_document] if n.content_document else [])
    return None


async def _work(job):
    import nodriver
    from nodriver import cdp
    host, _, port = job["endpoint"].split("://", 1)[1].partition(":")
    b = await nodriver.start(host=host, port=int(port))      # host + port given: attaches, starts nothing
    tab = next((t for t in b.tabs if t.target.target_id == job["target"]), None)
    if tab is None:
        return {"ok": False, "error": "nodriver does not see the tab"}
    # without this a click in a window that is not in front does nothing (0/10 without, 5/5 with, 2026-12-30)
    await tab.send(cdp.emulation.set_focus_emulation_enabled(True))
    await tab.get(job["url"])
    js = ("JSON.stringify({c: (" + job["js"] + ")(), ready: document.readyState !== 'loading' && !!document.body, "
          "tok: !!(document.querySelector('[name=\"cf-turnstile-response\"]') || {}).value})")

    async def frame():
        n = widget_box(await tab.send(cdp.dom.get_document(-1, True)))
        if n is None:
            return None
        q = (await tab.send(cdp.dom.get_box_model(node_id=n.node_id))).content
        return q if q[2] - q[0] >= 30 and q[5] - q[1] >= 30 else None

    t0, clicks, clear = time.monotonic(), 0, 0
    while time.monotonic() - t0 < job["budget"]:
        await asyncio.sleep(1)
        try:
            st = json.loads(await tab.evaluate(js, return_by_value=True))
            q = None if st["tok"] else await frame()
        except Exception:        # mid-navigation: the page or node is gone; ask again
            clear = 0
            continue
        clear = clear + 1 if st["ready"] and not st["c"] and q is None else 0
        if clear >= 3:           # the check reloads the page: one clear look is not enough
            return {"ok": True, "cleared": True, "clicks": clicks}
        if q and clicks < MAX_CLICKS and time.monotonic() - t0 >= FIRST_CLICK + CLICK_EVERY * clicks:
            try:
                await tab.evaluate(f"window.scrollBy(0, {int(q[1])} - innerHeight / 2)")
                await asyncio.sleep(1)
                q = await frame()
                if q:
                    await tab.mouse_click(q[0] + 30, (q[1] + q[5]) / 2)
                    clicks += 1
            except Exception:
                pass
    return {"ok": True, "cleared": False, "clicks": clicks}


def main():
    job = json.loads(sys.stdin.read())
    try:
        out = asyncio.run(_work(job))
    except Exception as ex:  # noqa: BLE001 — reported to the parent
        out = {"ok": False, "error": f"nodriver: {type(ex).__name__}"}
    print(json.dumps(out), flush=True)
    os._exit(0)              # skip the library's exit hooks: the browser is not ours to stop


if __name__ == "__main__":
    main()
