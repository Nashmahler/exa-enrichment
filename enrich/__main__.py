"""python -m enrich plan                      -> search Exa, check quotes, write runs/plan.json + plan.md (no writes)
python -m enrich apply --approve <plan id>  -> write that exact plan to HubSpot
python -m enrich seed --yes                 -> add the sample companies in data/companies.json (skips existing)"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from .exa import FIELDS, Exa, SearchCap
from .http import HTTPFailure
from .hubspot import FIELD_MAP, HubSpot, apply_company, blank, plan_company
from .verify import check

RUNS = Path("runs")
PLAN_MAX_AGE = timedelta(hours=72)


def log(event: dict) -> None:
    RUNS.mkdir(exist_ok=True)
    with open(RUNS / "runs.jsonl", "a") as f:
        f.write(json.dumps({"at": datetime.now(timezone.utc).isoformat(), **event}) + "\n")


def plan_id(entries: list[dict]) -> str:
    return hashlib.sha256(json.dumps(entries, sort_keys=True).encode()).hexdigest()[:12]


def needs_enrichment(c: dict) -> bool:
    return bool(c.get("name") and c.get("domain")) and any(blank(c.get(p)) for p in FIELD_MAP.values())


def make_plan(hs: HubSpot, exa: Exa, limit: int | None = None) -> dict:
    companies = [c for c in hs.companies() if needs_enrichment(c)][:limit]
    entries, failed, rejected = [], [], []
    for c in companies:
        try:
            found = exa.company(c["name"], c["domain"])
        except SearchCap as e:
            failed.append({"name": c["name"], "error": str(e)})
            continue
        except HTTPFailure as e:
            failed.append({"name": c["name"], "error": f"Exa {e}"})
            continue
        ok, bad = check(found["facts"], found["pages"], FIELDS, c["name"])
        rejected += [{"company": c["name"], **r} for r in bad]
        entries.append({"id": c["id"], "name": c["name"], "domain": c["domain"], "changes": plan_company(c, ok)})
    return {"plan_id": plan_id(entries), "created": datetime.now(timezone.utc).isoformat(), "entries": entries,
            "failed": failed, "rejected": rejected, "exa_searches": exa.used, "exa_cost": round(exa.cost, 4)}


def render(plan: dict) -> str:
    out = [f"# Enrichment plan `{plan['plan_id']}`", "",
           f"{len(plan['entries'])} companies searched, {plan['exa_searches']} Exa searches "
           f"(${plan['exa_cost']:.3f}). Nothing has been written to HubSpot.", ""]
    for e in plan["entries"]:
        out += [f"## {e['name']} ({e['domain']})", ""]
        if not e["changes"]:
            out += ["No verified facts.", ""]
        for r in e["changes"]:
            label = r["property"] or r["field"]
            what = {"fill": f"**fill** → {r['new']}", "same": "already matches", "note": f"note only → {r['new']}",
                    "conflict": f"**CONFLICT**: HubSpot has `{r['current']}`, source says `{r['new']}` (not written)"}
            out.append(f"- {label}: {what[r['action']]}  \n  > \"{r['quote']}\" ([{r.get('source', 'source')}]({r['url']}))")
        out.append("")
    if plan["rejected"]:
        out += ["## Rejected by the quote check", ""]
        out += [f"- {r['company']} / {r['field']}: {r['reason']}" for r in plan["rejected"]]
        out.append("")
    if plan["failed"]:
        out += ["## Failed", ""] + [f"- {f['name']}: {f['error']}" for f in plan["failed"]] + [""]
    fills = sum(r["action"] == "fill" for e in plan["entries"] for r in e["changes"])
    out.append(f"**To write these {fills} fields, run Apply with plan id `{plan['plan_id']}`.**")
    return "\n".join(out)


def approved(plan: dict, approve: str, now: datetime | None = None) -> str | None:
    """None if this exact plan may be written, else the reason it may not."""
    if plan_id(plan["entries"]) != plan["plan_id"]:
        return "plan file was edited after it was made"
    if approve != plan["plan_id"]:
        return f"approval '{approve}' does not match plan id {plan['plan_id']}"
    age = (now or datetime.now(timezone.utc)) - datetime.fromisoformat(plan["created"])
    if age > PLAN_MAX_AGE:
        return "plan is older than 72 hours; make a new one"
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="enrich")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--limit", type=int, default=None)
    a = sub.add_parser("apply")
    a.add_argument("--approve", required=True)
    a.add_argument("--plan-file", default=str(RUNS / "plan.json"))
    s = sub.add_parser("seed")
    s.add_argument("--yes", action="store_true")
    args = ap.parse_args(argv)
    session = requests.Session()
    hs = HubSpot(session)
    try:
        hs.check_auth()
    except RuntimeError as e:
        log({"cmd": args.cmd, "failed": str(e)})
        print(f"Stopped before doing anything: {e}")
        return 1

    if args.cmd == "seed":
        if not args.yes:
            print("seed writes companies to HubSpot; rerun with --yes")
            return 2
        have = {(c.get("domain") or "").lower() for c in hs.companies()}
        added = []
        for c in json.loads(Path("data/companies.json").read_text()):
            if c["domain"].lower() not in have:
                hs.create_company(c["name"], c["domain"])
                added.append(c["name"])
        log({"cmd": "seed", "added": added})
        print(f"Added {len(added)}: {', '.join(added) or 'none (all already in HubSpot)'}")
        return 0

    if args.cmd == "plan":
        plan = make_plan(hs, Exa(session), args.limit)
        RUNS.mkdir(exist_ok=True)
        (RUNS / "plan.json").write_text(json.dumps(plan, indent=1))
        (RUNS / "plan.md").write_text(render(plan))
        log({"cmd": "plan", "plan_id": plan["plan_id"], "companies": len(plan["entries"]),
             "failed": len(plan["failed"]), "rejected": len(plan["rejected"]), "exa_cost": plan["exa_cost"]})
        print(render(plan))
        return 1 if plan["failed"] and not plan["entries"] else 0

    plan = json.loads(Path(args.plan_file).read_text())
    reason = approved(plan, args.approve)
    if reason:
        log({"cmd": "apply", "plan_id": plan.get("plan_id"), "refused": reason})
        print(f"Refused: {reason}. Nothing was written.")
        return 2
    results, errors = [], []
    for e in plan["entries"]:
        try:
            results.append(apply_company(hs, e))
        except HTTPFailure as err:  # this company's single PATCH failed, so none of its fields were written
            errors.append({"name": e["name"], "error": str(err)})
    log({"cmd": "apply", "plan_id": plan["plan_id"], "results": results, "errors": errors})
    for r in results:
        print(f"{r['name']}: wrote {', '.join(r['written']) or 'nothing'}; note {r['note']}"
              + (f"; skipped {'; '.join(r['skipped'])}" if r["skipped"] else ""))
    for e in errors:
        print(f"{e['name']}: FAILED, nothing written ({e['error']})")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
