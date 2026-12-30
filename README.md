# Exa Enrichment

Fills in missing company fields in HubSpot (headquarters, employee count, founding year, description) using Exa search, with three rules enforced in code:

1. **Every value quotes its source word for word.** Exa finds the pages and pulls out each fact with a quote and a URL (`outputSchema`). `enrich/verify.py` then checks that the quote appears on that exact page and that the value is inside the quote. Anything that fails is dropped and listed with the reason.
2. **Nothing is written without approval of that exact plan.** `plan` makes no writes. It shows every planned change with its quote and source and gives the plan an id (a hash of its contents). `apply` refuses to run unless you pass that id, and refuses if the plan file was edited or is more than 72 hours old.
3. **Existing data is never overwritten.** If HubSpot already has a value that disagrees with the source, it's reported as a conflict for a person to decide. Right before writing, each company is read again, and any field someone filled in since the plan is skipped.

It's also safe to run twice. A second `apply` finds the fields already filled and writes nothing, not even a duplicate note.

![A Vercel company record in HubSpot with the city filled in and an "Enriched with Exa" note](docs/hubspot-vercel.png)

## How a run works

```
plan  → HubSpot companies with blank fields → one Exa search each → quote check → plan.md (no writes)
apply → re-read each company → one PATCH of only still-blank fields → note with quotes and source links
```

- **Retries:** 429, 5xx and dropped connections back off (honoring `Retry-After`) and give up after 4 attempts. Each company is written in a single PATCH, so a failure leaves it untouched, never half-written.
- **Limits:** at most 10 Exa searches per run. Each run's Exa cost is shown in the plan.
- **Log:** every run appends to `runs/runs.jsonl` (plans, refusals, what was written, what failed).
- **Data:** only public, company-level facts. The sample companies are real; no person's details are looked up or stored.

## Run it (GitHub Actions → Enrich → Run workflow)

1. `seed`: adds the five sample companies in `data/companies.json` to HubSpot (skips any already there).
2. `plan`: read the summary. Each change shows the quote and source link.
3. `apply`: paste the plan id and the plan run's id. Only that plan is written.

Secrets: `EXA_API_KEY`, `HUBSPOT_SERVICE_KEY` (scopes: `crm.objects.companies.read`, `crm.objects.companies.write`).

Locally: `pip install -r requirements.txt`, put both keys in `.env` and export them, then `python -m enrich plan`. Tests: `python -m pytest -q`.
