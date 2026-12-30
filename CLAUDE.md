# Exa Enrichment (public repo)

Public portfolio project: never mention job searching, applications, or resumes, and never commit secrets (EXA_API_KEY and HUBSPOT_SERVICE_KEY live in GitHub Actions secrets or a local .env).

## Rules for the agent itself
- Only public, company-level facts (location, size, founding year, what the company does, funding). Never look up, store or write a person's name, email or phone number.
- Every fact written to HubSpot quotes its source page word for word, and the value must appear in that quote. enrich/verify.py checks both in code. Never loosen this to fill more fields.
- Nothing is written to HubSpot without a person approving that exact plan first. The approval check (plan id must match) is enforced in code, never only in a prompt.
- Never overwrite a value that is already in HubSpot. A disagreement is reported as a conflict for a person to decide.
- Writes are idempotent: running the same plan twice changes nothing the second time.
- At most 10 Exa searches per run (enrich/exa.py). Retries back off and give up after 4 attempts; a company that fails is marked failed, never half-written.
- Every run is logged to runs/runs.jsonl.
- Nash builds this himself with Claude. Explain choices as you go; don't silently write large pieces he hasn't seen.

## Git commits
- Always commit as the author Nash Mahler <mahler.nash@gmail.com>.
- Never set the commit author to Claude or noreply@anthropic.com, and don't add Claude attribution lines.
