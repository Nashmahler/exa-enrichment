import json
from datetime import datetime, timedelta, timezone

import pytest
import requests

from enrich.__main__ import approved, make_plan, plan_id, render
from enrich.exa import FIELDS, Exa, SearchCap
from enrich.http import HTTPFailure, call
from enrich.hubspot import HubSpot, apply_company, plan_company
from enrich.verify import check, norm

PAGE = ("Acme is a payments company headquartered in Denver, Colorado. Founded in 2019, "
        "Acme now has 1,200 employees. Acme raised a $50 million Series B in 2025.")
URL = "https://acme.example/about"


class Resp:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}
        self.content = b"" if body is None else b"x"
        self.text = json.dumps(body)

    def json(self):
        return self._body


class FakeSession:
    """Replays queued responses per (method, url-prefix) and records every request."""

    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        for (m, prefix), queue in self.routes.items():
            if m == method and url.startswith(prefix):
                r = queue.pop(0) if len(queue) > 1 else queue[0]
                if isinstance(r, Exception):
                    raise r
                return r
        raise AssertionError(f"unexpected {method} {url}")


def fact(field, value, quote, url=URL):
    return {"field": field, "value": value, "quote": quote, "url": url}


# ---------- quote check ----------

def test_check_keeps_only_word_for_word_quotes_with_value_inside():
    facts = [
        fact("hq_city", "Denver", "Acme is a payments company headquartered in Denver, Colorado."),
        fact("employees", "1200", "Acme now has 1,200 employees."),
        fact("founded_year", "2019", "Founded in 2019, Acme now has 1,200 employees."),
        fact("funding", "$50 million Series B", "Acme raised a $50 million Series B in 2025."),
        fact("hq_state", "California", "headquartered in Denver, Colorado."),        # value not in quote
        fact("employees", "1500", "Acme now has about 1,500 people."),               # paraphrased quote
        fact("hq_country", "United States", "Acme is based in the United States.", "https://other.example"),
        fact("ceo", "Jane", "Acme is a payments company headquartered in Denver"),   # unknown field
    ]
    ok, bad = check(facts, {URL: PAGE}, FIELDS)
    assert {f["field"]: f["value"] for f in ok} == {"hq_city": "Denver", "employees": "1200",
                                                    "founded_year": "2019", "funding": "$50 million Series B"}
    reasons = {r["field"] + ":" + r["value"]: r["reason"] for r in bad}
    assert reasons["hq_state:California"] == "hq_state not in quote"
    assert reasons["employees:1500"] == "quote not word for word on the cited page"
    assert reasons["hq_country:United States"] == "cited page not in the search results"
    assert reasons["ceo:Jane"] == "unknown field"


def test_norm_only_evens_out_spacing_quotes_and_dashes():
    assert norm("It\u2019s  a \u2014 test\n") == "It's a - test"
    assert norm("Founded 2019") != norm("Founded in 2019")  # words still have to match


def test_year_and_numbers_match_whole_numbers_only():
    page = "Started in 20191 as a lab. It has 12 staff."
    ok, bad = check([fact("founded_year", "2019", "Started in 20191 as a lab."),
                     fact("employees", "1", "Started in 20191 as a lab. It has 12 staff.")], {URL: page}, FIELDS)
    assert ok == [] and len(bad) == 2


def test_description_written_is_the_quote_itself():
    quote = "Acme is a payments company headquartered in Denver, Colorado."
    ok, _ = check([fact("description", "Acme does payments", quote)], {URL: PAGE}, FIELDS)
    assert ok[0]["value"] == quote


# ---------- plan rows ----------

def test_plan_fills_blanks_flags_conflicts_never_overwrites():
    company = {"city": "", "state": "Colorado", "numberofemployees": "900", "founded_year": None}
    verified = [{"field": "hq_city", "value": "Denver", "quote": "q", "url": URL},
                {"field": "hq_state", "value": "colorado", "quote": "q", "url": URL},
                {"field": "employees", "value": "1200", "quote": "q", "url": URL},
                {"field": "funding", "value": "$50M", "quote": "q", "url": URL}]
    actions = {r["field"]: r["action"] for r in plan_company(company, verified)}
    assert actions == {"hq_city": "fill", "hq_state": "same", "employees": "conflict", "funding": "note"}


# ---------- approval, in code ----------

