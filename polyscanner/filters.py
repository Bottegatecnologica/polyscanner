"""The filters, the insider score and the evidence columns.

Pure functions, no network.

FLAG (pass/fail):
  F1 stake        >= MIN_INFORMED_USD pre-news on the winning side,
                  in at least one surprise market       (stage 1)
  F3 few markets  lifetime_events <= MAX_LIFETIME_EVENTS (stage 2)
  F4 loss share   loss_share <= MAX_LOSS_SHARE           (stage 2)

RANKING (never gates):
  bet_score     = side_share * personal_jump   per F1 market, where
                  personal_jump = 1 - avg_entry (the payout captured from
                  the wallet's OWN entry price, not the market's jump)
  insider_score = sum of the wallet's best bet_score per event,
                  divided by (loss_share + LOSS_EPS)

side_share (the share of a wallet's pre-news money placed on the winner)
feeds bet_score but never gates the flag. The filters are numbered F1, F3
and F4: F2 was a conviction filter in an earlier design, folded into the
score, and the numbering was kept so that the code and the CSV columns
stay stable. Evidence columns (fresh_wallet, post-news exit, co-timing
cluster) never gate either.
"""

from . import config


# ------------------------------------------------- stage 1: market rows ---

def market_flag_row(m, row, n_wallets, t_pub, truncated):
    """One CSV row per (wallet, surprise market): F1 verdict + raw values
    + the per-bet score components."""
    personal_jump = round(1.0 - row["avg_entry"], 4)
    return {
        "wallet": row["wallet"], "event_id": m["event_id"],
        "condition_id": m["condition_id"], "question": m["question"],
        "win_usd": row["win_usd"], "side_share": row["side_share"],
        "avg_entry": row["avg_entry"],
        "personal_jump": personal_jump,
        "bet_score": round(row["side_share"] * personal_jump, 4),
        "n_wallets": n_wallets,
        "first_buy_ts": row["first_buy_ts"],
        "median_min_before_public": row["median_min_before"],
        "t_public_ts": t_pub,
        "F1_stake": row["win_usd"] >= config.MIN_INFORMED_USD,
        "trades_truncated": truncated,
    }


# ------------------------------------------- stage 2: lifetime filters ---

def wallet_verdict(profile):
    """F3-F4 on the lifetime profile. Returns dict of verdicts."""
    f3 = (profile["lifetime_events"] is not None
          and profile["lifetime_events"] <= config.MAX_LIFETIME_EVENTS)
    f4 = (profile["loss_share"] is not None
          and profile["loss_share"] <= config.MAX_LOSS_SHARE)
    return {"F3_few_markets": f3, "F4_low_loss_share": f4,
            "wallet_pass": f3 and f4}


def insider_score(bet_score_sum, loss_share):
    """Ranking metric: conviction-weighted personal jumps, boosted by a
    clean record. None when loss_share is unknown."""
    if loss_share is None or bet_score_sum is None:
        return None
    return round(bet_score_sum / (loss_share + config.LOSS_EPS), 3)


def fresh_wallet_flag(first_trade_ts, first_flag_t_pub):
    """Evidence: wallet born < FRESH_WALLET_DAYS before its first flagged
    market. None = unknown (truncated history)."""
    if first_trade_ts is None or first_flag_t_pub is None:
        return None
    return (first_flag_t_pub - first_trade_ts
            <= config.FRESH_WALLET_DAYS * 86400)


# --------------------------------------------------------- clustering ------

def cluster_flagged_wallets(rows):
    """Evidence only: link wallets that entered the SAME event at about the
    same time.

    For each (wallet, market) row the median entry time is rebuilt as an
    absolute timestamp: t_public_ts - median_min_before_public * 60. Using
    absolute time matters because the markets of one event (weekly variants
    of the same question) each have their own t_public. Two wallets are
    linked when their median entries on the same event are at most
    CLUSTER_CO_TIMING_MIN minutes apart; links chain through union-find.

    rows: iterable of dicts with wallet, event_id, t_public_ts and
    median_min_before_public. Returns {wallet: cluster_id} for clusters of
    two or more wallets. In a crowded market the chain can link unrelated
    accounts, so a shared cluster id is a weak signal on its own.
    """
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    by_event = {}
    for r in rows:
        med, tpub = r.get("median_min_before_public"), r.get("t_public_ts")
        if med is None or tpub is None or med != med or tpub != tpub:
            continue
        by_event.setdefault(r["event_id"], []).append(
            (r["wallet"], float(tpub) - float(med) * 60))
    for recs in by_event.values():
        recs.sort(key=lambda x: x[1])
        for i in range(len(recs)):
            for j in range(i + 1, len(recs)):
                if (recs[j][1] - recs[i][1]
                        > config.CLUSTER_CO_TIMING_MIN * 60):
                    break
                if recs[i][0] != recs[j][0]:
                    parent[find(recs[i][0])] = find(recs[j][0])

    groups = {}
    for r in rows:
        groups.setdefault(find(r["wallet"]), set()).add(r["wallet"])
    out = {}
    cid = 0
    for _, ws in sorted(groups.items()):
        if len(ws) >= 2:
            cid += 1
            for w in sorted(ws):
                out[w] = cid
    return out
