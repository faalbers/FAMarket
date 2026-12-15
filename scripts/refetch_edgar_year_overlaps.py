"""
One-time re-fetch (fix list §33 / §34, 2026-12-14): re-read SEC data under the
new rules for

  * §34 — a fiscal-year change: one annual row per ~12 months
    (`edgar_fetcher._resolve_regular_years`), SEC years < 300 days from a Yahoo
    year dropped (`_drop_near_yahoo_years`);
  * §33 — the revenue bridge may fill from the older side when the tag turns
    into a sub-line on the newer side (Herc FY2018-20).

Targets:
  * every company with two annual rows < 300 days apart where at least one is an
    SEC row (332 on 2026-12-14);
  * every company with an SEC year that has net income but no revenue between
    revenue years (289 on 2026-12-14).

See `scripts/_edgar_refetch.py` for the backup and the write. Afterwards a full
analysis run is needed.

Usage
-----
    python -m scripts.refetch_edgar_year_overlaps --dry-run   # fetch + count, no writes
    python -m scripts.refetch_edgar_year_overlaps
"""

from __future__ import annotations

import argparse

from config import settings
from core.database import Database
from scripts._edgar_refetch import refetch

_OVERLAPS = """
SELECT DISTINCT x.symbol FROM financials x JOIN financials y
  ON y.symbol = x.symbol AND x.freq = 'annual' AND y.freq = 'annual'
 AND y.period_end > x.period_end AND julianday(y.period_end) - julianday(x.period_end) < 300
WHERE x.source = 'edgar' OR y.source = 'edgar'
"""

_REVENUE_GAPS = """
SELECT DISTINCT f.symbol FROM financials f
WHERE f.source = 'edgar' AND f.freq = 'annual' AND f.total_revenue IS NULL AND f.net_income IS NOT NULL
  AND EXISTS (SELECT 1 FROM financials a WHERE a.symbol = f.symbol AND a.freq = 'annual'
              AND a.total_revenue > 0 AND a.period_end < f.period_end)
  AND EXISTS (SELECT 1 FROM financials b WHERE b.symbol = f.symbol AND b.freq = 'annual'
              AND b.total_revenue > 0 AND b.period_end > f.period_end)
"""


def targets() -> list[str]:
    with Database(settings.FINANCIALS_DB) as db:
        syms = set(db.query(_OVERLAPS)["symbol"]) | set(db.query(_REVENUE_GAPS)["symbol"])
    return sorted(syms)


def main() -> None:
    p = argparse.ArgumentParser(description="Re-fetch SEC data for year overlaps and revenue gaps (§33/§34)")
    p.add_argument("--dry-run", action="store_true", help="fetch and count only; no writes")
    args = p.parse_args()
    print(refetch(targets(), "refetch_edgar_year_overlaps", args.dry_run))


if __name__ == "__main__":
    main()
