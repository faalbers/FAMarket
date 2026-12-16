"""
SEC cover-page share counts (fix list §36, 2026-12-15).

Every 10-Q / 10-K cover states the shares outstanding at a recent date
(`dei:EntityCommonStockSharesOutstanding`). The SEC company-facts response the
EDGAR fetcher already reads carries it under `facts.dei`, so storing it costs no
extra request. It is the share-count evidence `data_layer/split_events.py` uses
when the statement rows around an event are Yahoo's (no SEC statement counts to
compare): Honeywell 633,653,119 on its Q1 2026 cover, 316,940,010 on Q2 — the
1-for-2 reverse split inside its 2026-06-29 spin-off factor.

    financials.db  sec_cover_shares: symbol, end, shares, filed, form, accn

* `end`    — the date the count is given for (usually weeks after the period end).
* `shares` — the count; one value per `end` (an amendment repeating a count is
             dropped: the first filed is kept).
* Only non-dimensional facts are in company facts: a company that tags each
  share class separately has none here.

Written for each company on every EDGAR fetch (`EdgarFinancials._write`); filled
once for the stored history by `scripts/fetch_sec_cover_shares.py`.
"""

from __future__ import annotations

import pandas as pd

from config import settings
from core.database import Database

TABLE = "sec_cover_shares"
COLUMNS = ["symbol", "end", "shares", "filed", "form", "accn"]
CONCEPT = "EntityCommonStockSharesOutstanding"


def from_points(symbol: str, points: list[dict] | None) -> pd.DataFrame:
    """Rows from the `units.shares` list of the dei concept (company facts or
    company concept: the same point shape)."""
    if not points:
        return pd.DataFrame(columns=COLUMNS)
    df = pd.DataFrame(points)
    if "end" not in df.columns or "val" not in df.columns:
        return pd.DataFrame(columns=COLUMNS)
    df = df.assign(symbol=symbol, shares=pd.to_numeric(df["val"], errors="coerce"))
    for c in ("filed", "form", "accn"):
        if c not in df.columns:
            df[c] = None
    df = df[df["shares"] > 0].dropna(subset=["end"])
    df = df.sort_values(["end", "filed"]).drop_duplicates("end", keep="first")
    return df[COLUMNS].reset_index(drop=True)


def from_facts(symbol: str, facts: dict) -> pd.DataFrame:
    """Rows from a whole company-facts `facts` dict (dei + us-gaap + ...)."""
    pts = (facts.get("dei", {}).get(CONCEPT, {}).get("units", {}).get("shares"))
    return from_points(symbol, pts)


def write(db: Database, frames: list[pd.DataFrame]) -> int:
    """Replace each company's stored rows with these (financials.db)."""
    frames = [f for f in frames if f is not None and not f.empty]
    if not frames:
        return 0
    df = pd.concat(frames, ignore_index=True)
    return db.replace_by(TABLE, df, key="symbol")


def load(symbols: list[str]) -> pd.DataFrame:
    """symbol, end (Timestamp), shares for these symbols, sorted; empty if none."""
    cols = ["symbol", "end", "shares"]
    if not symbols or not settings.FINANCIALS_DB.exists():
        return pd.DataFrame(columns=cols)
    parts = []
    with Database(settings.FINANCIALS_DB) as db:
        if not db.table_exists(TABLE):
            return pd.DataFrame(columns=cols)
        for i in range(0, len(symbols), 900):
            chunk = symbols[i:i + 900]
            parts.append(db.query(
                f'SELECT symbol, "end", shares FROM "{TABLE}" '
                f"WHERE symbol IN ({', '.join('?' for _ in chunk)})", chunk))
    out = pd.concat(parts, ignore_index=True)
    out["end"] = pd.to_datetime(out["end"], errors="coerce")
    out["shares"] = pd.to_numeric(out["shares"], errors="coerce")
    return out.dropna().sort_values(["symbol", "end"]).reset_index(drop=True)
