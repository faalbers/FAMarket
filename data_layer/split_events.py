"""
Split events, each marked a real split or a spin-off factor (fix list §32).

Yahoo's `splits` column in `ohlcv` holds every price-adjustment factor Yahoo
applied, and Yahoo books a spin-off's price adjustment there too: Becton Dickinson
1.272 (2026-02-10, Waters), Corteva 6.665 (2026-10-01), GE 1.281 (2023-01-04, GE
HealthCare). The share count does not move for those, so anyone restating share
counts or per-share values by `splits` multiplies by a factor that never happened.

The raw `splits` column is left as Yahoo sent it — Yahoo's `close` is already
adjusted by it. This module writes a small companion table in ohlcv.db:

    split_events: symbol, date, ratio, kind, basis, shares_move

* `kind`  — `split` (the share count moved by the ratio: splits, reverse splits,
            stock dividends) or `spinoff` (a price factor only).
* `basis` — what decided it: `ratio` (a standard ratio), `sec_shares` (SEC share
            counts filed before and after the event), `default` (neither).
* `shares_move` — SEC count after / before, when one was found.

The rule (`classify`):
  1. A standard ratio is a split: a whole number or 1/n, or a common fraction
     (3:2, 5:4, 4:3, 5:2, 5:3, 6:5, 7:4) or its inverse. 7,671 of 10,051 stored
     events are whole numbers; where SEC counts "disagree" with one, it is
     micro-cap noise (dilution, counts at the wrong scale), so the ratio wins.
     So is any ratio below 0.8: a spin-off lowers the earlier price, so its
     factor is above 1. (Of 23 such events with SEC evidence, 16 moved by the
     ratio; the other 7 were re-listings, merger reorganisations and dilution
     noise — none a spin-off.)
  2. Otherwise the SEC share counts decide when they are clear: the last count
     filed within `_WINDOW_DAYS` before the event vs the first filed within that
     after it (SEC counts are stored as first filed, so a real split shows as a
     jump). Moved by about the ratio -> split; about flat -> spin-off. Known
     cases sort right: GE, Danaher, 3M, Pfizer, Merck, IBM, Honeywell, RTX, AT&T
     -> spin-off; Astronics' 15% and Cass's 10% stock dividends -> split.
  3. No clear evidence: a stock-dividend-shaped ratio is a split — up to 1.25 in
     steps of 0.01 (Cass 1.10, Astronics 1.15), above that in steps of 0.1 (TSMC
     1.4, Gerdau and Cemig 1.3 bonus issues); any other ratio is a spin-off
     (DuPont 2.39, Liberty Global 1.91, Stellantis 1.52, Corteva 6.665).

Written for each symbol on every OHLCV fetch (`YFinanceOHLCV._write`, beside the
price flags), so a fresh SEC filing after the event is picked up at the next
fetch. Readers that restate share counts or per-share values use `load_real`.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from config import settings
from core.database import Database

TABLE = "split_events"
INDEX = "idx_split_events_symbol"
COLUMNS = ["symbol", "date", "ratio", "kind", "basis", "shares_move"]

_COMMON_FRACTIONS = (3 / 2, 5 / 4, 4 / 3, 5 / 2, 5 / 3, 6 / 5, 7 / 4)
_RATIO_TOL = 0.001          # relative tolerance for "is this ratio standard"
_WINDOW_DAYS = 200          # SEC filings this close to the event count as evidence
_DECISIVE = 0.5             # evidence must sit within half the ratio's log-size of an answer
_STOCK_DIV_MAX = 1.25       # round ratios up to this are read as stock dividends
_REVERSE_MIN = 0.8          # below this a factor can't be a spin-off (those are > 1)


def is_standard(ratio: float) -> bool:
    """A whole number, 1/n, or a common fraction (or its inverse)."""
    if not ratio or ratio <= 0 or not np.isfinite(ratio):
        return False
    for x in (ratio, 1 / ratio):
        n = round(x)
        if n >= 2 and abs(x - n) <= _RATIO_TOL * x:
            return True
        if any(abs(x - f) <= _RATIO_TOL * f for f in _COMMON_FRACTIONS):
            return True
    return False


def _is_stock_dividend_shaped(ratio: float) -> bool:
    """1.01-1.25 in steps of 0.01, or above 1.25 in steps of 0.1."""
    if ratio <= 1.0:
        return False
    if ratio <= _STOCK_DIV_MAX + 1e-9:
        return abs(ratio * 100 - round(ratio * 100)) < 0.05
    return abs(ratio * 10 - round(ratio * 10)) < 0.005


def _sec_move(counts: pd.DataFrame | None, date: pd.Timestamp) -> float:
    """SEC share count first filed after `date` / last filed before it, or NaN.

    `counts`: one symbol's EDGAR rows (filed_date, ordinary, basic), sorted by
    filed_date. Average counts are tried first, then period-end counts; the same
    column on both sides. Average counts come first because each filing reports
    them for its own period, so they sit on the basis of the row's `filed_date`;
    a period-end count can come from a later filing than the row's earliest fact
    (DuPont's 2018 year-end count is on the basis of its June 2019 reverse split).
    """
    if counts is None or counts.empty:
        return float("nan")
    win = pd.Timedelta(days=_WINDOW_DAYS)
    for col in ("basic", "ordinary"):
        y = counts[counts[col] > 0]
        pre = y[(y["filed_date"] < date) & (y["filed_date"] > date - win)]
        post = y[(y["filed_date"] > date) & (y["filed_date"] < date + win)]
        if len(pre) and len(post):
            return float(post[col].iloc[0] / pre[col].iloc[-1])
    return float("nan")


def classify(events: pd.DataFrame, sec_counts: pd.DataFrame | None = None) -> pd.DataFrame:
    """Mark each event. `events`: symbol, date, ratio. `sec_counts`: `sec_share_counts` output."""
    if events is None or events.empty:
        return pd.DataFrame(columns=COLUMNS)
    by_sym = ({s: g for s, g in sec_counts.groupby("symbol", sort=False)}
              if sec_counts is not None and not sec_counts.empty else {})
    rows = []
    for sym, date, ratio in events[["symbol", "date", "ratio"]].itertuples(index=False):
        ratio = float(ratio)
        move = _sec_move(by_sym.get(sym), pd.Timestamp(date))
        if is_standard(ratio) or ratio < _REVERSE_MIN:
            kind, basis = "split", "ratio"
        else:
            kind, basis = None, None
            if np.isfinite(move) and move > 0:
                lr, m = np.log(ratio), np.log(move)
                if abs(m - lr) < _DECISIVE * abs(lr):
                    kind, basis = "split", "sec_shares"
                elif abs(m) < _DECISIVE * abs(lr):
                    kind, basis = "spinoff", "sec_shares"
            if kind is None:
                kind = "split" if _is_stock_dividend_shaped(ratio) else "spinoff"
                basis = "default"
        rows.append((sym, str(date)[:10], ratio, kind, basis,
                     move if np.isfinite(move) else None))
    return pd.DataFrame(rows, columns=COLUMNS)


def sec_share_counts(symbols: list[str]) -> pd.DataFrame:
    """EDGAR share counts with their filing date, for these symbols (financials.db)."""
    cols = ["symbol", "filed_date", "ordinary", "basic"]
    if not symbols or not settings.FINANCIALS_DB.exists():
        return pd.DataFrame(columns=cols)
    parts = []
    with Database(settings.FINANCIALS_DB) as db:
        if not db.table_exists("financials") or "filed_date" not in db.columns("financials"):
            return pd.DataFrame(columns=cols)
        for i in range(0, len(symbols), 900):
            chunk = symbols[i:i + 900]
            parts.append(db.query(
                "SELECT symbol, filed_date, ordinary_shares_number AS ordinary, "
                "basic_average_shares AS basic FROM financials "
                f"WHERE source = 'edgar' AND filed_date IS NOT NULL "
                f"AND symbol IN ({', '.join('?' for _ in chunk)})", chunk))
    out = pd.concat(parts, ignore_index=True)
    out["filed_date"] = pd.to_datetime(out["filed_date"], errors="coerce")
    for c in ("ordinary", "basic"):
        out[c] = pd.to_numeric(out[c], errors="coerce")
    return out.dropna(subset=["filed_date"]).sort_values(["symbol", "filed_date"])


def events_from_rows(rows: pd.DataFrame) -> pd.DataFrame:
    """symbol, date, ratio for every split row of an ohlcv-shaped frame."""
    if rows is None or rows.empty or "splits" not in rows.columns:
        return pd.DataFrame(columns=["symbol", "date", "ratio"])
    s = pd.to_numeric(rows["splits"], errors="coerce")
    ev = rows.loc[s.notna() & (s > 0) & (s != 1), ["symbol", "date"]].copy()
    ev["ratio"] = s[ev.index]
    ev["date"] = ev["date"].astype(str).str[:10]
    return ev.reset_index(drop=True)


def ensure_index(db: Database) -> None:
    if db.table_exists(TABLE):
        db.execute(f'CREATE INDEX IF NOT EXISTS "{INDEX}" ON "{TABLE}" (symbol, date)')


def write_for(db: Database, rows: pd.DataFrame) -> pd.DataFrame:
    """Replace these symbols' events in `split_events` from their fetched rows."""
    syms = rows["symbol"].unique().tolist() if rows is not None and not rows.empty else []
    if not syms:
        return pd.DataFrame(columns=COLUMNS)
    ev = events_from_rows(rows)
    marked = classify(ev, sec_share_counts(ev["symbol"].unique().tolist()) if not ev.empty else None)
    if db.table_exists(TABLE):
        for i in range(0, len(syms), 900):
            chunk = syms[i:i + 900]
            db.execute(f'DELETE FROM "{TABLE}" WHERE symbol IN ({", ".join("?" for _ in chunk)})',
                       chunk)
    if not marked.empty:
        db.append(TABLE, marked)
        ensure_index(db)
    return marked


def load_real(db: Database, symbols: list[str] | None = None,
              where_sql: str = "", params: list | None = None) -> pd.DataFrame | None:
    """symbol, date, splits for REAL splits only (spin-off factors left out).

    Returns None when the table doesn't exist yet (a database never fetched since
    this module shipped) — the caller then falls back to the raw `splits` column.
    """
    if not db.table_exists(TABLE):
        return None
    sql = f'SELECT symbol, date, ratio AS splits FROM "{TABLE}" WHERE kind = \'split\''
    args: list = list(params or [])
    if symbols is not None:
        if not symbols:
            return pd.DataFrame(columns=["symbol", "date", "splits"])
        parts = []
        for i in range(0, len(symbols), 900):
            chunk = symbols[i:i + 900]
            parts.append(db.query(
                sql + f" AND symbol IN ({', '.join('?' for _ in chunk)}){where_sql} "
                "ORDER BY symbol, date", [*chunk, *args]))
        return pd.concat(parts, ignore_index=True)
    return db.query(sql + f"{where_sql} ORDER BY symbol, date", args)


# --- Yahoo statements left on the pre-split basis (fix list §30) ------------ #
_FIN_KEY = ["symbol", "period_end", "freq"]


def splits_by_symbol(symbols: list[str] | None = None) -> dict[str, list[tuple[pd.Timestamp, float]]]:
    """{symbol: [(ex-date, ratio), ...] ascending}, real splits only."""
    with Database(settings.OHLCV_DB) as db:
        ev = load_real(db, symbols=symbols)
    if ev is None or ev.empty:
        return {}
    ev = ev.assign(date=pd.to_datetime(ev["date"]))
    return {s: [(d, float(r)) for d, r in zip(g["date"], g["splits"])]
            for s, g in ev.sort_values("date").groupby("symbol", sort=False)}


def restate_financials(fin_db: Database, symbols: list[str] | None = None,
                       dry_run: bool = False) -> int:
    """Run `cleaning_rules.restate_yahoo_splits` over stored Yahoo rows; write changes.

    `symbols=None` = every symbol with a real split. Only the share and EPS
    columns of rows that change are written back. Returns the rows changed.
    """
    from data_layer.cleaning_rules import (SPLIT_NI_COLS, SPLIT_PER_SHARE_COLS,
                                           SPLIT_SHARE_COLS, restate_yahoo_splits)
    splits = splits_by_symbol(symbols)
    if not splits or not fin_db.table_exists("financials"):
        return 0
    have = set(fin_db.columns("financials"))
    cols = [c for c in (*SPLIT_SHARE_COLS, *SPLIT_PER_SHARE_COLS) if c in have]
    read = cols + [c for c in SPLIT_NI_COLS if c in have]    # net income: read only
    syms = sorted(splits)
    parts = []
    for i in range(0, len(syms), 900):
        chunk = syms[i:i + 900]
        parts.append(fin_db.query(
            f"SELECT symbol, period_end, freq, source, {', '.join(read)} FROM financials "
            f"WHERE source = 'yfinance' AND symbol IN ({', '.join('?' for _ in chunk)})", chunk))
    before = pd.concat(parts, ignore_index=True)
    after, _ = restate_yahoo_splits(before.copy(), splits)
    num_b = before[cols].apply(pd.to_numeric, errors="coerce")
    num_a = after[cols].apply(pd.to_numeric, errors="coerce")
    changed = ~((num_b == num_a) | (num_b.isna() & num_a.isna())).all(axis=1)
    if dry_run or not changed.any():
        return int(changed.sum())
    out = after.loc[changed, _FIN_KEY + cols]
    out = out.astype(object).where(out.notna(), None)
    fin_db.upsert("financials", out, key=_FIN_KEY)
    return len(out)
