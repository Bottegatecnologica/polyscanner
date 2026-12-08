# polyscanner

[![tests](https://github.com/Bottegatecnologica/polyscanner/actions/workflows/tests.yml/badge.svg)](https://github.com/Bottegatecnologica/polyscanner/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/code-MIT-blue.svg)](LICENSE)
[![License: CC BY 4.0](https://img.shields.io/badge/report%20%26%20data-CC%20BY%204.0-lightgrey.svg)](LICENSE-DOCS.md)

**polyscanner looks for insider-like trading on Polymarket using only public data.**
It reads every market that resolved in a time window, finds the ones whose
outcome came as a surprise, and asks which wallets bet heavily on that
outcome *before* the news broke. The result is a short, ranked list of
wallets worth a closer look, with every number behind it saved in plain CSV
files.

> **A flag is a starting point, not an accusation.** Trading data cannot
> tell inside information from good analysis, good luck or a good source.
> Every wallet on the list needs a manual investigation before anyone draws
> a conclusion about it.

- **Read the investigation:** [article on anfossi.systems](https://anfossi.systems/writing/)
- **Read the full report:** [`report/polyscanner-report.pdf`](report/polyscanner-report.pdf)
- **Check the data:** [`data/`](data/)

---

## Contents

1. [The idea in one minute](#the-idea-in-one-minute)
2. [How the scanner works](#how-the-scanner-works)
3. [Install and run](#install-and-run)
4. [What you get](#what-you-get)
5. [Check a finding yourself](#check-a-finding-yourself)
6. [Limitations](#limitations)
7. [Possible improvements](#possible-improvements)
8. [Project layout](#project-layout)
9. [License](#license)

---

## The idea in one minute

On [Polymarket](https://polymarket.com), people buy shares in the outcome of
real-world events. A share pays $1 if the outcome happens and nothing if it
does not, so its price (between 0 and 1) reads as the market's estimated
probability.

Insider trading leaves a shape in that data. To profit from a secret you must
**bet before the secret comes out**, and the bet only pays well **when the
outcome was a surprise**. So the scanner asks three questions:

1. **Where could a secret have existed?** Only in markets where the winning
   side was cheap until the news, then jumped.
2. **Who put serious money on the winner before the jump?**
3. **Does the rest of that wallet's history look like a trader's, or like
   someone who only appears when they already know?**

Everything else is detail, and the detail is below.

---

## How the scanner works

```mermaid
flowchart TD
    A[All resolved markets in the window<br/>categories: geopolitics, world] --> B{Surprise gate<br/>winner at 50 cents or less<br/>one hour before the news?}
    B -- no --> X1[ignored: no secret to trade on]
    B -- yes --> C{At least 10 wallets<br/>bought before the news?}
    C -- no --> X2[skipped: no crowd to stand out from]
    C -- yes --> D{F1: at least $10,000<br/>on the winner before the news?}
    D -- no --> X3[kept in the CSV as a near-miss]
    D -- yes --> E[Download the wallet's<br/>full trading history]
    E --> F{F3: 15 events or fewer<br/>F4: lost 15% or less<br/>on finished bets?}
    F -- no --> X4[not flagged]
    F -- yes --> G[FLAGGED<br/>ranked by insider score]
```

### Step 1: the surprise gate

For each resolved market the scanner downloads the price history of the side
that won and looks for two things:

- **`t_public`**: the start of the final stretch in which the winner trades
  at 90 cents or more and never drops below again. This is the scanner's
  proxy for *the moment the news became public*.
- **`jump`**: one dollar minus the winner's price **one hour before**
  `t_public`. A market is a *surprise* when `jump` is at least 0.50, that is,
  when the winner was trading at **50 cents or less** an hour before the
  news.

```
price of the winning side
 1.00 ┤                                        ██████████
 0.90 ┤- - - - - - - - - - - - - - - - - - - - ██████████  final zone
      │                                       ▲
      │                    jump of 50 cents   │
 0.10 ┤ ~~~~~ market asleep ~~~~~~~~~~~~~~~~~~┘
 0.00 └───────────────────────────────────────┼──────────┼──> time
                                          t_public    resolution
      [==== only buys in the 14 days before t_public count ====]
```

A market where the favourite drifted from 70 cents to a dollar is ignored:
nobody needed a secret to call it.

"Surprise" is a property of the **market**, not of a single bet. Measuring a
personal surprise for every wallet in every market would mean computing entry
prices for millions of trades in thousands of markets with no secret in them.
Filtering the markets first and ranking each wallet's own entry price later
(step 4) is far cheaper and loses nothing that matters.

### Step 2: follow the money (filter F1)

In each surprise market the scanner looks at every **buy** in the 14 days
before `t_public` and computes, per wallet:

| Field | Plain meaning |
| --- | --- |
| `win_usd` | dollars spent buying the winning side before the news |
| `side_share` | of all the wallet's pre-news buys in this market, the share that went on the winner (1.0 = all on the right side) |
| `avg_entry` | average price paid per winning share (dollars spent / shares bought) |

**F1 keeps wallets with at least $10,000 on the winner.** The bar is high on
purpose: below it you mostly find copycats and small bets. Every wallet with
at least $1,000 is still written to the CSV, so near-misses stay visible.

### Step 3: look at the wallet's whole life (filters F3 and F4)

One lucky bet proves nothing, so the scanner downloads each candidate's full
trading history and applies two rules:

| Filter | Rule | Why |
| --- | --- | --- |
| **F3** few events | 15 distinct events or fewer, ever | insiders tend to show up for their event; professional traders touch hundreds |
| **F4** low losses | 15% or less of the money put into **finished** bets was lost | people betting on outcomes they already know are rarely wrong |

A bet is *finished* when its market has resolved, or when the wallet sold
every share it bought. `loss_share` is measured once, at the time of the scan,
over the wallet's whole history up to then: for every finished bet, work out
whether it ended in profit or loss; add up the dollars lost on the losing
bets; divide by all the dollars put into finished bets. Open bets are left
out until they finish.

*Example:* three finished bets of $1,000, $2,000 and $7,000; the first two
lost $600 between them, the third won. Loss share = 600 / 10,000 = 6%.

It is deliberately **not** profit and loss: one big win can hide many losing
bets, while `loss_share` only asks how much of the money at risk turned out to
be wrong.

**A wallet is flagged when it passes F1, F3 and F4.**

### Step 4: put the list in order

The filters decide *who* is on the list. A score decides the *order*:

```
bet_score     = side_share × (1 − avg_entry)          for each market
insider_score = Σ best bet_score per event  ÷  (loss_share + 0.05)
```

- **`bet_score`** is conviction times the payout the wallet captured from its
  own entry price. All-in at 7 cents scores 0.93; a hedger with a quarter of
  its money on the winner at 50 cents scores 0.13.
- Several markets about the same event (weekly variants of one question)
  count **once**, through the best one.
- The **denominator** rewards a clean record: a wallet that never lost gets a
  twenty-fold multiplier. The `+ 0.05` avoids dividing by zero.

A wallet can be flagged and still rank last: one that bought at 95 cents a few
minutes before `t_public` passes the filters but captured almost nothing. That
is a fast news reader, and the score says so.

### Evidence columns (they never decide anything)

| Column | What it tells you |
| --- | --- |
| `fresh_wallet` | the wallet's first trade came less than 30 days before the flagged bet |
| `entry_first_utc`, `t_public_utc`, `exit_first_utc` | the timeline: first buy, news proxy, first sale after the news |
| `post_news_sell_frac` | share of the pre-news winning **shares** sold within 6 hours of the news |
| `cluster_id` | wallets that entered the same event within 60 minutes of each other (weak on its own: in a crowded market it links strangers) |
| `min_trade_usd` | the market's trades had to be fetched with a dollar floor (see limitations) |

---

## Install and run

You need **Python 3.10 or newer**. No account or API key: Polymarket's data
APIs are public.

```bash
git clone https://github.com/Bottegatecnologica/polyscanner.git
cd polyscanner
pip install -e .
```

On Windows, if the `polyscanner` command is not found after installing, use
`python -m polyscanner` (or `py -m polyscanner`) in its place: pip's script
folder is often not on the PATH.

Run the full analysis (the default window is 1 November 2025 to 1 May 2026,
categories geopolitics and world). It makes many thousands of requests and can
take a few hours:

```bash
polyscanner --start 2025-11-01 --end 2026-05-01 --outdir data
```

A quick test on a handful of markets:

```bash
polyscanner --max-markets 50 --outdir test-run
```

Change a threshold in [`polyscanner/config.py`](polyscanner/config.py) and
re-apply it to an existing run **in seconds, without the network**:

```bash
python -m polyscanner.rerank --outdir data
```

Other commands:

```bash
polyscanner --resume-from-flags --outdir data   # redo only the wallet profiles
python -m polyscanner.diag 0xWALLET             # inspect one wallet's profile
pip install -e ".[test]" && python -m pytest    # run the tests (no network)
```

---

## What you get

Three CSV files, one per stage, so every decision can be traced back, plus
a summary of the flagged wallets that the report is built on:

| File | One row per | Open it to… |
| --- | --- | --- |
| [`markets_scanned.csv`](data/markets_scanned.csv) | market in the window | see which markets passed the surprise gate, which were skipped and why (`skip_reason`) |
| [`market_flags.csv`](data/market_flags.csv) | wallet × surprise market, $1,000 or more on the winner | see timing, stake, entry price and score of every relevant bet |
| [`wallet_scores.csv`](data/wallet_scores.csv) | F1 candidate wallet | see the lifetime profile, each filter's verdict, the score and the rank |
| [`flagged_wallets.csv`](data/flagged_wallets.csv) | flagged wallet | see every figure shown on that wallet's card in the report, with links to its Polymarket profile and to Polygonscan |

**Rule of thumb:** open `wallet_scores.csv`, keep `flagged = True`, sort by
`insider_score` from high to low. That is the review queue.

Nothing is dropped silently: a skipped market has a `skip_reason`, a wallet
whose history could not be fetched in full has `history_truncated = True`,
and a profile computed on its largest markets only has `meta_capped = True`.

---

## Check a finding yourself

You do not have to trust the scanner. Take any flagged wallet and check it by
hand:

1. **Find the row.** In `data/wallet_scores.csv`, copy the `wallet` address and
   note its `example_market`.
2. **Find the bet.** In `data/market_flags.csv`, filter on the same `wallet`.
   You get the market (`question`), the dollars on the winner (`win_usd`), the
   average price (`avg_entry`), the first buy (`entry_first_utc`) and the news
   proxy (`t_public_utc`).
3. **See the trades.** Open the wallet's public page,
   `https://polymarket.com/profile/<wallet>`, or ask the API directly in your
   browser:
   `https://data-api.polymarket.com/v2/trades?user=<wallet>&start=1&limit=500`.
   Each trade shows its time, side, price and size.
4. **See the money.** The address is a wallet on the Polygon blockchain. On
   [polygonscan.com](https://polygonscan.com), search the address to see where
   its funds came from and where they went. This is the start of a funding
   investigation, which the scanner does not do.
5. **Check the news.** Compare `entry_first_utc` with the time the event was
   first reported by news agencies. `t_public` is a proxy; the wire time is the
   real test.

If steps 2 to 5 do not match what the CSV says, open an issue.

---

## Limitations

- **A flag is not proof.** Market data cannot separate inside information from
  exceptional analysis. Every flag needs a manual investigation.
- **Taker trades only.** Every trade has two sides: the *maker*, whose order
  was waiting in the book, and the *taker*, who accepted it. Polymarket's Data
  API reports each trade from the taker's point of view, so a maker's row read
  naively turns a sale into a purchase. The scanner therefore reads only the
  trades where the wallet was the taker. A wallet that trades mostly by leaving
  orders in the book shows only part of its history, which can make it look
  like it traded fewer events than it did.
- **One wallet at a time.** Someone who splits a stake across many small
  wallets slips under the $10,000 bar. `cluster_id` is the only trace that can
  leave, and it is weak. Grouping wallets by common gas origin or common funds
  destination could recover some of these false negatives.
- **Buying only.** An insider who expresses certainty by *selling* the losing
  side is not detected.
- **Thin markets are skipped.** This is a demonstration, so markets with fewer
  than 10 early buyers are left out for data quality, although quiet markets
  are a natural place to hide.
- **API limits.** The scanner reads up to 20,000 trades per market (Data API
  v2, 1,000 per page). When the pre-news window is still out of reach, it
  re-asks for
  trades of $1,000 or more, then $10,000 or more, and records the level in
  `min_trade_usd`. Smaller trades in those markets are not seen. A market that
  still cannot be covered is skipped with `skip_reason =
  incomplete_pre_news_trades`.
- **`t_public` is a proxy.** It is read from prices, not from a news feed.
- **No ground truth.** There is no public list of confirmed insiders and
  ordinary traders, so the error rate cannot be measured and the thresholds
  are reasoned, not fitted.
- **Public data moves.** Markets can be re-labelled and APIs can change what
  they return, so a new run can differ slightly from the CSVs in `data/`, which
  are the snapshot used in the report.

## Possible improvements

- **A labelled dataset** of confirmed cases and ordinary traders, split into a
  calibration set and a validation set, to measure precision and recall.
- **Maker trades**, read with the correct side, for complete wallet histories.
- **Funds and gas on chain**: where each wallet got its money and the gas for
  its fees, and where the winnings went; cluster wallets by common gas origin
  and common funds destination.
- **News timestamps** from wire services in place of the price-based
  `t_public`.
- **Sell-side detection** and **thin markets** with a separate, stricter rule
  set.
- **A forward test**: freeze the configuration and run it on a new window before
  any new case becomes public.

---

## Project layout

```
polyscanner/
├── polyscanner/
│   ├── config.py      every threshold, in one place
│   ├── collect.py     markets and trades from the public APIs
│   ├── heuristics.py  surprise gate and per-wallet stats in each market
│   ├── filters.py     F1, F3, F4, scores and co-timing clusters
│   ├── profile.py     lifetime profile of a wallet (F3, F4 inputs)
│   ├── run.py         the pipeline and the command line
│   ├── rerank.py      re-apply thresholds offline
│   ├── diag.py        inspect one wallet
│   └── api.py         HTTP with retries and rate-limit backoff
├── tests/             network-free tests on synthetic data
├── data/              the CSVs of the published run
└── report/            the investigation report (PDF)
```

---

## License

- **Code:** [MIT](LICENSE).
- **Report, documentation and data:** [CC BY 4.0](LICENSE-DOCS.md).

Built by [Guglielmo Anfossi](https://anfossi.systems), blockchain investigator.
