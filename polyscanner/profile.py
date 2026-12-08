"""Stage 2: the lifetime wallet profile (account-level signals).

One full-history fetch per candidate wallet, then pure computation:
  lifetime_events  distinct events ever traded (F3), counted from the
                   trades' eventSlug.
  loss_share       losses on FINISHED bets divided by the capital put into
                   them (F4). A position (market, outcome) is finished when
                   its market has resolved, or when the wallet sold all the
                   shares it bought. For each finished position:
                   pnl = sell proceeds + resolution payout of the shares
                   still held - buy cost.
  first_trade_ts   used for the fresh-wallet evidence flag (None when the
                   history is truncated and the first trade is unknown).

Taker-only history. By default (config.TAKER_ONLY) each fill is read once,
on its taker side. A wallet that trades mostly through resting limit orders
therefore shows only part of its activity (see the limitations in the
README). The full history is requested with start=1; without it Data API v2
only goes back three years.

Winner lookup. The Gamma condition_ids batch filter proved unreliable
(it can return nothing), so the resolved winner of each market is found
with a 5-mode probe, cheapest first, cached for the whole run:
  cids_repeat / cids_comma  Gamma /markets?condition_ids=... (batch)
  tokens_comma              Gamma /markets?clob_token_ids=... (batch)
  slug                      Gamma /markets?slug=... (one per market)
  clob                      CLOB /markets/{condition_id} (one per market)
Per-market modes are capped at META_MAX_MARKETS per wallet (largest
positions first); `meta_capped` marks profiles computed on the cap.
`python -m polyscanner.diag 0xWALLET` tests every mode on a real wallet.
"""

import time
from . import config
from .api import get, get_json
from .collect import fetch_trades, winner_index

_META_MODE = ["unprobed"]
_BATCH_MODES = ("cids_repeat", "cids_comma", "tokens_comma")
_ALL_MODES = _BATCH_MODES + ("slug", "clob")


def _clob_win_idx(mk):
    toks = (mk or {}).get("tokens") or []
    win = [i for i, tk in enumerate(toks) if tk.get("winner")]
    return win[0] if len(win) == 1 else None


def _lookup(mode, infos):
    """Resolve winners for a list of {"cid","slug","asset"} dicts.
    Returns {cid: win_idx}. Only resolved markets appear."""
    out = {}
    if mode in _BATCH_MODES:
        for i in range(0, len(infos), 20):
            chunk = infos[i:i + 20]
            if mode == "cids_repeat":
                params = [("condition_ids", x["cid"]) for x in chunk]
                params.append(("limit", 100))
            elif mode == "cids_comma":
                params = {"condition_ids": ",".join(x["cid"] for x in chunk),
                          "limit": 100}
            else:  # tokens_comma
                params = {"clob_token_ids": ",".join(
                    x["asset"] for x in chunk if x.get("asset")),
                    "limit": 100}
            batch, err = get(f"{config.GAMMA}/markets", params)
            for mk in batch or []:
                w = winner_index(mk)
                if w is not None and mk.get("conditionId"):
                    out[mk["conditionId"]] = w
            time.sleep(0.15)
    elif mode == "slug":
        for x in infos:
            if not x.get("slug"):
                continue
            batch = get_json(f"{config.GAMMA}/markets",
                             {"slug": x["slug"], "limit": 1}) or []
            for mk in batch:
                w = winner_index(mk)
                if w is not None and mk.get("conditionId"):
                    out[mk["conditionId"]] = w
            time.sleep(0.1)
    else:  # clob
        for x in infos:
            mk = get_json(f"{config.CLOB}/markets/{x['cid']}")
            w = _clob_win_idx(mk)
            if w is not None:
                out[x["cid"]] = w
            time.sleep(0.1)
    return out