def make_plan_dict(created=None):
    entries = [{"id": "1", "name": "Acme", "domain": "acme.example", "changes": []}]
    return {"plan_id": plan_id(entries), "created": (created or datetime.now(timezone.utc)).isoformat(),
            "entries": entries}


def test_apply_needs_the_exact_plan_id():
    p = make_plan_dict()
    assert approved(p, p["plan_id"]) is None
    assert "does not match" in approved(p, "abc123")


def test_edited_plan_file_is_refused():
    p = make_plan_dict()
    p["entries"][0]["changes"] = [{"action": "fill", "property": "city", "new": "Evil"}]
    assert approved(p, p["plan_id"]) == "plan file was edited after it was made"


def test_stale_plan_is_refused():
    p = make_plan_dict(datetime.now(timezone.utc) - timedelta(hours=80))
    assert "older than 72 hours" in approved(p, p["plan_id"])


# ---------- apply: re-check, all or nothing, idempotent ----------

HS = "https://api.hubapi.com"


def entry():
    return {"id": "7", "name": "Acme", "changes": [
        {"field": "hq_city", "property": "city", "current": None, "new": "Denver", "action": "fill", "quote": "q", "url": URL},
        {"field": "founded_year", "property": "founded_year", "current": None, "new": "2019", "action": "fill", "quote": "q", "url": URL},
        {"field": "funding", "property": None, "current": None, "new": "$50M", "action": "note", "quote": "q", "url": URL}]}


def test_apply_writes_blank_fields_in_one_patch_and_skips_fields_edited_since():
    s = FakeSession({("GET", f"{HS}/crm/v3/objects/companies/7"): [Resp(body={"properties": {"city": "Boulder", "founded_year": ""}})],
                     ("PATCH", f"{HS}/crm/v3/objects/companies/7"): [Resp(body={})],
                     ("POST", f"{HS}/crm/v3/objects/notes"): [Resp(body={"id": "n1"})]})
    r = apply_company(HubSpot(s, "k"), entry())
    patches = [c for c in s.calls if c[0] == "PATCH"]
    assert len(patches) == 1 and patches[0][2]["json"] == {"properties": {"founded_year": "2019"}}
    assert r["written"] == ["founded_year"] and r["note"] == "added"
    assert "city: changed in HubSpot" in r["skipped"][0]


def test_second_run_writes_nothing():
    s = FakeSession({("GET", f"{HS}/crm/v3/objects/companies/7"): [Resp(body={"properties": {"city": "Denver", "founded_year": "2019"}})]})
    r = apply_company(HubSpot(s, "k"), entry())
    assert r["written"] == [] and not any(c[0] in ("PATCH", "POST") for c in s.calls)  # no write, no duplicate note


def test_note_failure_is_reported_not_fatal():
    s = FakeSession({("GET", f"{HS}/crm/v3/objects/companies/7"): [Resp(body={"properties": {}})],
                     ("PATCH", f"{HS}/crm/v3/objects/companies/7"): [Resp(body={})],
                     ("POST", f"{HS}/crm/v3/objects/notes"): [Resp(403, {"message": "missing scope"})]})
    r = apply_company(HubSpot(s, "k"), entry())
    assert r["written"] == ["city", "founded_year"] and r["note"] == "failed (403)"


# ---------- retries ----------

def test_retries_on_429_then_succeeds_and_respects_retry_after():
    waits = []
    s = FakeSession({("GET", "https://x"): [Resp(429, {}, {"Retry-After": "3"}), Resp(503, {}), Resp(body={"ok": 1})]})
    assert call(s, "GET", "https://x", sleep=waits.append) == {"ok": 1}
    assert waits == [3, 4]


def test_gives_up_after_four_attempts_and_never_retries_a_400():
    s = FakeSession({("GET", "https://x"): [Resp(500, {})]})
    with pytest.raises(HTTPFailure):
        call(s, "GET", "https://x", sleep=lambda _: None)
    assert len(s.calls) == 4
    s2 = FakeSession({("GET", "https://y"): [Resp(400, {"error": "bad"})]})
    with pytest.raises(HTTPFailure):
        call(s2, "GET", "https://y", sleep=lambda _: None)
    assert len(s2.calls) == 1


def test_connection_errors_are_retried():
    s = FakeSession({("GET", "https://x"): [requests.ConnectionError("reset"), Resp(body={"ok": 1})]})
    assert call(s, "GET", "https://x", sleep=lambda _: None) == {"ok": 1}


