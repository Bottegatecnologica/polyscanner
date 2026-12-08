"""Diagnostics for a single wallet (useful when loss_share comes out empty):

    python -m polyscanner.diag 0xWALLET

Prints: trades fetched, sample row keys, distinct markets, how many
winners each lookup mode resolves, and the computed profile.
"""

import sys

from . import config, profile
from .collect import fetch_trades


def main(argv=None):
    args = argv if argv is not None else sys.argv[1:]
    if not args:
        sys.exit("usage: python -m polyscanner.diag 0xWALLET")
    wallet = args[0]

    trades, truncated, oldest, newest = fetch_trades(
        {"user": wallet, "start": 1}, config.AUDIT_PAGES,
        label=wallet[:12])
    print(f"trades fetched : {len(trades)} (truncated={truncated})")
    if not trades:
        sys.exit("no trades - wrong address or empty history")
    print(f"sample row keys: {sorted(trades[0].keys())}")
    infos = profile.market_infos_from_trades(trades)
    print(f"distinct markets: {len(infos)} "
          f"(slug known: {sum(1 for x in infos if x['slug'])}, "
          f"asset known: {sum(1 for x in infos if x['asset'])})")

    sample = infos[:8]
    for mode in profile._ALL_MODES:
        try:
            win = profile._lookup(mode, sample)
        except Exception as e:
            print(f"mode {mode:12s}: ERROR {e}")
            continue
        print(f"mode {mode:12s}: {len(win)}/{len(sample)} winners resolved")

    profile._META_MODE[0] = "unprobed"
    p = profile.wallet_profile(wallet)
    print("\nprofile:")
    for k in ("lifetime_events", "loss_share", "closed_usd",
              "n_closed_markets", "n_history_trades", "meta_capped",
              "first_trade_ts", "history_truncated"):
        print(f"  {k}: {p[k]}")


if __name__ == "__main__":
    main()
