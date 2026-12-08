"""Command line and orchestration. Reads top to bottom like the method:

    collect -> surprise gate -> stage 1 (F1, per market)
            -> stage 2 (F3 and F4, per wallet) -> flag + insider_score

Usage:
    python -m polyscanner --start 2025-11-01 --end 2026-05-01
    python -m polyscanner --resume-from-flags   # skip the market scan,
                                                # reuse market_flags.csv,
                                                # redo the wallet profiles

Outputs (CSV, in --outdir): markets_scanned.csv, market_flags.csv,
wallet_scores.csv.
"""

import argparse
import os
import sys
from datetime import date, datetime, timezone

import pandas as pd

from . import __version__, config, filters
from .collect import (DataAPIError, coverage_ok, fetch_market_trades,
                      fetch_markets_in_scope, resolve_category_tag_ids)

MAX_CONSECUTIVE_API_ERRORS = 5   # in a row = the API changed: stop the run
from .heuristics import gate, market_wallet_stats, post_news_exit
from .profile import wallet_profile


def _utc(ts, fmt="%Y-%m-%d %H:%M"):
    """Epoch -> UTC string for the CSVs. None/NaN-safe."""
    if ts is None or ts != ts:
        return None
    return datetime.fromtimestamp(int(ts), timezone.utc).strftime(fmt)


