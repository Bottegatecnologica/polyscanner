"""Market-level heuristics: the surprise gate and per-wallet pre-news stats.

Pure functions: (market meta, trades, t_public) in -> per-wallet stats out.
Only BUY trades count for the market stats: buying the eventual winner
cheaply before the news is the pattern under study.

Definitions used throughout the project
---------------------------------------
t_public  The first moment of the final stretch in which the winning side
          trades at or above PUBLIC_THRESHOLD (0.90) and never drops below
          it again before resolution. It is the proxy for "the news is out".
jump      1 - (price of the winning side one hour before t_public). It is
          the payout per share that was still available to a buyer just
          before the news. A market is a "surprise" when jump >= MIN_JUMP
          (0.50), i.e. the winner traded at 50 cents or less an hour before
          the news.
"""

import pandas as pd

from . import config
from .api import get_json


def gate(m):
    """Surprise gate. Returns (t_public | None, jump | None).

    The price history covers PRICE_HISTORY_DAYS before resolution, because
    the news often breaks weeks before a market formally resolves. Markets
    younger than that window are not excluded: if the long request fails or
    comes back empty, the gate retries with shorter windows (14 days, then
    3 days).
    """
    for days in (config.PRICE_HISTORY_DAYS, 14, 3):
        pts = _fetch_history(m, days)
        if pts:
            return gate_from_points(pts)
    return None, None


def _fetch_history(m, days):
    """CLOB price history of the winning token for the last `days` before
    resolution.

    The endpoint rejects requests with too many candles (HTTP 400), so the
    candle size (fidelity, in minutes) grows with the window to stay under
    GATE_MAX_POINTS: 14 days -> ~14 min candles, 60 days -> ~58 min.
    """
    fidelity = max(10, (days * 1440) // config.GATE_MAX_POINTS + 1)
    hist = get_json(f"{config.CLOB}/prices-history", {
        "market": m["win_token"], "fidelity": fidelity,
        "startTs": m["res_ts"] - days * 86400,
        "endTs": m["res_ts"]})
    return [(int(p["t"]), float(p["p"]))
            for p in (hist or {}).get("history") or []]


def gate_from_points(pts):
    """Pure part of the gate: [(timestamp, price), ...] -> (t_public, jump).

    Walks backwards from resolution while the price stays >= 0.90; the last
    point reached is t_public. The reference price is the last point at
    least one hour before t_public (or the first point of the series if the
    series starts later than that).
    """
    if len(pts) < 6:
        return None, None
    t_pub = None
    for t, p in reversed(pts):
        if p < config.PUBLIC_THRESHOLD:
            break
        t_pub = t
    if t_pub is None:
        return None, None
    pre = [p for t, p in pts if t <= t_pub - 3600] or [pts[0][1]]
    jump = 1.0 - pre[-1]
    return (t_pub, jump) if jump >= config.MIN_JUMP else (None, jump)


def _parse(t, win_idx):
    try:
        return (float(t["timestamp"]), t.get("proxyWallet") or "",
                float(t["price"]), float(t["size"]),
                (t.get("side") or "").upper() == "BUY",
                int(t.get("outcomeIndex", -1)) == win_idx)
    except (KeyError, ValueError, TypeError):
        return None


def market_wallet_stats(m, trades, t_pub):
    """Per-wallet pre-news BUY statistics for one surprise market.

    Only buys in the LOOKBACK window before t_public count. Each row:
      wallet             proxy wallet address
      win_usd            USD spent buying the winning side
      total_usd          USD spent buying any side
      side_share         win_usd / total_usd (conviction)
      avg_entry          average price paid per winning share
                         (win_usd / winning shares bought)
      first_buy_ts       first winning-side buy (epoch seconds)
      last_buy_ts        last winning-side buy (epoch seconds)
      median_min_before  median minutes between a winning-side buy and
                         t_public
    """
    agg = {}
    for t in trades:
        p = _parse(t, m["win_idx"])
        if p is None:
            continue
        ts, wallet, price, size, buy, winner = p
        dt = t_pub - ts
        if not wallet or not buy or dt <= 0 or dt > config.LOOKBACK:
            continue
        usd = price * size
        a = agg.setdefault(wallet, {"win": 0.0, "tot": 0.0, "shares": 0.0,
                                    "dts": []})
        a["tot"] += usd
        if winner:
            a["win"] += usd
            a["shares"] += size
            a["dts"].append(dt)
    rows = []
    for w, a in agg.items():
        if a["win"] <= 0 or a["shares"] <= 0:
            continue
        rows.append({
            "wallet": w,
            "win_usd": round(a["win"], 2),
            "total_usd": round(a["tot"], 2),
            "side_share": round(a["win"] / a["tot"], 3),
            "avg_entry": round(a["win"] / a["shares"], 4),
            "first_buy_ts": int(t_pub - max(a["dts"])),
            "last_buy_ts": int(t_pub - min(a["dts"])),
            "median_min_before": round(pd.Series(a["dts"]).median() / 60, 1),
        })
    return rows


def post_news_exit(m, trades, t_pub, wallets):
    """Evidence only: winning-side SHARES sold within EXIT_WINDOW after
    t_public, as a fraction of the winning-side shares bought before it,
    plus the first post-news sell timestamp.

    Shares, not dollars: a position bought at 7 cents and sold at 97 cents
    would otherwise look fourteen times larger on the way out."""
    pre = dict.fromkeys(wallets, 0.0)
    sold = dict.fromkeys(wallets, 0.0)
    first_sell = dict.fromkeys(wallets, None)
    for t in trades:
        p = _parse(t, m["win_idx"])
        if p is None:
            continue
        ts, wallet, price, size, buy, winner = p
        if wallet not in pre or not winner:
            continue
        if buy and 0 < t_pub - ts <= config.LOOKBACK:
            pre[wallet] += size
        elif not buy and 0 < ts - t_pub <= config.EXIT_WINDOW:
            sold[wallet] += size
            if first_sell[wallet] is None or ts < first_sell[wallet]:
                first_sell[wallet] = int(ts)
    return {w: {"sell_frac": (round(min(sold[w] / pre[w], 1.0), 3)
                              if pre[w] > 0 else None),
                "first_sell_ts": first_sell[w]}
            for w in wallets}
