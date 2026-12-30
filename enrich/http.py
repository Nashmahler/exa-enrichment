"""HTTP with retries: back off on 429, 5xx and dropped connections; fail fast on other errors."""
from __future__ import annotations

import time

import requests

MAX_ATTEMPTS = 4
RETRY_STATUS = {429, 500, 502, 503, 504}


class HTTPFailure(Exception):
    def __init__(self, status: int | None, message: str):
        super().__init__(f"{status}: {message}" if status else message)
        self.status = status


def call(session, method: str, url: str, *, sleep=time.sleep, **kwargs):
    """Return parsed JSON (or {} for an empty body). Raises HTTPFailure after the last attempt."""
    kwargs.setdefault("timeout", 60)
    last = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            r = session.request(method, url, **kwargs)
        except requests.RequestException as e:
            last = HTTPFailure(None, f"{type(e).__name__}: {e}")
        else:
            if r.status_code < 400:
                return r.json() if r.content else {}
            body = r.text[:300]
            if r.status_code not in RETRY_STATUS:
                raise HTTPFailure(r.status_code, body)  # 400/401/402/403/404: retrying won't help
            last = HTTPFailure(r.status_code, body)
            wait = r.headers.get("Retry-After")
            if wait and wait.isdigit() and attempt < MAX_ATTEMPTS:
                sleep(min(int(wait), 30))
                continue
        if attempt < MAX_ATTEMPTS:
            sleep(2 ** attempt)  # 2, 4, 8 seconds
    raise last
