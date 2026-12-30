# -*- coding: utf-8 -*-
"""bw-fill and the form's method: contact details leave the form as it is, a call that types a number makes a form without a method
POST first. And the reply when a number was not typed: don't read the page again if the user types it. Fake bw, fake page; the
script itself in a real browser: bench/bitwarden/e2e_fill.py."""
import pytest
from test_bitwarden import quick, vault  # noqa: F401  (fixtures)
from test_bw_fill import ALL, ID, IDS, Box, Form, fill, form  # noqa: F401  (form: fixture)

from deja_browser import bitwarden as bw
from deja_browser import bw_fill as F
from deja_browser import clihelp, config, sealed


@pytest.fixture
def method(form, monkeypatch):      # noqa: F811
    """The page's form, without a method. What _JS_GET does to it: see the script."""
    attr, evaluate = {}, Box.evaluate

    def run(self, js, *a):
        if js != bw._JS_GET:
            return evaluate(self, js, *a)
        if not (a and a[0]) and attr.get("method") not in ("get", "post", "dialog"):
            attr["method"] = "post"
        return attr.get("method") == "get"
    monkeypatch.setattr(Box, "evaluate", run)
    return attr


def test_the_script_writes_a_method_only_when_not_told_to_keep_it():
    assert bw._JS_GET.startswith("(e, keep) =>") and "if (!keep && !['get','post','dialog'].includes(m)) e.form.setAttribute" in bw._JS_GET


@pytest.mark.parametrize("before", [None, "bogus", "post", "dialog"])
def test_contact_details_leave_the_method_as_it_was(method, form, before):      # noqa: F811
    if before:
        method["method"] = before
    was = dict(method)
    assert fill(form)["ok"] and method == was


def test_a_number_that_is_left_out_leaves_the_method_as_well(method, form):      # noqa: F811
    assert fill(form, [ALL[0], ID[0][:2] + ("#national_id",)])["result"] == "check" and method == {}


def test_a_call_that_types_a_number_makes_the_form_post(method, form):      # noqa: F811
    assert fill(form, ALL, IDS)["ok"] and method == {"method": "post"}


@pytest.mark.parametrize("ids", [(), ID])
def test_a_get_form_is_still_refused(method, form, ids):      # noqa: F811
    method["method"] = "get"
    out = fill(form, ALL[:1], ids)
    assert out["result"] == "refused" and "GET" in out["reason"] and form.log == []


# ---------- a number the user may type themselves ----------

@pytest.mark.parametrize("targets", [ID, [ALL[0], *ID]])
def test_left_out(vault, form, targets):      # noqa: F811
    out = fill(form, targets)
    assert not out["ok"] and out["reason"].endswith(F.TYPED_BY_USER) and out["reason"].count(F.TYPED_BY_USER) == 1


def seal_fails(page):
    raise sealed.Sealing("disk full")


@pytest.mark.parametrize("why", ["no seal", "box not asking", "not on the number list"])
def test_asked_for_and_not_typed(vault, form, why):      # noqa: F811
    if why == "box not asking":
        form.asks = False
    if why == "not on the number list":
        config.CONFIG["bitwarden"]["fill_id_hosts"] = []
    out = fill(form, ALL[:1], ID, seal=seal_fails if why == "no seal" else None)
    assert not out["ok"] and "national_id" not in form.typed and out["reason"].endswith(F.TYPED_BY_USER), out


def test_not_said_without_cause(vault, form):      # noqa: F811
    assert "reason" not in fill(form)
    assert "reason" not in fill(form, ALL, IDS)      # typed, and the page is shut
    page = Form()
    page.matches = 0
    assert F.TYPED_BY_USER not in fill(page)["reason"]      # no number was asked for


def test_the_help_says_all_numbers_go_in_one_call():
    assert "All the numbers go in ONE call" in clihelp.RECIPE["bw-fill"]
    assert "every such box in one call" in F.ASK_ID
