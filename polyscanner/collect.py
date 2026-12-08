"""Data collection: markets in scope (Gamma API), trades (Data API) and a
coverage check on the pre-news window.

Pure I/O and parsing. No heuristics live here.
"""

import sys
import time
from datetime import datetime, timedelta

from . import config
from .api import get, jloads


# ------------------------------------------------------------- parsing -----

def winner_index(mj):
    try:
        prices = [float(p) for p in jloads(mj.get("outcomePrices")) or []]
    except (ValueError, TypeError):
        return None
    win = [i for i, p in enumerate(prices) if p > 0.99]
    return win[0] if len(win) == 1 else None


def market_record(m, category_slug):
    evs = m.get("events") or []
    event = evs[0] if evs and isinstance(evs[0], dict) else {
        "id": m.get("conditionId")}
    w = winner_index(m)
    tokens = jloads(m.get("clobTokenIds")) or []
    res = m.get("closedTime") or m.get("endDate")
    if w is None or w >= len(tokens) or not res:
        return None
    try:
        res_ts = int(datetime.fromisoformat(
            res.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None
    return {
        "condition_id": m["conditionId"],
        "event_id": str(event.get("id") or m["conditionId"]),
        "question": (m.get("question") or "")[:100],
        "category": category_slug,
        "win_idx": w,
        "win_token": tokens[w],
        "res_ts": res_ts,
    }


# ------------------------------------------------------------- markets -----

def resolve_category_tag_ids(slugs):
    """Map Gamma tag slug -> tag_id via GET /tags/slug/{slug}."""
    slug_set = tuple(dict.fromkeys(s.lower() for s in slugs))
    result = {}
    for s in slug_set:
        tag, err = get(f"{config.GAMMA}/tags/slug/{s}")
        if err or not tag or not tag.get("id"):
            sys.exit(f"Unknown category slug: {s!r} (Gamma /tags/slug/{s} failed)")
        result[s] = int(tag["id"])
    return result


def _day_windows(start, end):
    """Yield (end_date_min, end_date_max) ISO strings for each calendar day."""
    d = datetime.fromisoformat(start + "T00:00:00+00:00").date()
    end_d = datetime.fromisoformat(end + "T23:59:59+00:00").date()
    while d <= end_d:
        iso = d.isoformat()
        yield f"{iso}T00:00:00Z", f"{iso}T23:59:59Z"
        d += timedelta(days=1)


def fetch_markets_in_scope(start, end, tag_ids_by_slug, max_markets=None):
    """Closed markets in window for each allowed category (tag_id filter)."""
    out, seen_cids, truncated_days = [], set(), []
    days = list(_day_windows(start, end))
    n_days = len(days)
    n_cats = len(tag_ids_by_slug)
    for ci, (slug, tag_id) in enumerate(tag_ids_by_slug.items(), 1):
        if max_markets is not None and len(out) >= max_markets:
            break
        cat_start = len(out)
        print(f"      [{ci}/{n_cats}] {slug}: scanning {n_days} days ...",
              flush=True)
        for di, (day_min, day_max) in enumerate(days, 1):
            if max_markets is not None and len(out) >= max_markets:
                break
            day_before = len(out)
            offset, day_truncated = 0, False
            while max_markets is None or len(out) < max_markets:
                if offset >= config.GAMMA_OFFSET_LIMIT:
                    day_truncated = True
                    break
                batch, err = get(f"{config.GAMMA}/markets", [
                    ("closed", "true"), ("tag_id", tag_id),
                    ("limit", 100), ("offset", offset),
                    ("end_date_min", day_min), ("end_date_max", day_max),
                ])
                if err or not batch:
                    if err and offset > 0:
                        day_truncated = True
                    break
                for m in batch:
                    rec = market_record(m, slug)
                    if rec is None or rec["condition_id"] in seen_cids:
                        continue
                    seen_cids.add(rec["condition_id"])
                    out.append(rec)
                    if max_markets is not None and len(out) >= max_markets:
                        break
                if max_markets is not None and len(out) >= max_markets:
                    break
                if len(batch) < 100:
                    break
                offset += 100
                time.sleep(0.15)
            if day_truncated:
                truncated_days.append(f"{slug}:{day_min[:10]}")
            added = len(out) - day_before
            if added or di % 14 == 0 or di == n_days:
                print(f"        {slug} {day_min[:10]} ({di}/{n_days}): "
                      f"+{added} -> {len(out)} total", flush=True)
            time.sleep(0.1)
        print(f"      [{ci}/{n_cats}] {slug}: +{len(out) - cat_start} "
              f"({len(out)} cumulative)", flush=True)
    if truncated_days:
        print(f"  ! Gamma pagination cap hit on {len(truncated_days)} "
              f"category-day(s) - some markets may be missing",
              file=sys.stderr, flush=True)
    return out


# -------------------------------------------------------------- trades -----

def trade_time_bounds(trades):
    ts = [float(t["timestamp"]) for t in trades if t.get("timestamp") is not None]
    if not ts:
        return None, None
    return int(min(ts)), int(max(ts))


def coverage_ok(trades, t_pub, truncated):
    """
    Decide if pre-news trade history is reliable enough to analyze.
    Trade coverage is checked FIRST: a truncated fetch that only reached
    post-news trades must be reported as a coverage problem, never mistaken
    for a market with few participants.
    Returns (ok: bool, skip_reason: str|None).
    """
    if not truncated:
        return True, None
    oldest, _ = trade_time_bounds(trades)
    if oldest is None:
        return False, "no_trade_timestamps"
    if oldest > t_pub - 3600:
        return False, "incomplete_pre_news_trades"
    return True, None


def _dedupe(trades):
    seen, out = set(), []
    for t in trades:
        k = (t.get("transactionHash"), t.get("proxyWallet"), t.get("timestamp"),
             t.get("price"), t.get("size"), t.get("side"), t.get("outcomeIndex"))
        if k not in seen:
            seen.add(k)
            out.append(t)
    return out


# Data API v2 field -> name used throughout the code (the v1 spelling).
_V2_FIELDS = {"proxy_wallet": "proxyWallet", "condition_id": "conditionId",
              "event_slug": "eventSlug", "outcome_index": "outcomeIndex",
              "transaction_hash": "transactionHash", "token_id": "asset"}


def normalize_trade(row):
    """One Data API v2 trade row -> the field names used in this package.

    v2 marks an outcome it could not label with outcome_index 999; that is
    turned into -1 so it never matches a winning index."""
    t = dict(row)
    for v2, name in _V2_FIELDS.items():
        if v2 in t and name not in t:
            t[name] = t[v2]
    if t.get("outcomeIndex") == 999:
        t["outcomeIndex"] = -1
    return t


class DataAPIError(RuntimeError):
    """The trades endpoint refused a request. Raised instead of returning an
    empty list, so an API change can never pass for a market with no trades."""


def fetch_trades(params, max_pages=None, label=""):
    """All trades matching `params` from Data API v2, newest first.

    Follows pagination.next_cursor until it is null or `max_pages` pages
    have been read. Returns (trades, truncated, oldest_ts, newest_ts), where
    truncated means more pages existed than were read.
    """
    max_pages = max_pages or config.DATA_API_MAX_PAGES
    base = {"taker_only": "true" if config.TAKER_ONLY else "false", **params}
    trades, cursor, truncated = [], None, False
    for page in range(max_pages):
        q = dict(base)
        if cursor:
            q["cursor"] = cursor            # filters are re-sent every page
        else:
            q["limit"] = config.DATA_API_PAGE_SIZE
        body, err = get(f"{config.DATA}/trades", q)
        if err:
            raise DataAPIError(f"trades request failed for {label or params}"
                               f": {err}")
        if isinstance(body, dict):
            rows = body.get("data") or []
            cursor = (body.get("pagination") or {}).get("next_cursor")
        else:                               # defensive: a bare list
            rows, cursor = body or [], None
        trades.extend(normalize_trade(r) for r in rows)
        if not cursor:
            break
        time.sleep(0.15)
    else:
        truncated = bool(cursor)
    if truncated and label:
        print(f"  ! page cap reached for {label} "
              f"({len(trades)} trades collected)", file=sys.stderr)
    out = _dedupe(trades)
    oldest, newest = trade_time_bounds(out)
    return out, truncated, oldest, newest


def fetch_market_trades(condition_id, needed_oldest, label=""):
    """Market trades with a fallback ladder (see TRADE_FILTER_LADDER):
    full fetch first; if the pre-news window is not reached within the page
    cap, refetch keeping only trades >= $1000, then >= $10000 (Data API v2
    filter_type=CASH, filter_amount). Large trades are few, so the window
    becomes reachable; the wallets that matter for F1 trade large anyway.

    Returns (trades, truncated, min_trade_usd). min_trade_usd is None for
    a full unfiltered fetch, else the filter level that achieved coverage
    - ALWAYS recorded in the output CSVs. If the API ignores the filter
    params, results are identical and the ladder simply exhausts -> the
    market is skipped exactly as before.
    """
    trades, truncated = [], True
    for min_usd in config.TRADE_FILTER_LADDER:
        params = {"condition": condition_id}
        if min_usd:
            params.update({"filter_type": "CASH", "filter_amount": min_usd})
        trades, truncated, oldest, _ = fetch_trades(params, label=label)
        if min_usd and not trades:
            continue  # filter wiped everything: not real coverage
        covered = (not truncated) or (oldest is not None
                                      and oldest <= needed_oldest)
        if covered:
            return trades, False, min_usd
    return trades, True, config.TRADE_FILTER_LADDER[-1]
