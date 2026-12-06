"""One-time repair: refill Yahoo financials cells a fetch blanked (2026-12-06).

During the 2026-12-06 fetch (00:38-01:25) Yahoo served income statements without
the share-count and EPS lines, and the upsert wrote those NULLs over the stored
values (5,624 diluted counts, 1,067 companies). The write now keeps stored values
(`YFinanceFinancials._keep_stored_values`); this refills the cells already lost.

A cell is refilled when it is NULL now and the pre-fetch backup holds a value for
the same Yahoo row (symbol, period_end, freq; source 'yfinance' in both). Nothing
else changes. Then the §30 split restatement runs over the refilled companies.

    python -m scripts.fix_yahoo_blanked_lines                 # dry run: counts
    python -m scripts.fix_yahoo_blanked_lines --write         # backup, then write
"""

from __future__ import annotations

import argparse
import sqlite3
import time
from pathlib import Path

import numpy as np
import pandas as pd

from config import settings
from core.backup import fix_backup
from core.database import Database
from data_layer import split_events

KEY = ["symbol", "period_end", "freq"]
PRE_FETCH = settings.BACKUP_DIR / "financials_2026-12-05_12-07-00.db"


def _yahoo_rows(path: Path) -> pd.DataFrame:
    con = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)
    try:
        return pd.read_sql("SELECT * FROM financials WHERE source = 'yfinance'", con)
    finally:
        con.close()


def refills(before: pd.DataFrame, now: pd.DataFrame) -> tuple[pd.DataFrame, pd.Series]:
    """(rows of `now` with the lost cells refilled, cells refilled per column)."""
    cols = [c for c in now.columns if c in before.columns and c not in KEY + ["source"]]
    m = now.merge(before[KEY + cols], on=KEY, how="inner", suffixes=("", "__b"))
    lost = pd.DataFrame({c: m[c].isna() & m[c + "__b"].notna() for c in cols})
    per_col = lost.sum()
    rows = lost.any(axis=1)
    out = m.loc[rows, KEY + cols].copy()
    for c in cols:
        g = lost.loc[rows, c]
        if g.any():
            out[c] = out[c].where(~g, m.loc[rows, c + "__b"])
    out = out.astype(object).where(out.notna(), None)
    out = out.map(lambda v: v.item() if isinstance(v, np.generic) else v)
    return out, per_col[per_col > 0]


def main() -> None:
    p = argparse.ArgumentParser(description="Refill Yahoo financials cells a fetch blanked")
    p.add_argument("--write", action="store_true", help="back up financials.db, then write")
    args = p.parse_args()
    t = time.perf_counter()
    out, per_col = refills(_yahoo_rows(PRE_FETCH), _yahoo_rows(settings.FINANCIALS_DB))
    print(f"{int(per_col.sum())} cells in {len(out)} rows, {out['symbol'].nunique()} companies")
    print(per_col.sort_values(ascending=False).head(15).to_string())
    if not args.write:
        print("dry run — nothing written")
        return
    print(f"Backup: {fix_backup([settings.FINANCIALS_DB], 'fix_yahoo_blanked_lines')}")
    with Database(settings.FINANCIALS_DB) as db:
        db.upsert("financials", out, key=KEY)
        n = split_events.restate_financials(db, symbols=sorted(out["symbol"].unique()))
    print(f"Written in {time.perf_counter() - t:.0f}s; split restatement after: {n} rows")


if __name__ == "__main__":
    main()