def _iso_date(s):
    """argparse type: fail fast on malformed --start/--end."""
    try:
        date.fromisoformat(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{s!r} is not YYYY-MM-DD")
    return s


# ------------------------------------------------------- gate + stage 1 ---

def scan_markets(markets, outdir):
    """Gate + stage-1 stake filter (F1).

    Writes markets_scanned.csv (every market with its gate/coverage
    verdict) and market_flags.csv (every wallet-market row above the
    EXPORT_MIN_USD floor, with F1 verdict + ranking ingredients).
    Returns the flag rows."""
    flag_rows, mkt_rows = [], []
    n_pass = 0
    api_errors = 0
    for i, m in enumerate(markets, 1):
        t_pub, jump = gate(m)
        if t_pub is not None:
            n_pass += 1
        if i == 1 or i % 50 == 0 or i == len(markets):
            print(f"  gate progress [{i}/{len(markets)}] "
                  f"{n_pass} surprise(s) so far", flush=True)

        row = {"condition_id": m["condition_id"], "event_id": m["event_id"],
               "question": m["question"], "category": m.get("category", ""),
               "jump": jump, "passed": t_pub is not None,
               "trades_truncated": False, "coverage_ok": None,
               "skip_reason": "", "n_trades_fetched": 0, "n_wallets": 0,
               "min_trade_usd": None}
        if t_pub is None:                       # not a surprise: gate only
            mkt_rows.append(row)
            continue

        try:
            trades, truncated, min_usd = fetch_market_trades(
                m["condition_id"], t_pub - config.LOOKBACK,
                label=m["question"][:40])
            api_errors = 0
        except DataAPIError as e:
            api_errors += 1
            print(f"  ! {e}", file=sys.stderr)
            if api_errors >= MAX_CONSECUTIVE_API_ERRORS:
                sys.exit(f"Stopping: {api_errors} trade requests failed in a "
                         f"row. The Data API has probably changed; see the "
                         f"last error above.")
            row.update(coverage_ok=False, skip_reason="api_error")
            mkt_rows.append(row)
            continue
        ok, skip_reason = coverage_ok(trades, t_pub, truncated)
        stats = market_wallet_stats(m, trades, t_pub)
        if ok and len(stats) < config.MIN_WALLETS:
            ok, skip_reason = False, "insufficient_wallet_population"
        row.update(trades_truncated=truncated, coverage_ok=ok,
                   skip_reason=skip_reason or "",
                   n_trades_fetched=len(trades), n_wallets=len(stats),
                   min_trade_usd=min_usd)
        mkt_rows.append(row)
        if not ok:
            print(f"  [{i}/{len(markets)}] SKIP {skip_reason} "
                  f"{m['question'][:48]!r}", flush=True)
            continue

        mrows = [filters.market_flag_row(m, s, len(stats), t_pub, truncated)
                 for s in stats if s["win_usd"] >= config.EXPORT_MIN_USD]
        candidates = {r["wallet"] for r in mrows if r["F1_stake"]}
        exits = post_news_exit(m, trades, t_pub, candidates)
        for r in mrows:
            e = exits.get(r["wallet"]) or {}
            r.update(entry_first_utc=_utc(r.pop("first_buy_ts")),
                     t_public_utc=_utc(r["t_public_ts"]),
                     min_trade_usd=min_usd,
                     post_news_sell_frac=e.get("sell_frac"),
                     exit_first_utc=_utc(e.get("first_sell_ts")))
        flag_rows.extend(mrows)

        flt = f", trades>=${min_usd}" if min_usd else ""
        print(f"  [{i}/{len(markets)}] PASS jump={jump:.2f} "
              f"{m['question'][:48]!r} ({len(stats)} wallets, "
              f"{len(candidates)} pass F1{flt})", flush=True)

    pd.DataFrame(mkt_rows).to_csv(f"{outdir}/markets_scanned.csv",
                                  index=False)
    if not flag_rows:
        sys.exit("No wallet above EXPORT_MIN_USD in any surprise market.")
    pd.DataFrame(flag_rows).to_csv(f"{outdir}/market_flags.csv", index=False)
    return flag_rows


# --------------------------------------------------------------- stage 2 ---

def score_wallets(flag_rows, outdir):
    """Stage 2: lifetime filters F3 and F4 on the F1 candidates, then the
    ranking.

    Flag = F1 & F3 & F4. Ranking = insider_score: sum of the wallet's
    best bet_score per event / (loss_share + LOSS_EPS)."""
    ff = pd.DataFrame(flag_rows)
    f1 = ff[ff["F1_stake"]]
    if f1.empty:
        sys.exit("No wallet passed the stake filter (F1).")

    # best sub-market per event, so correlated sub-markets don't stack
    best = (f1.groupby(["wallet", "event_id"])["bet_score"].max()
            .groupby("wallet").sum().rename("bet_score_sum"))
    cands = (f1.groupby("wallet")
             .agg(n_f1_markets=("event_id", "nunique"),
                  candidate_usd=("win_usd", "sum"),
                  side_share_max=("side_share", "max"),
                  first_flag_t_pub=("t_public_ts", "min"))
             .join(best).reset_index()
             .sort_values(["bet_score_sum", "candidate_usd"],
                          ascending=False))
    if len(cands) > config.MAX_PROFILE_FETCHES:
        print(f"  ! {len(cands)} candidates, profiling only the top "
              f"{config.MAX_PROFILE_FETCHES}", file=sys.stderr)
        cands = cands.head(config.MAX_PROFILE_FETCHES)

    print(f"[3/4] Lifetime profiles for {len(cands)} F1 candidates ...")
    recs = []
    api_errors = 0
    for i, c in enumerate(cands.itertuples(index=False), 1):
        try:
            p = wallet_profile(c.wallet)
            api_errors = 0
        except DataAPIError as e:
            api_errors += 1
            print(f"  ! {e}", file=sys.stderr)
            if api_errors >= MAX_CONSECUTIVE_API_ERRORS:
                sys.exit(f"Stopping: {api_errors} wallet histories failed in "
                         f"a row. The Data API has probably changed.")
            p = {"wallet": c.wallet, "lifetime_events": None,
                 "loss_share": None, "closed_usd": None,
                 "n_closed_markets": 0, "n_history_trades": 0,
                 "meta_capped": False, "first_trade_ts": None,
                 "history_truncated": True}
        v = filters.wallet_verdict(p)
        rec = {**c._asdict(), **p, **v,
               "insider_score": filters.insider_score(c.bet_score_sum,
                                                      p["loss_share"]),
               "fresh_wallet": filters.fresh_wallet_flag(
                   p["first_trade_ts"], c.first_flag_t_pub)}
        recs.append(rec)
        print(f"  [{i}/{len(cands)}] {c.wallet[:14]}... "
              f"events={p['lifetime_events']} loss={p['loss_share']} "
              f"score={rec['insider_score']} "
              f"-> {'FLAG' if v['wallet_pass'] else 'no'}", flush=True)

    print("[4/4] Final table ...")
    w = pd.DataFrame(recs)
    w["flagged"] = w["wallet_pass"]              # F1 holds by construction
    w["cluster_id"] = w["wallet"].map(
        filters.cluster_flagged_wallets(f1.to_dict("records")))
    w["first_trade_utc"] = w["first_trade_ts"].map(
        lambda t: _utc(t, "%Y-%m-%d"))
    w["example_market"] = w["wallet"].map(
        f1.groupby("wallet")["question"].first())

    w["_score"] = w["insider_score"].fillna(-1.0)   # None ranks last
    w = w.sort_values(["flagged", "_score", "candidate_usd"],
                      ascending=False).reset_index(drop=True)
    w = w.drop(columns=["_score"])
    w["rank"] = w.index + 1

    cols = ["rank", "wallet", "flagged", "insider_score", "bet_score_sum",
            "n_f1_markets", "candidate_usd", "side_share_max",
            "lifetime_events", "loss_share", "closed_usd",
            "n_closed_markets", "meta_capped", "F3_few_markets",
            "F4_low_loss_share", "fresh_wallet", "first_trade_utc",
            "history_truncated", "cluster_id", "example_market"]
    cols = [c for c in cols if c in w.columns]
    w[cols].to_csv(f"{outdir}/wallet_scores.csv", index=False)

    n_flag = int(w["flagged"].sum())
    print(f"\n{n_flag} wallet(s) flagged (F1 & F3 & F4), "
          f"ranked by insider_score:")
    print(w[w["flagged"]][cols].head(25).to_string(index=False,
                                                   max_colwidth=32))
    print("\nSaved: markets_scanned.csv, market_flags.csv, wallet_scores.csv")
    return w


# ------------------------------------------------------------------ CLI ----

def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)
    ap = argparse.ArgumentParser(
        prog="polyscanner",
        description="Scan resolved Polymarket markets for insider-like "
                    "trading and write the shortlist to CSV files.")
    ap.add_argument("--start", type=_iso_date, default="2025-11-01",
                    help="first resolution date, YYYY-MM-DD "
                         "(default: 2025-11-01)")
    ap.add_argument("--end", type=_iso_date, default="2026-05-01",
                    help="last resolution date, YYYY-MM-DD "
                         "(default: 2026-05-01)")
    ap.add_argument("--max-markets", type=int, default=None,
                    help="stop after this many markets (quick test runs)")
    ap.add_argument("--categories",
                    default=",".join(config.DEFAULT_CATEGORIES),
                    help="Polymarket category tags, comma separated "
                         "(default: geopolitics,world)")
    ap.add_argument("--outdir", default="data",
                    help="folder for the CSV files (default: data)")
    ap.add_argument("--resume-from-flags", action="store_true",
                    help="skip the market scan and reuse market_flags.csv "
                         "(redoes wallet profiles + final table only)")
    ap.add_argument("--version", action="version",
                    version=f"polyscanner {__version__}")
    a = ap.parse_args(argv)
    os.makedirs(a.outdir, exist_ok=True)

    if a.resume_from_flags:
        mf_path = os.path.join(a.outdir, "market_flags.csv")
        if not os.path.exists(mf_path):
            sys.exit(f"{mf_path!r} not found - run a full scan first.")
        print(f"[resume] Reusing {mf_path}")
        score_wallets(pd.read_csv(mf_path).to_dict("records"), a.outdir)
        return

    print("[1/4] Markets + surprise gate ...")
    slugs = tuple(s.strip().lower()
                  for s in a.categories.split(",") if s.strip())
    tag_ids = resolve_category_tag_ids(slugs)
    print(f"      Categories: {', '.join(slugs)}")
    markets = fetch_markets_in_scope(a.start, a.end, tag_ids, a.max_markets)
    print(f"      Collected {len(markets)} in-scope markets")

    print("[2/4] Gate + stage-1 stake filter ...")
    flag_rows = scan_markets(markets, a.outdir)
    score_wallets(flag_rows, a.outdir)


if __name__ == "__main__":
    main()
