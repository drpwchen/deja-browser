"""gate --driver nodriver: the parts that need no browser and no nodriver."""
import json
import subprocess
from types import SimpleNamespace as NS

import pytest

from deja_browser import browser, cdpgate, recipe


def node(name, attrs=(), children=(), shadow=(), doc=None):
    return NS(node_name=name, attributes=list(attrs), children=list(children), shadow_roots=list(shadow), content_document=doc)


def test_the_widget_is_found_inside_a_closed_shadow_root():
    w = node("IFRAME", ["src", "https://challenges.cloudflare.com/x"])
    other = node("IFRAME", ["src", "https://a.test/"], doc=node("#document"))
    assert cdpgate.widget_box(node("#document", children=[other, node("DIV", shadow=[node("#fragment", children=[w])])])) is w
    assert cdpgate.widget_box(node("#document", children=[other])) is None


@pytest.mark.parametrize("stdout, want", [
    ('noise\n{"ok": true, "cleared": true, "clicks": 1}\n', {"ok": True, "cleared": True, "clicks": 1}),
    ("noise\n", None), ("", None)])
def test_the_result_line_is_read_from_the_worker(monkeypatch, stdout, want):
    seen = {}

    def fake(cmd, **kw):
        seen.update(cmd=cmd, **kw)
        return NS(stdout=stdout, returncode=3)
    monkeypatch.setattr(subprocess, "run", fake)
    r = cdpgate.run("http://127.0.0.1:1", "T", "https://a.test/?token=x", "() => null")
    assert r == want if want else (r["ok"] is False and "3" in r["error"])
    assert "token" not in " ".join(seen["cmd"]) and json.loads(seen["input"])["target"] == "T"


def test_a_worker_that_hangs_is_an_error(monkeypatch):
    def fake(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 1)
    monkeypatch.setattr(subprocess, "run", fake)
    assert cdpgate.run("http://127.0.0.1:1", "T", "u", "js")["ok"] is False


@pytest.fixture
def no_browser(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("touched the browser")
    monkeypatch.setattr(browser, "wb", boom)
    monkeypatch.setattr(cdpgate, "run", boom)


def test_refusals_come_before_the_browser(monkeypatch, no_browser):
    monkeypatch.setattr(cdpgate, "available", lambda: False)
    with pytest.raises(recipe.RecipeError, match="pip install nodriver"):
        recipe.cmd_gate("https://a.test/", driver="nodriver")
    monkeypatch.setattr(cdpgate, "available", lambda: True)
    monkeypatch.setattr(browser, "_seals", lambda: NS(active=True))
    with pytest.raises(recipe.RecipeError, match="filled-in"):
        recipe.cmd_gate("https://a.test/", driver="nodriver")
    with pytest.raises(recipe.RecipeError, match="--driver"):
        recipe.cmd_gate("https://a.test/", driver="zendriver")
    monkeypatch.setattr(recipe.guard, "check_host", lambda u: (_ for _ in ()).throw(recipe.guard.HostRefused("refused")))
    with pytest.raises(recipe.RecipeError, match="refused"):
        recipe.cmd_gate("https://bank.test/", driver="nodriver")


def test_one_clear_look_during_a_reload_is_not_cleared(monkeypatch):
    looks = iter([None, "title:Just a moment", "title:Just a moment", None, None])
    n = []
    monkeypatch.setattr(recipe, "challenge", lambda page: (n.append(1), next(looks))[1])
    assert recipe._wait_clear(NS(wait_for_timeout=lambda ms: None), 5) is True
    assert len(n) == 5
