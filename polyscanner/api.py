"""HTTP layer: one session, retries and rate-limit backoff."""

import json
import sys
import time

import requests

S = requests.Session()
S.headers.update({"User-Agent": "polyscanner/1.0"})


def get(url, params=None, retries=3):
    """HTTP GET. Returns (json_or_none, error). error is None on success."""
    params = params or {}
    for i in range(retries):
        try:
            r = S.get(url, params=params, timeout=30)
            if r.status_code == 429:
                time.sleep(2 * (i + 1))
                continue
            if 400 <= r.status_code < 500:
                # client errors are permanent: no retry. The body is kept in
                # the error so that callers can report what the API said.
                return None, f"http_{r.status_code}: {(r.text or '')[:300]}"
            r.raise_for_status()
            return r.json(), None
        except requests.RequestException as e:
            if i == retries - 1:
                print(f"  ! {e}", file=sys.stderr)
                return None, "failed"
            time.sleep(1.5 * (i + 1))
    return None, "failed"


def get_json(url, params=None, retries=3):
    data, _ = get(url, params, retries)
    return data


def jloads(x):
    return json.loads(x) if isinstance(x, str) else x
