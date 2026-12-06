"""ETF top holdings — `fund_holdings` table in quotes.db (fix list §31, 2026-12-06).

Yahoo's fund request (the one `YFinanceQuotes` already makes for every fund, for
`funds_data.fund_overview`) also carries the fund's top-10 holdings, so storing
them costs no extra request. Used by `analysis_layer/industry_rs.build_map`: an
ETF can be an industry's benchmark only when its top holdings are mostly that
industry's companies.

One row per (fund, holding): `symbol` (the fund), `rank` (1 = largest), `holding`
(Yahoo's ticker), `name`, `weight` (fraction of the fund), `fetched_at`. Each
quotes fetch replaces a fund's rows; a fund whose holdings request fails keeps its
stored rows. ETFs only — mutual funds are not used as benchmarks.

Known limits: only the top 10 (an equal-weight fund's top 10 are ~12% of it: KRE);
a holding outside the US carries Yahoo's exchange suffix (7203.T).
"""
from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd

from core.database import Database

TABLE = "fund_holdings"
INDEX = "idx_fund_holdings_symbol"


def from_ticker(symbol: str, ticker) -> pd.DataFrame | None:
    """The fund's top holdings as rows, or None when Yahoo has none (best-effort:
    any error -> None, the stored rows stay)."""
    try:
        th = ticker.funds_data.top_holdings
    except Exception:
        return None
    if not isinstance(th, pd.DataFrame) or th.empty or "Holding Percent" not in th.columns:
        return None
    w = pd.to_numeric(th["Holding Percent"], errors="coerce")
    out = pd.DataFrame({
        "symbol": symbol,
        "holding": [str(s).strip().upper() for s in th.index],
        "name": th["Name"].astype(str).tolist() if "Name" in th.columns else None,
        "weight": w.to_numpy(),
    })
    out = out[out["holding"].ne("") & out["weight"].notna()].reset_index(drop=True)
    if out.empty:
        return None
    out.insert(1, "rank", range(1, len(out) + 1))
    out["fetched_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return out


def write(db: Database, frames: list[pd.DataFrame]) -> int:
    """Replace the given funds' rows; returns rows written."""
    frames = [f for f in frames if f is not None and not f.empty]
    if not frames:
        return 0
    rows = pd.concat(frames, ignore_index=True)
    db.replace_by(TABLE, rows, key="symbol")
    db.execute(f'CREATE INDEX IF NOT EXISTS "{INDEX}" ON "{TABLE}" (symbol)')
    return len(rows)


def load(db: Database, funds: list[str] | None = None) -> pd.DataFrame:
    """Stored holdings (all, or of `funds`); empty frame when the table is missing."""
    cols = ["symbol", "rank", "holding", "name", "weight"]
    if not db.table_exists(TABLE):
        return pd.DataFrame(columns=cols)
    if funds is None:
        return db.query(f'SELECT {", ".join(cols)} FROM "{TABLE}"')
    parts = [db.query(f'SELECT {", ".join(cols)} FROM "{TABLE}" WHERE symbol IN '
                      f'({", ".join("?" for _ in funds[i:i + 900])})', funds[i:i + 900])
             for i in range(0, len(funds), 900)]
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=cols)