def fetch_market_meta(infos):
    """{cid: {win_idx}} for resolved markets, probing the lookup mode once."""
    infos = [x for x in infos if x.get("cid")]
    if not infos:
        return {}
    if _META_MODE[0] == "unprobed":
        sample = infos[:5]
        for mode in _ALL_MODES:
            if _lookup(mode, sample):
                _META_MODE[0] = mode
                break
        else:
            _META_MODE[0] = "clob"  # last resort; may still find nothing
        print(f"      market-winner lookup mode: {_META_MODE[0]}",
              flush=True)
    win = _lookup(_META_MODE[0], infos)
    return {cid: {"win_idx": w} for cid, w in win.items()}


def profile_from_history(trades, meta, truncated, meta_capped=False):
    """Pure part: lifetime profile from a raw (taker-only) history.

    meta: {condition_id: {"win_idx": int}} for markets known to be resolved.
    """
    events = set()
    pos = {}
    for t in trades:
        cid = t.get("conditionId")
        events.add(t.get("eventSlug") or cid)
        try:
            price, size = float(t["price"]), float(t["size"])
            buy = (t.get("side") or "").upper() == "BUY"
            out_idx = int(t.get("outcomeIndex", -1))
        except (KeyError, ValueError, TypeError):
            continue
        p = pos.setdefault((cid, out_idx), {
            "b_usd": 0.0, "s_usd": 0.0, "b_sh": 0.0, "s_sh": 0.0})
        if buy:
            p["b_usd"] += price * size
            p["b_sh"] += size
        else:
            p["s_usd"] += price * size
            p["s_sh"] += size

    capital = losses = 0.0
    closed_cids = set()
    for (cid, out_idx), p in pos.items():
        if p["b_usd"] <= 0:
            continue  # sell-only leg: no capital deployed here
        m = meta.get(cid)
        net_sh = max(p["b_sh"] - p["s_sh"], 0.0)
        if m is not None:                       # market resolved
            payout = net_sh if out_idx == m["win_idx"] else 0.0
        elif net_sh <= p["b_sh"] * 1e-6:        # sold out before resolution
            payout = 0.0
        else:
            continue                            # still open: not finished
        closed_cids.add(cid)
        pnl = p["s_usd"] + payout - p["b_usd"]
        capital += p["b_usd"]
        losses += max(-pnl, 0.0)

    ts = [float(t["timestamp"]) for t in trades
          if t.get("timestamp") is not None]
    return {
        "lifetime_events": len(events) if trades else None,
        "loss_share": round(losses / capital, 4) if capital > 0 else None,
        "closed_usd": round(capital, 2),
        "n_closed_markets": len(closed_cids),
        "n_history_trades": len(trades),
        "meta_capped": meta_capped,
        # the first trade is only reliable if the whole history was fetched
        "first_trade_ts": (None if truncated or not ts
                           else int(min(ts))),
        "history_truncated": truncated,
    }


def market_infos_from_trades(trades):
    """Unique markets seen in a history, largest BUY capital first:
    [{"cid","slug","asset","usd"}]."""
    info = {}
    for t in trades:
        cid = t.get("conditionId")
        if not cid:
            continue
        rec = info.setdefault(cid, {"cid": cid, "slug": t.get("slug"),
                                    "asset": t.get("asset"), "usd": 0.0})
        rec["slug"] = rec["slug"] or t.get("slug")
        rec["asset"] = rec["asset"] or t.get("asset")
        try:
            if (t.get("side") or "").upper() == "BUY":
                rec["usd"] += float(t["price"]) * float(t["size"])
        except (KeyError, ValueError, TypeError):
            pass
    return sorted(info.values(), key=lambda x: x["usd"], reverse=True)


def wallet_profile(wallet):
    """Network part: fetch the taker-only history and the winners, then
    compute the profile."""
    trades, truncated, _, _ = fetch_trades(
        {"user": wallet, "start": 1}, config.AUDIT_PAGES,
        label=f"wallet {wallet[:10]}...")
    infos = market_infos_from_trades(trades)
    capped = len(infos) > config.META_MAX_MARKETS
    meta = fetch_market_meta(infos[:config.META_MAX_MARKETS])
    p = profile_from_history(trades, meta, truncated, meta_capped=capped)
    p["wallet"] = wallet
    return p

