"""The evidence check, in code: a fact survives only if its quote is word for word on the page it cites
and its value is inside that quote. Anything else is dropped with a reason."""
from __future__ import annotations

import re
from datetime import date

MIN_QUOTE = 12
MAX_DESCRIPTION = 400
_TRANS = str.maketrans({"\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-",
                        "\u00a0": " "})


def norm(text: str) -> str:
    """Same words, same order; only whitespace, curly quotes and dash styles are evened out."""
    return re.sub(r"\s+", " ", (text or "").translate(_TRANS)).strip()


def _number(value: str) -> int | None:
    m = re.search(r"\d[\d,]*", value or "")
    return int(m.group(0).replace(",", "")) if m else None


def _number_in(n: int, quote: str) -> bool:
    for m in re.finditer(r"\d[\d,]*", quote):
        if int(m.group(0).replace(",", "")) == n:
            return True
    return False


PERSON_WORDS = re.compile(r"\b(founded by|co-?founders?|founders?|ceo|cto|coo|cfo|chief executive|president)\b", re.I)
BY_NAME = re.compile(r"\bby [A-Z][a-z]+ [A-Z][a-z]+")


def names_a_person(text: str) -> bool:
    """Crude on purpose: any founder/executive wording or 'by First Last' is treated as naming a person."""
    return bool(PERSON_WORDS.search(text) or BY_NAME.search(text))


def clean_value(field: str, value: str, quote: str, company: str = "") -> tuple[str | None, str]:
    """(value to write, "") if the value is really in the quote, else (None, reason)."""
    q = norm(quote)
    if field == "employees":
        n = _number(value)
        return (str(n), "") if n and _number_in(n, q) else (None, "employee count not in quote")
    if field == "founded_year":
        n = _number(value)
        if not n or not 1800 <= n <= date.today().year:
            return None, "not a plausible year"
        return (str(n), "") if re.search(rf"(?<!\d){n}(?!\d)", q) else (None, "year not in quote")
    if field == "description":
        # The description we write IS the quote, so it is the source's own words, not a paraphrase.
        if len(q) > MAX_DESCRIPTION:
            return None, "quote too long for a description"
        if names_a_person(q):
            return None, "description names a person (company facts only)"
        if company and company.casefold() not in q.casefold():
            return None, "description doesn't name the company"
        return q, ""
    if field == "funding":
        n = _number(value)
        if n is not None and not _number_in(n, q):
            return None, "funding figure not in quote"
        return (norm(value), "") if norm(value) else (None, "empty value")
    v = norm(value)  # city, state, country
    return (v, "") if v and v.casefold() in q.casefold() else (None, f"{field} not in quote")


def check(facts: list, pages: dict[str, str], fields: list[str], company: str = "") -> tuple[list[dict], list[dict]]:
    """Split Exa's facts into (verified, rejected). Keeps the first verified fact per field."""
    verified, rejected, seen = [], [], set()
    normed = {u: norm(t) for u, t in pages.items()}
    for f in facts:
        if not isinstance(f, dict):
            continue
        field, url = str(f.get("field", "")), str(f.get("url", ""))
        quote, value = norm(str(f.get("quote", ""))), str(f.get("value", ""))
        reason = ""
        if field not in fields:
            reason = "unknown field"
        elif len(quote) < MIN_QUOTE:
            reason = "quote too short"
        elif url not in normed:
            reason = "cited page not in the search results"
        elif quote not in normed[url]:
            reason = "quote not word for word on the cited page"
        if not reason:
            clean, reason = clean_value(field, value, quote, company)
        row = {"field": field, "value": value, "quote": quote, "url": url}
        if reason:
            rejected.append({**row, "reason": reason})
        elif field not in seen:
            seen.add(field)
            verified.append({**row, "value": clean})
    return verified, rejected
