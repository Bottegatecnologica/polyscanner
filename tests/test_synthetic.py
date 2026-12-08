"""Network-free tests: every rule of the method on small synthetic data.

    python -m pytest          # or: python tests/test_synthetic.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from polyscanner import config, filters
from polyscanner.heuristics import (gate_from_points, market_wallet_stats,
                                    post_news_exit)
from polyscanner.profile import profile_from_history

T0 = 1_700_000_000


def test_gate():
    # 30c -> 0.95: jump 0.70 >= 0.50, surprise
    pts = [(T0 + i * 600, 0.30) for i in range(20)]
    pts += [(T0 + 20 * 600 + i * 600, 0.95) for i in range(10)]
    t_pub, jump = gate_from_points(pts)
    assert t_pub == T0 + 20 * 600 and abs(jump - 0.70) < 1e-9
    # 55c -> 0.97: jump 0.45 < 0.50, not a surprise
    pts = [(T0 + i * 600, 0.55) for i in range(20)]
    pts += [(T0 + 20 * 600 + i * 600, 0.97) for i in range(10)]
    t_pub, jump = gate_from_points(pts)
    assert t_pub is None and abs(jump - 0.45) < 1e-9
    # 90% favorite drifting up: no surprise
    pts = [(T0 + i * 600, min(0.90 + i * 0.005, 0.99)) for i in range(30)]
    t_pub, jump = gate_from_points(pts)
    assert t_pub is None and jump < config.MIN_JUMP


def _t(ts, w, pr, sz, side, out):
    return {"timestamp": ts, "proxyWallet": w, "price": pr, "size": sz,
            "side": side, "outcomeIndex": out}


def _fake_market_trades(t_pub):
    """One insider-like wallet plus the usual crowd."""
    trades = [
        # insider: ~$15.9k all on the winner at 7c, 2 days early
        _t(t_pub - 2 * 86400, "0xINSIDER", 0.07, 200000, "BUY", 0),
        _t(t_pub - 2 * 86400 + 60, "0xINSIDER", 0.075, 25000, "BUY", 0),
        # hedger: big stake but 25% on the winner (low bet_score)
        _t(t_pub - 3600, "0xHEDGE", 0.50, 24000, "BUY", 0),
        _t(t_pub - 3600, "0xHEDGE", 0.50, 72000, "BUY", 1),
        # follower: right side, but only $2.2k (fails F1, stays in CSV)
        _t(t_pub - 1800, "0xFOLLOW", 0.55, 4000, "BUY", 0),
        # small fry: right side but $70 (below EXPORT_MIN_USD: not in CSV)
        _t(t_pub - 7200, "0xSMALL", 0.07, 1000, "BUY", 0),
        # post-news: ignored
        _t(t_pub + 60, "0xLATE", 0.95, 9000, "BUY", 0),
        # the insider sells 200k of its 225k shares 1h after the news
        _t(t_pub + 3600, "0xINSIDER", 0.97, 200000, "SELL", 0),
    ]
    for k in range(10):
        trades.append(_t(t_pub - 3600 - k * 60, f"0xCROWD{k}",
                         0.52, 2500, "BUY", 0))
    return trades


def test_market_stats_and_filters():
    m = {"win_idx": 0, "event_id": "e1", "condition_id": "c1",
         "question": "q?"}
    t_pub = T0 + 100_000
    trades = _fake_market_trades(t_pub)
    rows = market_wallet_stats(m, trades, t_pub)
    byw = {r["wallet"]: r for r in rows}
    assert "0xLATE" not in byw
    g = byw["0xINSIDER"]
    assert abs(g["side_share"] - 1.0) < 1e-9
    assert g["win_usd"] == 15875.0
    assert g["first_buy_ts"] == t_pub - 2 * 86400
    # average entry = dollars / shares, not a dollar-weighted mean of prices
    assert abs(g["avg_entry"] - 15875 / 225000) < 1e-4
    assert abs(byw["0xHEDGE"]["side_share"] - 0.25) < 1e-9

    frows = [filters.market_flag_row(m, r, len(rows), t_pub, False)
             for r in rows if r["win_usd"] >= config.EXPORT_MIN_USD]
    byw = {r["wallet"]: r for r in frows}
    assert "0xSMALL" not in byw                 # below the CSV export floor
    assert byw["0xINSIDER"]["F1_stake"]
    assert byw["0xHEDGE"]["F1_stake"]           # $12k: an F1 candidate
    assert not byw["0xFOLLOW"]["F1_stake"]      # $2.2k: near-miss, visible
    # side_share is not a filter: it feeds the bet_score
    g, h = byw["0xINSIDER"], byw["0xHEDGE"]
    assert abs(g["personal_jump"] - (1 - g["avg_entry"])) < 1e-6
    assert abs(g["bet_score"] - g["side_share"] * g["personal_jump"]) < 1e-6
    assert g["bet_score"] > 0.9                 # all-in at 7 cents
    assert h["bet_score"] < 0.15                # hedger: 25% share at 50c
    # insider_score: a clean record multiplies the score, no division by 0
    s_clean = filters.insider_score(g["bet_score"], 0.0)
    s_dirty = filters.insider_score(g["bet_score"], 0.15)
    assert s_clean > s_dirty * 3.9
    assert filters.insider_score(g["bet_score"], None) is None

    exits = post_news_exit(m, trades, t_pub, {"0xINSIDER"})
    # measured in shares: 200k sold of 225k bought
    assert abs(exits["0xINSIDER"]["sell_frac"] - round(200000 / 225000, 3)) < 1e-9
    assert exits["0xINSIDER"]["first_sell_ts"] == t_pub + 3600


def test_wallet_profile_filters():
    meta = {f"c{i}": {"win_idx": 0, "event_id": f"e{i}"} for i in range(20)}
    # insider-like: 4 finished positions, all winners -> loss_share 0
    hist = [_t(T0 + i, "0xINSIDER", 0.10, 1000, "BUY", 0) for i in range(4)]
    for i, t in enumerate(hist):
        t["conditionId"] = f"c{i}"
    p = profile_from_history(hist, meta, truncated=False)
    assert p["lifetime_events"] == 4 and p["loss_share"] == 0.0
    assert p["n_closed_markets"] == 4
    assert p["closed_usd"] == 400.0             # capital deployed
    assert p["first_trade_ts"] == T0
    v = filters.wallet_verdict(p)
    assert v["wallet_pass"] and v["F3_few_markets"] and v["F4_low_loss_share"]

    # boundary: loss_share exactly at the threshold still passes
    v = filters.wallet_verdict({"lifetime_events": 15,
                                "loss_share": config.MAX_LOSS_SHARE})
    assert v["wallet_pass"]

    # grinder: both sides of 20 markets -> half the capital is lost
    hist = []
    for i in range(20):
        a = _t(T0 + i, "0xGRIND", 0.50, 1000, "BUY", 0)
        b = _t(T0 + i, "0xGRIND", 0.50, 1000, "BUY", 1)
        a["conditionId"] = b["conditionId"] = f"c{i}"
        hist += [a, b]
    p = profile_from_history(hist, meta, truncated=False)
    assert p["lifetime_events"] == 20 and abs(p["loss_share"] - 0.5) < 1e-9
    v = filters.wallet_verdict(p)
    assert not v["F3_few_markets"] and not v["F4_low_loss_share"]
    assert not v["wallet_pass"]

    # P&L is on CLOSED POSITIONS, not volume: buying the LOSER at 0.50 and
    # selling ALL of it at 0.60 pre-resolution is a realized PROFIT
    hist = [_t(T0, "0xTRADER", 0.50, 1000, "BUY", 1),
            _t(T0 + 10, "0xTRADER", 0.60, 1000, "SELL", 1)]
    for t in hist:
        t["conditionId"] = "c0"
    p = profile_from_history(hist, meta, truncated=False)
    assert p["loss_share"] == 0.0               # volume-based would say 1.0

    # a position sold out in a market that has NOT resolved is finished too
    p = profile_from_history(hist, {}, truncated=False)
    assert p["loss_share"] == 0.0 and p["n_closed_markets"] == 1
    lose = [_t(T0, "0xTRADER", 0.50, 1000, "BUY", 1),
            _t(T0 + 10, "0xTRADER", 0.30, 1000, "SELL", 1)]
    for t in lose:
        t["conditionId"] = "c99"
    p = profile_from_history(lose, {}, truncated=False)
    assert abs(p["loss_share"] - 0.4) < 1e-9     # lost $200 of $500

    # an open position in an unresolved market is not finished: ignored,
    # and with nothing finished loss_share is None (never a silent number)
    still_open = [_t(T0, "0xTRADER", 0.50, 1000, "BUY", 1)]
    still_open[0]["conditionId"] = "c98"
    p = profile_from_history(still_open, {}, truncated=False)
    assert p["loss_share"] is None and p["n_closed_markets"] == 0
    assert not filters.wallet_verdict(p)["F4_low_loss_share"]

    # truncated history: first_trade_ts unknown -> fresh flag is None
    p = profile_from_history(hist, meta, truncated=True)
    assert p["first_trade_ts"] is None
    assert filters.fresh_wallet_flag(p["first_trade_ts"], T0) is None
    assert filters.fresh_wallet_flag(T0 - 10 * 86400, T0) is True
    assert filters.fresh_wallet_flag(T0 - 90 * 86400, T0) is False


def test_cluster():
    tp = T0
    rows = [
        {"wallet": "A", "event_id": "e1", "t_public_ts": tp,
         "median_min_before_public": 40.0},
        {"wallet": "B", "event_id": "e1", "t_public_ts": tp,
         "median_min_before_public": 45.0},
        {"wallet": "C", "event_id": "e1", "t_public_ts": tp,
         "median_min_before_public": 400.0},
        {"wallet": "Z", "event_id": "e9", "t_public_ts": tp,
         "median_min_before_public": 10.0},
    ]
    cid = filters.cluster_flagged_wallets(rows)
    assert cid.get("A") == cid.get("B")   # co-timed on the same event
    assert "C" not in cid                 # same event, hours apart
    assert "Z" not in cid                 # alone


def test_cluster_uses_absolute_time_across_markets():
    """Two markets of one event can have different t_public: the same
    "40 minutes before" means two different moments."""
    rows = [
        {"wallet": "D", "event_id": "e2", "t_public_ts": T0,
         "median_min_before_public": 40.0},
        # weekly variant whose news came out 3 days later
        {"wallet": "E", "event_id": "e2", "t_public_ts": T0 + 3 * 86400,
         "median_min_before_public": 40.0},
        # entered at the same moment as D, measured from the later t_public
        {"wallet": "F", "event_id": "e2", "t_public_ts": T0 + 3 * 86400,
         "median_min_before_public": 40.0 + 3 * 1440},
    ]
    cid = filters.cluster_flagged_wallets(rows)
    assert "E" not in cid                 # 3 days apart in real time
    assert cid.get("D") == cid.get("F")   # same real moment


def _cursor_api(universe, page_size, seen_params):
    """Fake Data API v2 /trades: cursor pagination, condition filter and
    filter_type=CASH / filter_amount."""
    def fake_get(url, params=None, retries=3):
        p = dict(params or {})
        seen_params.append(p)
        assert "offset" not in p and "market" not in p   # rejected by v2
        rows = universe
        if "filter_amount" in p:
            amt = float(p["filter_amount"])
            rows = [t for t in rows if t["price"] * t["size"] >= amt]
        start = int(p.get("cursor") or 0)
        page = rows[start:start + page_size]
        nxt = start + page_size
        return {"data": page,
                "pagination": {"next_cursor": str(nxt) if nxt < len(rows)
                               else None}}, None
    return fake_get


def test_filter_ladder():
    """fetch_market_trades: when the plain fetch hits the page cap before the
    pre-news window, the $1000 -> $10000 ladder reaches it and reports the
    level used."""
    from polyscanner import collect

    # 100 v2 rows, newest first; 10 are big ($2000), spread across time
    universe = []
    for i in range(100):
        big = (i % 10 == 0)
        universe.append({"transaction_hash": f"h{i}", "proxy_wallet": "0xW",
                         "timestamp": 1000 - i, "price": 0.5,
                         "size": 4000 if big else 10,
                         "side": "BUY", "outcome_index": 0,
                         "condition_id": "x"})
    seen_params = []
    saved = (collect.get, config.DATA_API_PAGE_SIZE, config.DATA_API_MAX_PAGES)
    collect.get = _cursor_api(universe, 10, seen_params)
    config.DATA_API_PAGE_SIZE, config.DATA_API_MAX_PAGES = 10, 3
    try:
        # plain fetch: page cap after 30 rows, pre-news window not reached
        tr, trunc, oldest, _ = collect.fetch_trades({"condition": "x"})
        assert trunc and len(tr) == 30 and oldest == 971
        # v2 rows come back with the field names the code uses
        assert tr[0]["proxyWallet"] == "0xW" and tr[0]["outcomeIndex"] == 0
        # ladder: the $1000 level covers the window with the big trades only
        seen_params.clear()
        trades, truncated, min_usd = collect.fetch_market_trades(
            "x", needed_oldest=901)
        assert not truncated
        assert min_usd == 1000                       # recorded in the CSVs
        assert len(trades) == 10
        assert min(t["timestamp"] for t in trades) == 910
        # taker-only by default, market selected with `condition`
        assert all(p.get("taker_only") == "true" for p in seen_params)
        assert all(p.get("condition") == "x" for p in seen_params)
    finally:
        collect.get = saved[0]
        config.DATA_API_PAGE_SIZE, config.DATA_API_MAX_PAGES = saved[1:]


def test_api_error_is_loud():
    """A refused request must raise, never pass for "no trades" (this is how
    the retirement of Data API v1 would otherwise go unnoticed)."""
    from polyscanner import collect

    def refusing_get(url, params=None, retries=3):
        return None, 'http_410: {"error":"Data API v1 has been retired"}'

    saved = collect.get
    collect.get = refusing_get
    try:
        try:
            collect.fetch_trades({"condition": "x"}, label="test")
        except collect.DataAPIError as e:
            assert "retired" in str(e)
        else:
            raise AssertionError("an API error was swallowed")
    finally:
        collect.get = saved


def test_outcome_999_never_wins():
    from polyscanner.collect import normalize_trade
    t = normalize_trade({"proxy_wallet": "0xA", "outcome_index": 999})
    assert t["outcomeIndex"] == -1


def test_meta_lookup_probe():
    """fetch_market_meta probes lookup modes: when the Gamma condition_ids
    batch returns nothing (as observed live), it falls back to slug or
    CLOB lookups - loss=None can no longer come from a broken join."""
    from polyscanner import profile as prof

    gamma_market = {"conditionId": "c0", "outcomePrices": '["1","0"]',
                    "events": [{"id": "e0"}], "slug": "maduro-out"}
    clob_market = {"tokens": [{"outcome": "Yes", "winner": True},
                              {"outcome": "No", "winner": False}]}

    def fake_get(url, params=None, retries=3):
        # every Gamma batch filter returns [] (the live behaviour)
        if "gamma" in url:
            p = params if isinstance(params, dict) else dict(params or [])
            if "slug" in p:      # per-slug lookup works
                return ([gamma_market]
                        if p["slug"] == "maduro-out" else []), None
            return [], None
        return None, "failed"

    def fake_get_json(url, params=None, retries=3):
        if "clob" in url and url.endswith("/markets/c0"):
            return clob_market
        return fake_get(url, params, retries)[0]

    saved = (prof.get, prof.get_json)
    prof.get, prof.get_json = fake_get, fake_get_json
    infos = [{"cid": "c0", "slug": "maduro-out", "asset": "tok0"}]
    try:
        # full probe: batches fail -> slug succeeds
        prof._META_MODE[0] = "unprobed"
        meta = prof.fetch_market_meta(infos)
        assert prof._META_MODE[0] == "slug"
        assert meta == {"c0": {"win_idx": 0}}
        # direct clob lookup also resolves the winner
        assert prof._lookup("clob", infos) == {"c0": 0}
    finally:
        prof.get, prof.get_json = saved
        prof._META_MODE[0] = "unprobed"


def test_market_infos_from_trades():
    from polyscanner.profile import market_infos_from_trades
    trades = [
        {"conditionId": "c1", "slug": "s1", "asset": "a1",
         "side": "BUY", "price": 0.5, "size": 100, "timestamp": 1},
        {"conditionId": "c2", "slug": "s2", "asset": "a2",
         "side": "BUY", "price": 0.5, "size": 10000, "timestamp": 2},
        {"conditionId": "c1", "slug": None, "asset": None,
         "side": "SELL", "price": 0.9, "size": 50, "timestamp": 3},
    ]
    infos = market_infos_from_trades(trades)
    assert [x["cid"] for x in infos] == ["c2", "c1"]   # biggest first
    assert infos[1]["slug"] == "s1"                     # kept from 1st row


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"ok  {fn.__name__}")
    print(f"\n{len(fns)} tests passed.")
