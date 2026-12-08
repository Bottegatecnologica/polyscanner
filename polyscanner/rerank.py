"""Offline re-filter and re-rank: re-apply the thresholds in config.py to
the CSVs of a previous run, with no network. Change config.py, then:

    python -m polyscanner.rerank --outdir data

Reads market_flags.csv (raw values) and wallet_scores.csv (lifetime raw
values), recomputes F1/F3/F4 verdicts, bet_score and insider_score, and
rewrites wallet_scores.csv. market_flags.csv only contains rows above the
EXPORT_MIN_USD floor of the original run, and wallet_scores.csv only the
wallets profiled then: lowering F1 below the original candidates needs a
full re-run.
"""

import argparse
import os
import sys

import pandas as pd

from . import config, filters


def main(argv=None):
    ap = argparse.ArgumentParser(prog="polyscanner.rerank")
    ap.add_argument("--outdir", default="data",
                    help="folder with the CSVs of a previous run")
    a = ap.parse_args(argv)

    mf_path = os.path.join(a.outdir, "market_flags.csv")
    ws_path = os.path.join(a.outdir, "wallet_scores.csv")
    for p in (mf_path, ws_path):
        if not os.path.exists(p):
            sys.exit(f"{p!r} not found - run the full pipeline first.")
    mf = pd.read_csv(mf_path)
    ws = pd.read_csv(ws_path)

    # --- re-apply stage-1 raw values ----------------------------------------
    mf["F1_stake"] = mf["win_usd"] >= config.MIN_INFORMED_USD
    mf["personal_jump"] = (1.0 - mf["avg_entry"]).round(4)
    mf["bet_score"] = (mf["side_share"] * mf["personal_jump"]).round(4)
    mf.to_csv(mf_path, index=False)
    f1 = mf[mf["F1_stake"]]

    best = (f1.groupby(["wallet", "event_id"])["bet_score"].max()
            .groupby("wallet").sum().rename("bet_score_sum"))
    agg = (f1.groupby("wallet")
           .agg(n_f1_markets=("event_id", "nunique"),
                candidate_usd=("win_usd", "sum"),
                side_share_max=("side_share", "max"))
           .join(best).reset_index())
    ws = ws.drop(columns=["n_f1_markets", "candidate_usd", "side_share_max",
                          "bet_score_sum"], errors="ignore") \
           .merge(agg, on="wallet", how="left")
    ws["n_f1_markets"] = ws["n_f1_markets"].fillna(0).astype(int)

    # --- re-apply stage-2 raw values ----------------------------------------
    verdicts = ws.apply(lambda r: filters.wallet_verdict(
        {"lifetime_events": r.get("lifetime_events"),
         "loss_share": r.get("loss_share")}), axis=1, result_type="expand")
    for c in verdicts.columns:
        ws[c] = verdicts[c]
    ws["insider_score"] = ws.apply(
        lambda r: filters.insider_score(r.get("bet_score_sum"),
                                        r.get("loss_share")), axis=1)
    ws["flagged"] = ws["wallet_pass"] & (ws["n_f1_markets"] >= 1)

    cluster = filters.cluster_flagged_wallets(f1.to_dict("records"))
    ws["cluster_id"] = ws["wallet"].map(cluster)
    ws["_score"] = ws["insider_score"].fillna(-1.0)
    ws = ws.sort_values(["flagged", "_score", "candidate_usd"],
                        ascending=False).reset_index(drop=True)
    ws = ws.drop(columns=["_score", "wallet_pass"], errors="ignore")
    ws["rank"] = ws.index + 1
    ws.to_csv(ws_path, index=False)

    n = int(ws["flagged"].sum())
    print(f"{n} wallet(s) flagged with current thresholds.")
    print(ws[ws["flagged"]].head(25).to_string(index=False, max_colwidth=32))
    print(f"\nRewrote: {mf_path}, {ws_path}")


if __name__ == "__main__":
    main()
