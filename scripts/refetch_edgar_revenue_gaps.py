"""
One-time re-fetch (fix list §26): re-read SEC data for companies with SEC periods
that have net income but no revenue, under the new revenue rules:

  * bridge fill (`edgar_fetcher._bridge_revenue`): a gap may be filled by another
    tag — a listed one the same-year test dropped, or a fallback such as
    `SalesRevenueGoodsNet` / `RegulatedAndUnregulatedOperatingRevenue` — when it
    agrees with the kept revenue (or Yahoo's) on both sides of the gap;
  * the seam test no longer blanks a tag that agrees with Yahoo in a year both
    have (a real collapse and recovery: Carnival, Royal Caribbean, TAL).

Targets: every company with a stored SEC row that has net income but no revenue
(3,304 on 2026-12-06; many are banks with no revenue line, which stay empty).
See `scripts/_edgar_refetch.py` for the backup and the write. Afterwards a full
analysis run is needed.

Usage
-----
    python -m scripts.refetch_edgar_revenue_gaps --dry-run   # fetch + count, no writes
    python -m scripts.refetch_edgar_revenue_gaps
"""

from __future__ import annotations

import argparse

from config import settings
from core.database import Database
from scripts._edgar_refetch import refetch


def targets() -> list[str]:
    with Database(settings.FINANCIALS_DB) as db:
        rows = db.query("SELECT DISTINCT symbol FROM financials WHERE source = 'edgar' "
                        "AND total_revenue IS NULL AND net_income IS NOT NULL")
    return sorted(rows["symbol"])


def main() -> None:
    p = argparse.ArgumentParser(description="Re-fetch SEC data for companies with revenue gaps (§26)")
    p.add_argument("--dry-run", action="store_true", help="fetch and count only; no writes")
    p.add_argument("--symbols-file", help="re-fetch only these symbols (one per line) — "
                   "used 2026-12-06 to re-apply the fixed bridge to the 302 companies it had filled")
    args = p.parse_args()
    syms = targets()
    if args.symbols_file:
        with open(args.symbols_file, encoding="utf-8") as f:
            syms = sorted({s.strip() for s in f if s.strip()})
    print(refetch(syms, "refetch_edgar_revenue_gaps", args.dry_run))


if __name__ == "__main__":
    main()
