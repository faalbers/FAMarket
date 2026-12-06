"""One-time re-fetch: Yahoo financials of companies fetched during the 2026-12-06 outage.

From 00:38 to ~01:25 on 2026-12-06 Yahoo served income statements without the
share-count and EPS lines. Stored values were refilled
(`scripts/fix_yahoo_blanked_lines.py`), but periods first fetched in that window
have no earlier value: 1,239 new rows in 686 companies have net income but no
diluted shares or EPS. Those companies are stamped as fetched, so the 5-day lock
and the due-date gate would leave them until next quarter — this re-fetches them
with both gates off (this process only).

Targets: companies last fetched in the outage window with a row that is new since
the pre-fetch backup and has net income but neither diluted shares nor EPS.
Before fetching, a probe checks Yahoo serves the share lines again (MSFT, AAPL);
if not, it stops. A re-fetch during the outage can't harm stored values any more
(`YFinanceFinancials._keep_stored_values`), it just wouldn't fill anything.

    python -m scripts.refetch_yahoo_outage --dry-run   # targets + probe only
    python -m scripts.refetch_yahoo_outage             # backup, then re-fetch
"""

from __future__ import annotations

import argparse
import sqlite3

import pandas as pd

from config import settings
from core.backup import fix_backup
from core.database import Database
from core.net import configure_tls

PRE_FETCH = settings.BACKUP_DIR / "financials_2026-12-05_12-07-00.db"
WINDOW = ("2026-12-06 00:30", "2026-12-06 01:30")   # US/Pacific, last_fetched
KEY = ["symbol", "period_end", "freq"]


def _ro(path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)


def targets() -> list[str]:
    sel = ("SELECT symbol, period_end, freq, diluted_average_shares d, diluted_eps e, net_income ni "
           "FROM financials WHERE source = 'yfinance'")
    now = pd.read_sql(sel, _ro(settings.FINANCIALS_DB))
    before = pd.read_sql("SELECT symbol, period_end, freq FROM financials WHERE source = 'yfinance'",
                         _ro(PRE_FETCH))
    new = now.merge(before, on=KEY, how="left", indicator=True).query("_merge == 'left_only'")
    gap = new[new["d"].isna() & new["e"].isna() & new["ni"].notna()]
    fs = pd.read_sql("SELECT symbol, last_fetched FROM fetch_status WHERE fetcher_name = 'yfinance_financials'",
                     _ro(settings.SYMBOLS_DB))
    t = pd.to_datetime(fs["last_fetched"], errors="coerce", utc=True).dt.tz_convert("US/Pacific")
    t = t.dt.tz_localize(None)
    in_window = set(fs.loc[(t >= WINDOW[0]) & (t < WINDOW[1]), "symbol"])
    return sorted(set(gap["symbol"]) & in_window)


def yahoo_serves_shares() -> bool:
    import yfinance as yf
    for s in ("MSFT", "AAPL"):
        idx = yf.Ticker(s).income_stmt.index
        if not any("Diluted Average Shares" in str(r) for r in idx):
            print(f"Probe: Yahoo still serves {s}'s income statement without share lines")
            return False
    print("Probe: share lines are back")
    return True


def main() -> None:
    p = argparse.ArgumentParser(description="Re-fetch Yahoo financials fetched during the 2026-12-06 outage")
    p.add_argument("--dry-run", action="store_true", help="list the targets and probe Yahoo; no fetch")
    args = p.parse_args()
    syms = targets()
    print(f"{len(syms)} companies to re-fetch: {', '.join(syms[:20])}{' …' if len(syms) > 20 else ''}")
    if not syms:
        return
    configure_tls()
    if not yahoo_serves_shares() or args.dry_run:
        return
    from data_layer import orchestrator
    from data_layer.fetchers.yfinance_fetcher import YFinanceFinancials
    print(f"Backup: {fix_backup([settings.FINANCIALS_DB], 'refetch_yahoo_outage')}")
    settings.FETCH_ABANDONMENT_ENABLED = False      # due-date gate off, this process only
    with Database(settings.SYMBOLS_DB) as s:
        uni = orchestrator.load_fetch_universe(s)
        print(YFinanceFinancials().run(uni[uni["symbol"].isin(syms)], s, respect_lock=False))
    left = targets()
    print(f"Still without shares/EPS afterwards: {len(left)} companies")


if __name__ == "__main__":
    main()