# ---------- end to end: plan never writes, cap holds ----------

def exa_reply():
    return Resp(body={"results": [{"url": URL, "title": "Acme", "text": PAGE}], "costDollars": {"total": 0.012},
                      "output": {"content": {"facts": [
                          fact("hq_city", "Denver", "Acme is a payments company headquartered in Denver, Colorado."),
                          fact("employees", "1500", "Acme has 1,500 employees.")]}, "grounding": []}})


def test_plan_end_to_end_makes_no_hubspot_writes_and_respects_cap():
    companies = {"results": [{"id": str(i), "properties": {"name": f"Co{i}", "domain": f"co{i}.example"}} for i in range(3)]}
    s = FakeSession({("GET", f"{HS}/crm/v3/objects/companies"): [Resp(body=companies)],
                     ("POST", "https://api.exa.ai/search"): [exa_reply()]})
    plan = make_plan(HubSpot(s, "k"), Exa(s, "e", cap=2))
    assert not any(m in ("PATCH", "PUT", "DELETE") or (m == "POST" and "hubapi" in u) for m, u, _ in s.calls)
    assert plan["exa_searches"] == 2 and len(plan["entries"]) == 2
    assert plan["failed"] == [{"name": "Co2", "error": "Exa search cap of 2 per run reached"}]
    assert plan["entries"][0]["changes"][0]["action"] == "fill"
    assert plan["rejected"][0]["reason"] == "quote not word for word on the cited page"
    md = render(plan)
    assert "Nothing has been written to HubSpot" in md and plan["plan_id"] in md
    body = [kw["json"] for m, u, kw in s.calls if "exa.ai" in u][0]
    assert body["outputSchema"]["properties"]["facts"]["items"]["properties"]["field"]["enum"] == FIELDS


def test_missing_keys_fail_loudly(monkeypatch):
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    monkeypatch.delenv("HUBSPOT_SERVICE_KEY", raising=False)
    with pytest.raises(RuntimeError):
        Exa(FakeSession({}))
    with pytest.raises(RuntimeError):
        HubSpot(FakeSession({}))


def test_key_paste_slips_are_forgiven_and_shape_never_shows_the_key():
    from enrich.hubspot import clean_key, key_shape
    assert clean_key(" Bearer pat-na1-abc-123\n") == "pat-na1-abc-123"
    assert clean_key('"pat-na1-abc"') == "pat-na1-abc"
    shape = key_shape("pat-na1-secretvalue-1234")
    assert "secretvalue" not in shape and "starts with 'pat-'" in shape and "24 characters" in shape


def test_bad_key_stops_with_a_clear_message():
    s = FakeSession({("GET", f"{HS}/crm/v3/objects/companies"): [Resp(401, {"message": "no"})]})
    with pytest.raises(RuntimeError, match="HubSpot rejected the key"):
        HubSpot(s, "pat-na1-x").check_auth()


def test_descriptions_naming_people_are_rejected():
    page = "Retool is a series C company founded in 2017 by David Hsu. Acme builds payment rails for marketplaces."
    ok, bad = check([fact("description", "x", "Retool is a series C company founded in 2017 by David Hsu."),
                     fact("description", "y", "Acme builds payment rails for marketplaces.")], {URL: page}, FIELDS)
    assert [f["value"] for f in ok] == ["Acme builds payment rails for marketplaces."]
    assert bad[0]["reason"] == "description names a person (company facts only)"


def test_homepage_quotes_are_labeled_as_exa_profile():
    from enrich.hubspot import source_label
    assert source_label("https://vercel.com/", "vercel.com") == "Exa's profile of vercel.com"
    assert source_label("https://www.vercel.com", "vercel.com") == "Exa's profile of vercel.com"
    assert source_label("https://vercel.com/about", "vercel.com") == "vercel.com"
    assert source_label("https://pitchbook.com/profiles/x", "vercel.com") == "pitchbook.com"


def test_description_must_name_the_company():
    page = "It operates as a developer of internal tools. Acme builds payment rails."
    ok, bad = check([fact("description", "x", "It operates as a developer of internal tools."),
                     fact("description", "y", "Acme builds payment rails.")], {URL: page}, FIELDS, "Acme")
    assert [f["value"] for f in ok] == ["Acme builds payment rails."]
    assert bad[0]["reason"] == "description doesn't name the company"
