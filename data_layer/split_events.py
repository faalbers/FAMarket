"""
Split events, each marked a real split or a spin-off factor (fix list §32).

Yahoo's `splits` column in `ohlcv` holds every price-adjustment factor Yahoo
applied, and Yahoo books a spin-off's price adjustment there too: Becton Dickinson
1.272 (2026-02-10, Waters), Corteva 6.665 (2026-10-01), GE 1.281 (2023-01-04, GE
HealthCare). The share count does not move for those, so anyone restating share
counts or per-share values by `splits` multiplies by a factor that never happened.

The raw `splits` column is left as Yahoo sent it — Yahoo's `close` is already
adjusted by it. This module writes a small companion table in ohlcv.db:

    split_events: symbol, date, ratio, kind, basis, shares_move, cover_move, split_ratio

* `kind`  — `split` (the share count moved by the ratio: splits, reverse splits,
            stock dividends), `spinoff` (a price factor only) or `split+spinoff`
            (both on one day, fix list §36).
* `basis` — what decided it: `ratio` (a standard ratio), `sec_shares` (SEC
            statement share counts filed before and after the event),
            `sec_cover` (SEC cover-page counts, `sec_cover_shares`), `override`
            (`settings.SPLIT_EVENT_OVERRIDES`), `default` (none).
* `shares_move` — SEC statement count after / before, when one was found;
  `cover_move` — the same from cover-page counts dated around the event.
* `split_ratio` — the part of `ratio` that moved the share count: `ratio` for a
  split, 1 for a spin-off, 1/n for a split + spin-off. Readers restate share
  counts and per-share values with it (`load_real`); `ratio` stays as Yahoo sent it.

The rule (`classify`):
  0. A hand-set `split_ratio` (`settings.SPLIT_EVENT_OVERRIDES`) wins — a
     fallback for non-SEC filers. Then, for a non-standard factor, a split +
     spin-off on one day (fix list §36): the share count moved by 1-for-n
     (within 5%) and the factor x n — what is left for the spin-off — is
     1.1-10. Honeywell 2026 0.9535 = 1/2 x 1.907, ITT 2011 3.016 = 1/2 x 6.03,
     DuPont 2019 0.4725 = 1/3 x 1.42; 8 events in all (2026-12-15), the others
     Motorola 2011, Leidos 2013, Hilton 2017, Two Harbors 2017, Enovis 2022.
     Evidence: statement counts first; cover-page counts only when those are
     missing or undecided (Honeywell's recent quarters are Yahoo rows; SNFCA
     2012's statement counts show its 5% stock dividend beside a stray 0.51 on
     the covers). Leftovers of 1.02-1.1 are listed by `near_combined`, not stored.
  1. A standard ratio is a split: a whole number or 1/n, or a common fraction
     (3:2, 5:4, 4:3, 5:2, 5:3, 6:5, 7:4) or its inverse. 7,671 of 10,051 stored
     events are whole numbers; where SEC counts "disagree" with one, it is
     micro-cap noise (dilution, counts at the wrong scale), so the ratio wins.
     So is any ratio below 0.8: a spin-off lowers the earlier price, so its
     factor is above 1. (Of 23 such events with SEC evidence, 16 moved by the
     ratio; the other 7 were re-listings, merger reorganisations and dilution
     noise — none a spin-off.)
  2. Otherwise the SEC statement share counts decide when they are clear (cover
     counts are not used here): the last count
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
from data_layer import sec_cover_shares

TABLE = "split_events"
INDEX = "idx_split_events_symbol"
COLUMNS = ["symbol", "date", "ratio", "kind", "basis", "shares_move", "cover_move", "split_ratio"]

_COMMON_FRACTIONS = (3 / 2, 5 / 4, 4 / 3, 5 / 2, 5 / 3, 6 / 5, 7 / 4)
_RATIO_TOL = 0.001          # relative tolerance for "is this ratio standard"
_WINDOW_DAYS = 200          # SEC filings this close to the event count as evidence
_DECISIVE = 0.5             # evidence must sit within half the ratio's log-size of an answer
_STOCK_DIV_MAX = 1.25       # round ratios up to this are read as stock dividends
_REVERSE_MIN = 0.8          # below this a factor can't be a spin-off (those are > 1)
# Split + spin-off on one day (fix list §36): the count moved by 1/n ...
_COMBINED_TOL = float(np.log(1.05))   # ... within 5%
_COMBINED_RESID = (1.1, 10.0)         # ... and the factor / (1/n) left for the spin-off
_COMBINED_LIST_MIN = 1.02             # a leftover from here to 1.1 is listed, not stored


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


def _cover_move(cover: pd.DataFrame | None, date: pd.Timestamp) -> float:
    """SEC cover-page count dated first after `date` / last dated before it, or NaN.

    `cover`: one symbol's `sec_cover_shares.load` rows, sorted by `end` (the date
    each count is given for). A count dated on the event day itself is skipped:
    which side of the split it sits on is unknown."""
    if cover is None or cover.empty:
        return float("nan")
    win = pd.Timedelta(days=_WINDOW_DAYS)
    pre = cover[(cover["end"] < date) & (cover["end"] > date - win)]
    post = cover[(cover["end"] > date) & (cover["end"] < date + win)]
    if len(pre) and len(post):
        return float(post["shares"].iloc[0] / pre["shares"].iloc[-1])
    return float("nan")


def _sec_verdict(ratio: float, move: float) -> str | None:
    """'split' when a count moved by about the ratio, 'spinoff' when about flat,
    None when there is no count or it is neither (half the ratio's log-size)."""
    if not np.isfinite(move) or move <= 0:
        return None
    lr, lm = np.log(ratio), np.log(move)
    if abs(lm - lr) < _DECISIVE * abs(lr):
        return "split"
    if abs(lm) < _DECISIVE * abs(lr):
        return "spinoff"
    return None


def combined_part(ratio: float, move: float) -> tuple[int, float] | None:
    """(n, leftover) when a share-count `move` is a 1-for-n reverse split (within
    5%), n >= 2; leftover = `ratio` x n, the factor left for a spin-off. Else None."""
    if not np.isfinite(move) or move <= 0 or move >= 1:
        return None
    n = round(1 / move)
    if n < 2 or abs(np.log(move * n)) >= _COMBINED_TOL:
        return None
    return n, ratio * n


def _override(sym: str, date: str) -> float | None:
    v = settings.SPLIT_EVENT_OVERRIDES.get(f"{sym} {date}")
    return float(v) if v is not None else None


def classify(events: pd.DataFrame, sec_counts: pd.DataFrame | None = None,
             cover_counts: pd.DataFrame | None = None) -> pd.DataFrame:
    """Mark each event. `events`: symbol, date, ratio. `sec_counts`:
    `sec_share_counts` output; `cover_counts`: `sec_cover_shares.load` output."""
    if events is None or events.empty:
        return pd.DataFrame(columns=COLUMNS)
    by_sym = ({s: g for s, g in sec_counts.groupby("symbol", sort=False)}
              if sec_counts is not None and not sec_counts.empty else {})
    cover_by = ({s: g for s, g in cover_counts.groupby("symbol", sort=False)}
                if cover_counts is not None and not cover_counts.empty else {})
    rows = []
    for sym, date, ratio in events[["symbol", "date", "ratio"]].itertuples(index=False):
        ratio, day = float(ratio), str(date)[:10]
        ts = pd.Timestamp(day)
        move = _sec_move(by_sym.get(sym), ts)
        cmove = _cover_move(cover_by.get(sym), ts)
        split_ratio = None
        kind, basis = None, None
        forced = _override(sym, day)
        if forced is not None:
            split_ratio, basis = forced, "override"
            kind = ("spinoff" if abs(forced - 1) < 1e-9
                    else "split" if abs(forced - ratio) <= _RATIO_TOL * ratio
                    else "split+spinoff")
        elif not is_standard(ratio):
            # A reverse split and a spin-off on one day: Yahoo books one factor
            # (Honeywell 0.9535 = 1-for-2 x 1.907). Statement counts first; the
            # cover page only when they are missing or undecided (neither ~the
            # ratio nor ~flat) — SNFCA 2012's statement counts show its 5% stock
            # dividend, its cover counts a stray 0.51 (fix list §36).
            tries = [(move, "sec_shares")]
            if _sec_verdict(ratio, move) is None:
                tries.append((cmove, "sec_cover"))
            for m, b in tries:
                part = combined_part(ratio, m)
                if part and _COMBINED_RESID[0] <= part[1] <= _COMBINED_RESID[1]:
                    kind, basis, split_ratio = "split+spinoff", b, 1.0 / part[0]
                    break
        if kind is None and (is_standard(ratio) or ratio < _REVERSE_MIN):
            kind, basis = "split", "ratio"
        if kind is None:
            # Statement counts only: cover counts decide combined events, not this.
            kind = _sec_verdict(ratio, move)
            basis = "sec_shares" if kind else None
        if kind is None:
            kind = "split" if _is_stock_dividend_shaped(ratio) else "spinoff"
            basis = "default"
        if split_ratio is None:
            split_ratio = ratio if kind == "split" else 1.0
        rows.append((sym, day, ratio, kind, basis,
                     move if np.isfinite(move) else None,
                     cmove if np.isfinite(cmove) else None, split_ratio))
    return pd.DataFrame(rows, columns=COLUMNS)


def near_combined(marked: pd.DataFrame) -> pd.DataFrame:
    """Events not stored as combined whose count moved 1-for-n with a leftover of
    1.02-1.1 — a reverse split with a small spin-off would sit here (listed for
    review, fix list §36 amendment)."""
    out = []
    for r in marked.itertuples(index=False):
        if r.kind == "split+spinoff" or is_standard(r.ratio):
            continue
        sm = float(pd.to_numeric(r.shares_move, errors="coerce"))
        tries = [(r.shares_move, "sec_shares")]
        if _sec_verdict(float(r.ratio), sm) is None:     # as in classify
            tries.append((r.cover_move, "sec_cover"))
        for raw, b in tries:
            m = pd.to_numeric(raw, errors="coerce")
            part = combined_part(float(r.ratio), float(m)) if pd.notna(m) else None
            if part and _COMBINED_LIST_MIN <= part[1] < _COMBINED_RESID[0]:
                out.append((r.symbol, r.date, r.ratio, r.kind, r.basis, b, float(m), part[0], part[1]))
                break
    return pd.DataFrame(out, columns=["symbol", "date", "ratio", "kind", "basis", "evidence",
                                      "move", "n", "leftover"])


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
    ev_syms = ev["symbol"].unique().tolist() if not ev.empty else []
    marked = classify(ev, sec_share_counts(ev_syms) if ev_syms else None,
                      sec_cover_shares.load(ev_syms) if ev_syms else None)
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
    """symbol, date, splits for the share-count part of each event: `split_ratio`
    of real splits and of split + spin-off events (spin-off factors left out).

    Returns None when the table doesn't exist yet (a database never fetched since
    this module shipped) — the caller then falls back to the raw `splits` column.
    A table from before `split_ratio` (fix list §36) gives `ratio` of real splits.
    """
    if not db.table_exists(TABLE):
        return None
    if "split_ratio" in db.columns(TABLE):
        # COALESCE: rows written before the column existed hold real splits only
        sql = (f'SELECT symbol, date, COALESCE(split_ratio, ratio) AS splits FROM "{TABLE}" '
               "WHERE kind IN ('split', 'split+spinoff')")
    else:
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
