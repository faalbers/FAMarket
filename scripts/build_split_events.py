"""One-time build of ohlcv.db's `split_events` table from the stored rows (fix list §32).

From then on every OHLCV fetch keeps it current per symbol
(`YFinanceOHLCV._write` -> `data_layer/split_events.write_for`). Run this once so
symbols not fetched since the table shipped have their events too.

The table is new and derived from stored data, so nothing existing is changed and
no backup is taken. Without `--write` it prints the classification only.

    python -m scripts.build_split_events            # dry run: counts + examples
    python -m scripts.build_split_events --write    # replace the table
"""

from __future__ import annotations

import argparse
import time

import pandas as pd

from config import settings
from core.database import Database
from data_layer import split_events


def build() -> pd.DataFrame:
    with Database(settings.OHLCV_DB) as db:
        rows = db.query("SELECT symbol, date, splits FROM ohlcv WHERE splits != 0 AND splits != 1")
    ev = split_events.events_from_rows(rows)
    return split_events.classify(ev, split_events.sec_share_counts(ev["symbol"].unique().tolist()))


def main() -> None:
    p = argparse.ArgumentParser(description="One-time build of ohlcv.db's split_events table")
    p.add_argument("--write", action="store_true", help="replace the split_events table")
    args = p.parse_args()
    t = time.perf_counter()
    marked = build()
    print(f"{len(marked)} events in {time.perf_counter() - t:.0f}s")
    print(pd.crosstab(marked["kind"], marked["basis"], margins=True))
    if args.write:
        with Database(settings.OHLCV_DB) as db:
            db.replace(split_events.TABLE, marked)
            split_events.ensure_index(db)
        print(f"Wrote {len(marked)} rows to {split_events.TABLE}")


if __name__ == "__main__":
    main()
