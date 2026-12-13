"""
One-time fill (2026-12-13): EPS and average shares for Yahoo rows that have none,
from the SEC filings for the same period.

Yahoo has served income statements without the share-count and EPS lines since
2026-12-06 (a direct request returns net income but no data for Diluted / Basic
EPS and Average Shares). The SEC importer now fills those empty cells on every
fetch (`EDGARFinancials._fill_yahoo_per_share`: only empty cells; only when the
SEC net income agrees with Yahoo's within 10%; EPS x shares must match net income;
shares within 2x of the company's nearest stored Yahoo count). This script
applies it once to every company with such a row — re-reading its SEC data, as a
normal SEC fetch does (see `scripts/_edgar_refetch.py` for the backup and write).

Targets: companies with a Yahoo row that has net income but neither diluted EPS
nor diluted average shares (4,613 on 2026-12-13; 1,574 of them with 2026 rows).
Afterwards a full analysis run is needed.

Usage
-----
    python -m scripts.fill_yahoo_per_share_from_sec --dry-run   # fetch + count, no writes
    python -m scripts.fill_yahoo_per_share_from_sec
"""

from __future__ import annotations

import argparse

from config import settings
from core.database import Database
from scripts._edgar_refetch import refetch


def targets() -> list[str]:
    with Database(settings.FINANCIALS_DB) as db:
        rows = db.query("SELECT DISTINCT symbol FROM financials WHERE source = 'yfinance' "
                        "AND net_income IS NOT NULL AND diluted_average_shares IS NULL "
                        "AND diluted_eps IS NULL")
    return sorted(rows["symbol"])


def main() -> None:
    p = argparse.ArgumentParser(description="Fill Yahoo rows' empty EPS / shares from SEC filings")
    p.add_argument("--dry-run", action="store_true", help="fetch and count only; no writes")
    args = p.parse_args()
    print(refetch(targets(), "fill_yahoo_per_share_from_sec", args.dry_run))


if __name__ == "__main__":
    main()
