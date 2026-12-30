"""HubSpot reads and writes. Writes only fill blank fields, only from an approved plan, and re-check
each field right before writing in case someone edited it since the plan was made."""
from __future__ import annotations

import os
from datetime import datetime, timezone

from .http import HTTPFailure, call

BASE = "https://api.hubapi.com"
FIELD_MAP = {"hq_city": "city", "hq_state": "state", "hq_country": "country", "employees": "numberofemployees",
             "founded_year": "founded_year", "description": "description"}
READ_PROPS = ["name", "domain", *FIELD_MAP.values()]
NOTE_TO_COMPANY = 190  # HubSpot-defined association type: note -> company


def clean_key(key: str) -> str:
    """Forgive common paste slips: spaces, newlines, quotes, or 'Bearer ' pasted in front."""
    key = key.strip().strip('"').strip("'").strip()
    return key[7:].strip() if key.lower().startswith("bearer ") else key


def key_shape(key: str) -> str:
    """Safe to print: the first part before the first dash and the length, never the key itself."""
    head = key.split("-")[0] if "-" in key else key[:3]
    return f"starts with '{head[:7]}-', {len(key)} characters, {'has' if '*' in key else 'no'} asterisks"


class HubSpot:
    def __init__(self, session, key: str | None = None):
        self.session = session
        self.key = clean_key(key or os.environ.get("HUBSPOT_SERVICE_KEY", ""))
        if not self.key:
            raise RuntimeError("HUBSPOT_SERVICE_KEY is not set")

    def check_auth(self) -> None:
        """One cheap read first, so a bad key fails with a clear message instead of a stack trace."""
        try:
            self._call("GET", "/crm/v3/objects/companies", params={"limit": 1})
        except HTTPFailure as e:
            if e.status in (401, 403):
                raise RuntimeError(f"HubSpot rejected the key ({e.status}). Stored key looks like: {key_shape(self.key)}. "
                                   "Copy it again from Development > Keys > Service keys > your key > Show/Copy, "
                                   "and check it has crm.objects.companies.read and .write.") from None
            raise

    def _call(self, method, path, **kw):
        return call(self.session, method, BASE + path,
                    headers={"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"}, **kw)

    def companies(self) -> list[dict]:
        out, after = [], None
        while True:
            params = {"limit": 100, "properties": ",".join(READ_PROPS)}
            if after:
                params["after"] = after
            data = self._call("GET", "/crm/v3/objects/companies", params=params)
            out += [{"id": c["id"], **{p: (c.get("properties") or {}).get(p) for p in READ_PROPS}}
                    for c in data.get("results", [])]
            after = ((data.get("paging") or {}).get("next") or {}).get("after")
            if not after:
                return out

    def company(self, cid: str) -> dict:
        c = self._call("GET", f"/crm/v3/objects/companies/{cid}", params={"properties": ",".join(READ_PROPS)})
        return {p: (c.get("properties") or {}).get(p) for p in READ_PROPS}

    def update(self, cid: str, props: dict) -> None:
        self._call("PATCH", f"/crm/v3/objects/companies/{cid}", json={"properties": props})

    def create_company(self, name: str, domain: str) -> str:
        return self._call("POST", "/crm/v3/objects/companies",
                          json={"properties": {"name": name, "domain": domain}})["id"]

    def note(self, cid: str, body: str) -> None:
        self._call("POST", "/crm/v3/objects/notes", json={
            "properties": {"hs_timestamp": datetime.now(timezone.utc).isoformat(), "hs_note_body": body},
            "associations": [{"to": {"id": cid}, "types": [
                {"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": NOTE_TO_COMPANY}]}]})


def blank(v) -> bool:
    return v is None or str(v).strip() == ""


def same(prop: str, a, b) -> bool:
    if prop == "numberofemployees":
        try:
            return int(float(a)) == int(float(b))
        except (TypeError, ValueError):
            return False
    return str(a).strip().casefold() == str(b).strip().casefold()


def plan_company(company: dict, verified: list[dict]) -> list[dict]:
    """One row per verified fact: fill (HubSpot is blank), same (already matches) or conflict (differs)."""
    rows = []
    for f in verified:
        prop = FIELD_MAP.get(f["field"])
        if not prop:  # funding has no standard HubSpot field; it goes in the note
            rows.append({"field": f["field"], "property": None, "current": None, "new": f["value"],
                         "action": "note", "quote": f["quote"], "url": f["url"],
                         "source": source_label(f["url"], company.get("domain"))})
            continue
        cur = company.get(prop)
        action = "fill" if blank(cur) else ("same" if same(prop, cur, f["value"]) else "conflict")
        rows.append({"field": f["field"], "property": prop, "current": cur, "new": f["value"], "action": action,
                     "quote": f["quote"], "url": f["url"], "source": source_label(f["url"], company.get("domain"))})
    return rows


def source_label(url: str, domain: str | None) -> str:
    """A quote cited to the company's own homepage is text from Exa's index for that page, which can include
    company data that isn't visible on the site, so it's labeled as Exa's profile rather than 'the company said'."""
    from urllib.parse import urlparse
    u = urlparse(url)
    host = (u.hostname or "").removeprefix("www.")
    if domain and host == domain.lower().removeprefix("www.") and u.path in ("", "/"):
        return f"Exa's profile of {host}"
    return host or url


def note_body(name: str, written: list[dict], extra: list[dict]) -> str:
    lines = [f"<p><b>Enriched with Exa</b> ({datetime.now(timezone.utc):%Y-%m-%d}). Each value quotes its source.</p><ul>"]
    for r in written + extra:
        label = r["property"] or r["field"]
        lines.append(f'<li><b>{label}</b>: {r["new"]} &mdash; "{r["quote"]}" (<a href="{r["url"]}">{r.get("source", "source")}</a>)</li>')
    return "".join(lines) + "</ul>"


def apply_company(hs: HubSpot, entry: dict) -> dict:
    """Write one company's approved fills. Re-reads first; never overwrites; one PATCH so it's all or nothing."""
    cid, rows = entry["id"], entry["changes"]
    fills = [r for r in rows if r["action"] == "fill"]
    notes_only = [r for r in rows if r["action"] == "note"]
    result = {"id": cid, "name": entry["name"], "written": [], "skipped": [], "note": "none"}
    if not fills:
        return result
    current = hs.company(cid)
    props, written = {}, []
    for r in fills:
        if blank(current.get(r["property"])):
            props[r["property"]] = r["new"]
            written.append(r)
        else:
            result["skipped"].append(f'{r["property"]}: changed in HubSpot since the plan was made')
    if props:
        hs.update(cid, props)
        result["written"] = [r["property"] for r in written]
        try:
            hs.note(cid, note_body(entry["name"], written, notes_only))
            result["note"] = "added"
        except HTTPFailure as e:  # the fields are written; a missing note is reported, not fatal
            result["note"] = f"failed ({e.status})"
    return result
