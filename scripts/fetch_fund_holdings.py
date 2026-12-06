"""One-time fetch: top holdings of the industry-benchmark candidate ETFs (fix list §31).

From now on every quotes fetch stores each ETF's top holdings
(`YFinanceQuotes._write` -> `data_layer/fund_holdings.write`), from the fund
request it already makes. This fills the table once for the ETFs
`analysis_layer/industry_rs` can pick, so the benchmark map can use holdings
before the next quotes fetch. One Yahoo request per ETF, paced at ~1 a second.

The table is new, so nothing existing is changed and no backup is taken.

    python -m scripts.fetch_fund_holdings --dry-run   # list the candidates only
    python -m scripts.fetch_fund_holdings
"""

from __future__ import annotations

import argparse
import time

from analysis_layer import industry_rs
from config import settings
from core.database import Database
from core.net import configure_tls
from data_layer import fund_holdings

PAUSE_S = 1.0


def candidates() -> list[str]:
    with Database(settings.ANALYSIS_DB) as db:
        a = db.query("SELECT symbol, security_type FROM analysis")
    with Database(settings.QUOTES_DB) as db:
        q = db.query("SELECT * FROM quotes WHERE quoteType = 'ETF'").set_index("symbol")
    return sorted(industry_rs._candidates(a, q))


def main() -> None:
    p = argparse.ArgumentParser(description="One-time fetch of candidate ETFs' top holdings")
    p.add_argument("--dry-run", action="store_true", help="list the candidates only")
    args = p.parse_args()
    syms = candidates()
    print(f"{len(syms)} candidate ETFs")
    if args.dry_run:
        return
    configure_tls()
    import yfinance as yf
    frames, none = [], []
    for i, s in enumerate(syms, 1):
        h = fund_holdings.from_ticker(s, yf.Ticker(s))
        (frames.append(h) if h is not None else none.append(s))
        if i % 50 == 0:
            print(f"  {i}/{len(syms)}", flush=True)
        time.sleep(PAUSE_S)
    with Database(settings.QUOTES_DB) as db:
        n = fund_holdings.write(db, frames)
    print(f"{n} holdings for {len(frames)} ETFs written; none from Yahoo for {len(none)}: {', '.join(none[:30])}")


if __name__ == "__main__":
    main()
