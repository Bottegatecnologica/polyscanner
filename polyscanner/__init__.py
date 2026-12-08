"""polyscanner: a transparent scanner for insider-like trading on Polymarket.

Pipeline: collect -> surprise gate -> stage 1 (F1, per market) -> stage 2
(F3 and F4, per wallet) -> flag + insider_score ranking.

The output is a shortlist of leads for manual review, never a verdict.
"""

__version__ = "1.0.0"
