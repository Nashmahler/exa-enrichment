"""One Exa search per company. Exa finds the pages and pulls out facts (outputSchema); our code checks them."""
from __future__ import annotations

import os

from .http import call

URL = "https://api.exa.ai/search"
MAX_SEARCHES_PER_RUN = 10
TEXT_CHARS = 8000  # page text we keep per result, so quotes can be checked against it
FIELDS = ["hq_city", "hq_state", "hq_country", "employees", "founded_year", "description", "funding"]

OUTPUT_SCHEMA = {  # Exa allows 10 properties and 2 levels of nesting; this uses 5 and 2
    "type": "object",
    "properties": {
        "facts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "field": {"type": "string", "enum": FIELDS},
                    "value": {"type": "string"},
                    "quote": {"type": "string"},
                    "url": {"type": "string"},
                },
                "required": ["field", "value", "quote", "url"],
            },
        }
    },
    "required": ["facts"],
}

SYSTEM_PROMPT = (
    "Return facts about this one company only, never about a person. For each fact, copy a quote of one or two "
    "sentences character for character from a single result page, and give that page's url. The value must "
    "appear inside the quote. employees and founded_year are numbers. description is one sentence on what the "
    "company does. funding is the latest round or total raised. Leave out any fact you are not sure of."
)


class SearchCap(Exception):
    pass


class Exa:
    def __init__(self, session, api_key: str | None = None, cap: int = MAX_SEARCHES_PER_RUN):
        self.session = session
        self.key = api_key or os.environ.get("EXA_API_KEY", "")
        if not self.key:
            raise RuntimeError("EXA_API_KEY is not set")
        self.cap, self.used, self.cost = cap, 0, 0.0

    def company(self, name: str, domain: str) -> dict:
        """Returns {"facts": [...], "pages": {url: text}}. Raises SearchCap or HTTPFailure."""
        if self.used >= self.cap:
            raise SearchCap(f"Exa search cap of {self.cap} per run reached")
        self.used += 1
        body = {
            "query": f"{name} ({domain}) company: headquarters, number of employees, year founded, funding",
            "type": "auto",
            "numResults": 6,
            "contents": {"text": {"maxCharacters": TEXT_CHARS}},
            "outputSchema": OUTPUT_SCHEMA,
            "systemPrompt": SYSTEM_PROMPT,
        }
        data = call(self.session, "POST", URL, json=body,
                    headers={"x-api-key": self.key, "Content-Type": "application/json"})
        self.cost += float((data.get("costDollars") or {}).get("total") or 0)
        pages = {r["url"]: r.get("text") or "" for r in data.get("results") or [] if r.get("url")}
        content = (data.get("output") or {}).get("content")
        facts = content.get("facts") if isinstance(content, dict) else None
        return {"facts": facts if isinstance(facts, list) else [], "pages": pages}
