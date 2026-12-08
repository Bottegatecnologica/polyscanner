"""Every threshold in one place.

A wallet is flagged when it passes every filter (F1, F3, F4). Each filter
is a plain rule that can be explained in one sentence, and the CSVs export
the underlying value of every filter, so near-misses stay visible and any
threshold can be changed here and re-applied offline with
`python -m polyscanner.rerank`.
"""

GAMMA = "https://gamma-api.polymarket.com"
DATA = "https://data-api.polymarket.com/v2"
CLOB = "https://clob.polymarket.com"

# --- Scope -------------------------------------------------------------------
DEFAULT_CATEGORIES = ("geopolitics", "world")

# --- Surprise gate --------------------------------------------------------------
MIN_JUMP = 0.50            # jump = 1 - winner's price 1 hour before t_public;
                           # >= 0.50 means the winner traded at <= 50 cents
PUBLIC_THRESHOLD = 0.90    # terminal price regime; its start = t_public
PRICE_HISTORY_DAYS = 60    # price-history window before resolution (decoupled
                           # from LOOKBACK: news often breaks weeks before the
                           # market formally resolves). Markets younger than
                           # the window are NOT excluded: the gate falls back
                           # to shorter windows (14d, 3d) automatically.
LOOKBACK = 14 * 86400      # pre-news trade window (seconds before t_public)
GATE_MAX_POINTS = 1500     # CLOB rejects too many candles per request (400):
                           # fidelity scales with the window to stay under this

# --- Stage 1: market filter (per wallet, per surprise market) ------------------
MIN_INFORMED_USD = 10000   # F1 stake: winning-side pre-news USD. High on
                           # purpose: below this sit mostly copycats and
                           # small players, less likely first-hand
                           # insiders.
EXPORT_MIN_USD = 1000      # floor for writing a row to market_flags.csv:
                           # keeps near-misses below F1 visible and lets
                           # rerank re-tune F1 offline down to this value
MIN_WALLETS = 10           # minimum wallet population to analyze a market

# --- Stage 2: wallet filters (evaluated on the F1 candidates) ------------------
# (side_share is not a filter: it feeds the insider_score and is exported as
#  a column. F2 was folded into the score; the numbering is kept stable.)
MAX_LIFETIME_EVENTS = 15   # F3 few markets: distinct events ever traded
MAX_LOSS_SHARE = 0.15      # F4 loss share: losses on FINISHED positions
                           # (market resolved, or fully sold) / capital
                           # put into them
LOSS_EPS = 0.05            # ranking only: insider_score = sum(bet_score) /
                           # (loss_share + LOSS_EPS). The epsilon avoids
                           # dividing by zero exactly on the most
                           # insider-like wallets (loss_share = 0)
MAX_PROFILE_FETCHES = 300  # safety cap on candidate wallets profiled per run
META_MAX_MARKETS = 150     # per-wallet cap on winner lookups when the mode
                           # is per-market (slug/clob): largest positions
                           # first; meta_capped marks affected profiles

# --- Evidence columns (never gate the flag) -----------------------------------
EXIT_WINDOW = 6 * 3600     # post-news window for "fast exit" evidence
FRESH_WALLET_DAYS = 30     # wallet younger than this at its first flagged
                           # market = burner evidence
CLUSTER_CO_TIMING_MIN = 60 # max |delta median_min_before| to link two wallets

# --- Data API v2 (trades) -----------------------------------------------------
# Polymarket retired Data API v1 on 24 October 2026. v2 pages with an opaque
# cursor (no offset), filters markets with `condition`, and returns rows in
# snake_case inside {"data": [...], "pagination": {...}}.
DATA_API_PAGE_SIZE = 1000  # v2 maximum per page
DATA_API_MAX_PAGES = 20    # per market fetch: up to 20,000 rows before the
                           # filter ladder below kicks in
AUDIT_PAGES = 20           # per wallet history: up to 20,000 trades; beyond
                           # that the profile is marked history_truncated
TAKER_ONLY = True          # read each fill once, on its taker side (same
                           # semantics as the published run). v2 reports
                           # `side` from each row's own wallet, so False would
                           # also include maker fills correctly.
TRADE_FILTER_LADDER = (None, 1000, 10000)
                           # when the pre-news window is out of reach, retry
                           # keeping only trades >= $1000, then >= $10000
                           # (filter_type=CASH). The level used is recorded in
                           # min_trade_usd (markets_scanned.csv and
                           # market_flags.csv).
GAMMA_OFFSET_LIMIT = 2000  # Gamma /markets returns 422 beyond ~2100
