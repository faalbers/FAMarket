"""One-time pass: put stored Yahoo share counts and EPS on today's split basis (fix list §30).

Yahoo sometimes keeps serving statements on the pre-split basis long after a
split (Monster 2:1 on 2026-08-11: FY2025 984M diluted shares beside a Q3 2026
quarter at 1,980M). From now on every Yahoo financials write restates the
fetched symbols (`YFinanceFinancials._write` ->
`data_layer/split_events.restate_financials`); this pass fixes the rows already
stored. Rule: `data_layer/cleaning_rules.restate_yahoo_splits`. EDGAR rows are
never changed. A second run changes nothing.

    python -m scripts.restate_yahoo_splits            # dry run: rows that would change
    python -m scripts.restate_yahoo_splits --write    # backup financials.db, then write
"""

from __future__ import annotations

import argparse
import time

from config import settings
from core.backup import fix_backup
from core.database import Database
from data_layer import split_events


def main() -> None:
    p = argparse.ArgumentParser(description="Restate stored Yahoo share counts / EPS for later splits")
    p.add_argument("--write", action="store_true", help="back up financials.db, then write the changes")
    args = p.parse_args()
    t = time.perf_counter()
    if args.write:
        print(f"Backup: {fix_backup([settings.FINANCIALS_DB], 'restate_yahoo_splits')}")
    with Database(settings.FINANCIALS_DB) as db:
        n = split_events.restate_financials(db, dry_run=not args.write)
    verb = "restated" if args.write else "would be restated (dry run)"
    print(f"{n} Yahoo rows {verb} in {time.perf_counter() - t:.0f}s")


if __name__ == "__main__":
    main()
