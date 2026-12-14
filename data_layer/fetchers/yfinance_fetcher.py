"""
yfinance fetchers (Topic 3.1) — primary source for quotes, OHLCV (+dividends),
and (next) financials.

Decisions realized here:
  * history() returns the Dividends column alongside OHLCV — dividend history comes
    for free in the same call, no separate dividend API.
  * Every scalar field from yfinance `info` is stored as its own column; the schema
    grows dynamically via the Database wrapper. Non-scalar fields (lists/dicts like
    companyOfficers) are dropped during sanitize.
  * quoteType is captured so the symbol layer can resolve security_type for
    EDGAR-sourced symbols that came in without a type.
  * All prices stored unadjusted AND adjusted; analysis uses adj_close.

Sanitize (Topic 9.4) is two-level:
  * field-level fix  — inf/NaN -> None, "N/A"/""/"None" strings -> None
  * record-level reject — no usable price -> skip the whole symbol (return None)

OHLCV write mode (revised 2026-08-15): FULL per-symbol replace over a fixed
settings.OHLCV_HISTORY_YEARS window — `db.replace_by(key="symbol")`, not upsert.

This replaced upsert-on-(symbol, date), which looked equivalent but was not.
Yahoo retro-adjusts the whole price series: a split rescales `close` AND
`adj_close` for every earlier bar, a dividend rescales `adj_close`. Because the
old fetch asked for a window relative to TODAY, that window slid forward a day
per day and rows falling out the back were never rewritten again — frozen at
whatever adjustment basis was in force when a fetch last reached them. The store
ended up holding two different bases with a ragged, per-symbol seam between them
(measured 2026-08-15: ~912k stranded rows, and e.g. MLI showed a clean 0.506
step in its 2016 closes matching its 2026 2:1 split).

Deleting the symbol's rows before writing makes the stored series exactly what
Yahoo last returned — one basis, no stranded tail, and self-repairing on the next
fetch. The cost is that a silently TRUNCATED Yahoo response would now destroy
good history, so `_check_coverage` is a gate on the destructive path, not just a
flag: a symbol returning under settings.OHLCV_VALIDITY_MIN_COVERAGE_PCT of the
bars it ALREADY has stored falls back to upsert and keeps what is stored (see
`_write`). The flag also records WHY (fetch_status.COVERAGE_*), because a Yahoo
record whose firstTradeDate has been reset past our stored history is gone at
source — refetching it forever is waste, unlike genuine truncation.

PHASE 2 OPTIMIZATION (decided, deferred): OHLCV stays a per-symbol loop in Phase 1
so it shares the one rate-limit / retry / fetch_status model in base.py. yfinance's
yf.download() is just a threaded loop over Ticker().history() (no Yahoo-side batch
endpoint), so its internal threads bypass our @limits throttle entirely and risk
429/IP-block. Switching OHLCV to chunked yf.download (capped threads, per-chunk
pacing, reshape-to-long) belongs in Phase 2 alongside the multiprocessing work —
same controlled-concurrency problem.
"""

from __future__ import annotations

import math
import re
import warnings
from datetime import datetime, timezone
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

from config import settings, type_map
from core.database import Database
from core.market_calendar import last_completed_session
from data_layer import fetch_status, fund_holdings, price_checks, split_events, staleness
from data_layer.cleaning_rules import (
    clean_estimates,
    clean_financials,
    clean_quotes,
    drop_empty_periods,
)
from data_layer.fetchers.base import BaseFetcher

if TYPE_CHECKING:
    from core.database import Database


def _is_scalar(v) -> bool:
    return v is None or isinstance(v, (int, float, str, bool))


def _clean_value(v):
    """Field-level sanitize: normalize bad values to None."""
    if isinstance(v, float) and (math.isinf(v) or math.isnan(v)):
        return None
    if isinstance(v, str):
        s = v.strip()
        if s in ("", "N/A", "n/a", "None", "nan", "NaN", "-"):
            return None
        return s
    return v


# --------------------------------------------------------------------------- #
# Quotes
# --------------------------------------------------------------------------- #
def sanitize_quote(symbol: str, info: dict) -> dict | None:
    """Sanitize a yfinance info dict into one quote row, or None to reject."""
    if not info:
        return None
    price = (
        info.get("currentPrice")
        or info.get("regularMarketPrice")
        or info.get("previousClose")
    )
    if not price:  # record-level reject: no usable price
        return None

    row = {k: _clean_value(v) for k, v in info.items() if _is_scalar(v)}
    row["symbol"] = symbol
    row["quote_type"] = info.get("quoteType")
    row["security_type_yf"] = type_map.normalize_type(info.get("quoteType"))
    row["fetched_at"] = datetime.now(timezone.utc).isoformat()
    return row


class YFinanceQuotes(BaseFetcher):
    name = "yfinance_quotes"
    api = "yfinance"
    applies_to = ()  # all security types get a quote
    target_db = "QUOTES_DB"
    table = "quotes"
    write_mode = "upsert"
    upsert_key = "symbol"

    def __init__(self, batch_size: int | None = None) -> None:
        super().__init__(batch_size)
        self._holdings: dict[str, pd.DataFrame] = {}   # ETF -> top holdings, until _write

    def fetch_one(self, symbol: str) -> pd.DataFrame | None:
        import yfinance as yf

        ticker = yf.Ticker(symbol)
        info = ticker.info or {}
        row = sanitize_quote(symbol, info)
        if row is None:
            return None
        df = _enrich_quote(symbol, pd.DataFrame([row]), info, ticker)
        if (info.get("quoteType") or "").upper() == "ETF":
            # same cached fund request as fund_overview: no extra Yahoo hit (§31)
            h = fund_holdings.from_ticker(symbol, ticker)
            if h is not None:
                self._holdings[symbol] = h
        return clean_quotes(df)[0]

    def _write(self, db: Database, rows: pd.DataFrame) -> None:
        """Upsert the quotes, then replace the batch's ETFs' top holdings."""
        super()._write(db, rows)
        if not rows.empty and self._holdings:
            fund_holdings.write(db, [self._holdings.pop(s) for s in rows["symbol"].unique()
                                     if s in self._holdings])


# yfinance quoteTypes that expose a `funds_data` block (ETFs and mutual funds).
_FUND_QUOTE_TYPES = {"ETF", "MUTUALFUND"}


def _enrich_quote(symbol: str, df: pd.DataFrame, info: dict, ticker) -> pd.DataFrame:
    """Conditional enrichment by security type (Topic 9.4, ROADMAP 9.4).

    Funds (ETF + mutual fund) carry metadata beyond the plain `info` dict:
      * scalar overview fields that already live on `info` (totalAssets, navPrice…)
      * `funds_data.fund_overview` — category / family / legal type — flattened to
        one `fund_<key>` column each (no JSON blobs, per the one-field-one-column
        convention). NULL for every non-fund symbol.

    Best-effort by design: a funds_data failure never rejects the already-valid
    quote — it's retried on the next weekly run.
    """
    qtype = (info.get("quoteType") or "").upper()
    if qtype not in _FUND_QUOTE_TYPES:
        return df

    # Overview scalars carried on `info` (now applied to mutual funds too, not just ETFs).
    for col in ("totalAssets", "navPrice", "fundFamily", "category"):
        if col in info:
            df.loc[:, col] = _clean_value(info.get(col))

    # funds_data.fund_overview — a small flat dict; one sanitized column per key.
    for key, value in _fund_overview(ticker).items():
        df.loc[:, f"fund_{key}"] = _clean_value(value)
    return df


def _fund_overview(ticker) -> dict:
    """`ticker.funds_data.fund_overview` as a flat scalar dict, or {} on any failure.

    A second Yahoo request beyond `.info`, so it's issued only for fund quote types.
    Swallows all exceptions (missing funds_data attr, no data, or a transient Yahoo
    error) so enrichment degrades gracefully without failing the whole quote.
    """
    try:
        overview = ticker.funds_data.fund_overview
    except Exception:
        return {}
    if not isinstance(overview, dict):
        return {}
    return {k: v for k, v in overview.items() if _is_scalar(v)}


# --------------------------------------------------------------------------- #
# OHLCV (+ dividends)
# --------------------------------------------------------------------------- #
class _RequestMeter:
    """Counts and paces the real Yahoo HTTP requests made inside ONE fetch_one.

    The base rate limiter charges one unit per fetch_one (one per symbol). With
    `history(repair=True)` yfinance can make extra requests inside that call while
    it rebuilds a broken series — measured 2026-11-12: none on clean symbols, 1-3
    on broken OTC lines. Every request after the first waits for a unit of the
    SAME budget (`tick` = BaseFetcher._tick), so repair can never push a run past
    settings.RATE_LIMITS["yfinance"].

    Hooks yfinance's private `YfData._make_request` (every data GET/POST goes
    through it; only the one-time cookie/crumb setup bypasses it). If that hook
    point is missing in a future yfinance, `install()` returns False and the
    caller turns repair off rather than run it unpaced.
    """

    _active: "_RequestMeter | None" = None
    _installed: bool = False

    def __init__(self, tick) -> None:
        self.tick = tick
        self.requests = 0

    @classmethod
    def install(cls) -> bool:
        if cls._installed:
            return True
        try:
            from yfinance import data as yfdata

            original = yfdata.YfData._make_request
        except (ImportError, AttributeError):
            return False

        def metered(self_, *args, **kwargs):
            meter = cls._active
            if meter is not None:
                meter.requests += 1
                if meter.requests > 1:  # the first is already paid by the per-symbol limit
                    meter.tick()
            return original(self_, *args, **kwargs)

        yfdata.YfData._make_request = metered
        cls._installed = True
        return True

    def __enter__(self) -> "_RequestMeter":
        _RequestMeter._active = self
        return self

    def __exit__(self, *exc) -> None:
        _RequestMeter._active = None


def _repair_available(log) -> bool:
    """yfinance's price repair needs scikit-learn and the request meter."""
    if not settings.OHLCV_REPAIR_ENABLED:
        return False
    import importlib.util

    if importlib.util.find_spec("sklearn") is None:
        log.warning("OHLCV — price repair off: scikit-learn is not installed")
        return False
    if not _RequestMeter.install():
        log.warning("OHLCV — price repair off: cannot meter yfinance requests (yfinance changed?)")
        return False
    return True


def _broken_adj_rows(rows: pd.DataFrame) -> int:
    """Rows whose adj_close is impossible: <= 0, or above the close (a dividend
    adjustment can only lower it). Fix list §3."""
    if rows.empty or "adj_close" not in rows.columns:
        return 0
    adj, close = rows["adj_close"], rows["close"]
    return int(((adj <= 0) | (adj > close * 1.001)).sum())


def _same_dividend_dates(a: pd.DataFrame, b: pd.DataFrame) -> bool:
    """True when both series pay dividends on exactly the same dates.

    Amounts may differ: on a broken series repair legitimately corrects them (BKZHF
    May 2025 a 100x unit mix-up, SGIPF Feb 2024 a dividend on a 3:1 split day).
    What it must not do is drop or invent one — on healthy symbols it deleted real
    dividends (CRH, QQQ, DNP)."""
    da = a.loc[a["dividends"] > 0, "date"].reset_index(drop=True)
    db = b.loc[b["dividends"] > 0, "date"].reset_index(drop=True)
    return bool(da.equals(db))


def sanitize_ohlcv(symbol: str, hist: pd.DataFrame) -> pd.DataFrame:
    """Reshape a yfinance history() frame into clean OHLCV rows."""
    if hist is None or hist.empty:
        return pd.DataFrame()
    df = hist.reset_index().rename(
        columns={
            "Date": "date",
            "Open": "open",
            "High": "high",
            "Low": "low",
            "Close": "close",
            "Adj Close": "adj_close",
            "Volume": "volume",
            "Dividends": "dividends",
            "Stock Splits": "splits",
        }
    )
    df["date"] = pd.to_datetime(df["date"], utc=True).dt.strftime("%Y-%m-%d")
    df = df.dropna(subset=["close"])          # record-level: rows without a close
    df = df[df["close"] > 0]
    # Completed-session gate: yfinance only stamps a day-date, so a bar fetched
    # mid-session (or before Yahoo finalizes the close) would be stored as that
    # day's *closing* price and never corrected until the symbol is re-fetched
    # after close — poisoning the analysis run in between. Drop any bar dated past
    # the last fully-settled session so the OHLCV store only ever holds final
    # closes. This is the SOLE intraday guard for OHLCV (the fetch pipeline itself
    # runs any time): while the market is open the last completed session is the
    # prior day, so today's in-progress bar is omitted here.
    cutoff = last_completed_session()
    if cutoff is not None:
        df = df[df["date"] <= cutoff.strftime("%Y-%m-%d")]
    df.insert(0, "symbol", symbol)
    keep = [
        "symbol", "date", "open", "high", "low", "close",
        "adj_close", "volume", "dividends", "splits",
    ]
    return df[[c for c in keep if c in df.columns]]


def _first_trade_date(metadata: dict | None) -> str | None:
    """Yahoo's own firstTradeDate for an instrument, as an ISO date string.

    Comes free with any history() call (see YFinanceOHLCV.fetch_one). Returns
    None when Yahoo doesn't publish one — money-market funds typically don't —
    which the coverage check reads as "can't tell", not as "reset".
    """
    if not metadata:
        return None
    raw = metadata.get("firstTradeDate")
    if raw is None:
        return None
    try:
        return pd.to_datetime(raw, unit="s", utc=True).strftime("%Y-%m-%d")
    except (ValueError, TypeError, OverflowError, pd.errors.OutOfBoundsDatetime):
        return None


class YFinanceOHLCV(BaseFetcher):
    name = "yfinance_ohlcv"
    api = "yfinance"
    # Price history applies to traded securities plus mutual funds: yfinance
    # returns a daily NAV-strike series for funds (Open=High=Low=Close, Volume=0),
    # which is the fund's equivalent of a price history for returns/volatility.
    applies_to = (
        "stock", "etf", "reit", "adr", "closed_end_fund", "preferred", "index",
        "mutual_fund",
    )
    target_db = "OHLCV_DB"
    table = "ohlcv"
    # Full per-symbol replace: the fetch returns the symbol's COMPLETE history on
    # the current adjustment basis, so any stored row it doesn't cover is stale,
    # not merely old. See the module note. `_write` below keeps upsert as the
    # fallback for a fetch that looks truncated.
    write_mode = "replace_by"
    replace_by_key = "symbol"
    upsert_key = ["symbol", "date"]
    stale_after_days = settings.OHLCV_STALE_WEEKS * 7  # base.stale_symbols by `date`

    def select_due(
        self, symbols_df: pd.DataFrame, status_db: Database, respect_lock: bool = True
    ) -> tuple[list[str], dict]:
        """The base gates, plus a monthly re-check of symbols they give up on.

        The abandonment gates (stale prices, repeated no-data answers) skip a symbol
        for good. Yahoo drops weeks of bars for many symbols at once (150 symbols
        missing 2026-10-02..11-06), so a live symbol caught in such a hole was lost
        forever after 4 weeks. Re-check (fix list §15, 2026-11-12): a skipped symbol
        is due again when its last fetch is OHLCV_RECHECK_DAYS old and its newest
        stored bar is within RECHECK_WINDOW_DAYS. If bars come back, staleness clears
        (newest bar vs last fetch), the no-data counter resets, and
        `symbols.mark_delisted` lifts the delisted mark.
        """
        due, stats = super().select_due(symbols_df, status_db, respect_lock)
        if not settings.FETCH_ABANDONMENT_ENABLED:
            return due, stats
        candidates = self.select_symbols(symbols_df)
        due_set = set(due)
        _, _, abandoned = fetch_status.classify_skips(
            status_db, candidates, self.name, self.lock_days, respect_lock)
        stale = self.stale_symbols(candidates, status_db) - set(abandoned)
        skipped = (set(abandoned) | stale) - due_set
        if not skipped:
            return due, stats
        last_fetched = fetch_status.last_fetched_dates(status_db, self.name)
        today = datetime.now(timezone.utc).date()
        with Database(settings.OHLCV_DB) as db:
            newest = dict(db.query("SELECT symbol, MAX(date) AS d FROM ohlcv GROUP BY symbol")
                          .itertuples(index=False, name=None))
        window = (today - pd.Timedelta(days=settings.RECHECK_WINDOW_DAYS)).isoformat()
        recheck = sorted(
            s for s in skipped
            if (lf := last_fetched.get(s)) is not None
            and (today - lf).days >= settings.OHLCV_RECHECK_DAYS
            and str(newest.get(s) or "")[:10] >= window
        )
        if recheck:
            n_ab = sum(1 for s in recheck if s in abandoned)
            stats["abandoned"] -= n_ab
            stats["stale"] -= len(recheck) - n_ab
            stats["due"] += len(recheck)
            stats["recheck"] = len(recheck)
            due = due + recheck
        return due, stats

    def fetch_one(self, symbol: str) -> pd.DataFrame | None:
        import yfinance as yf

        # Per-symbol, must be cleared before each call so a previous symbol's
        # flag can't leak onto a clean one — read by base.py's per-symbol loop
        # right after this call returns.
        self._pending_flag: dict | None = None

        # An explicit start date, NOT period=: yfinance only accepts a fixed
        # period vocabulary ("1d".."10y", "ytd", "max"), so a settings-driven
        # "{N}y" silently stops being valid the moment N leaves that list.
        ticker = yf.Ticker(symbol)
        start = self._history_start().strftime("%Y-%m-%d")
        # Every real request inside this call is metered: the first is paid by the
        # per-symbol limit, any more (a repair re-fetch, repair's own reconstruction
        # requests) each wait for a unit of the same budget.
        with _RequestMeter(self._tick) as meter:
            hist = ticker.history(
                start=start,
                auto_adjust=False,   # keep both Close and Adj Close
                actions=True,        # include Dividends + Stock Splits
            )
            # history_metadata is filled from the SAME chart response history()
            # just parsed — reading it costs no extra Yahoo request.
            first_trade = _first_trade_date(ticker.history_metadata)
            rows = sanitize_ohlcv(symbol, hist)
            if getattr(self, "_repair", False) and _broken_adj_rows(rows):
                rows = self._try_repair(symbol, ticker, start, rows)
        self._repair_stats["extra_requests"] += max(meter.requests - 1, 0)
        if rows.empty:
            return None
        self._check_coverage(symbol, rows, self._val_db, first_trade)
        return rows

    def _try_repair(self, symbol: str, ticker, start: str, rows: pd.DataFrame) -> pd.DataFrame:
        """Re-fetch a symbol whose adj_close is broken with yfinance's repair, and
        keep the repaired series only if it is clean and kept every dividend.

        Repair only when broken (fix list §3, 2026-11-12). Run on healthy symbols,
        yfinance's repair deleted REAL dividends — CRH's $0.98 March 2022 final,
        QQQ's $0.089 June 2010, DNP's monthly $0.065 — and spent extra requests on
        funds and preferreds for no change. On broken OTC lines (foreign-currency
        dividends driving adj_close negative: JPSTF, SMTOF, DQJCF…) it rebuilt a
        consistent series. Accepted only when the repaired rows have fewer broken
        adj_close rows than before and none inside the analysis window, dividends on
        the same dates (amounts may be corrected), and no fewer bars; otherwise
        Yahoo's series is kept as returned. Rejections are counted by reason in the
        run summary.
        """
        st = self._repair_stats
        st["tried"] += 1
        try:
            # yfinance's repair math divides by zero on sparse series and floods the
            # console with numpy RuntimeWarnings; the result is checked below anyway.
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                fixed = sanitize_ohlcv(symbol, ticker.history(
                    start=start, auto_adjust=False, actions=True, repair=True,
                ))
        except Exception as exc:  # repair is best-effort: never lose the plain fetch
            self.log.debug("‖ %s price repair failed: %s", symbol, exc)
            reason = "error"
        else:
            # Partial repairs count when they help where it matters: fewer broken
            # rows than before and none in the analysis window (PBATF: 401 broken
            # rows in the window -> 0, a few old ones left). LTGHF got WORSE under
            # repair (365 -> 3,567) and is rejected.
            window_start = (pd.Timestamp(rows["date"].max())
                            - pd.Timedelta(days=settings.ANALYSIS_OHLCV_LOOKBACK_DAYS)).strftime("%Y-%m-%d")
            if len(fixed) < len(rows):
                reason = "fewer bars"
            elif (_broken_adj_rows(fixed) >= _broken_adj_rows(rows)
                  or _broken_adj_rows(fixed[fixed["date"] >= window_start])):
                reason = "still broken"
            elif not _same_dividend_dates(rows, fixed):
                reason = "dividend dates changed"
            else:
                st["accepted"] += 1
                return fixed
        st["rejected"][reason] = st["rejected"].get(reason, 0) + 1
        return rows

    @staticmethod
    def _history_start() -> pd.Timestamp:
        """First date to request: a FIXED settings.OHLCV_HISTORY_YEARS window.

        Anchored on the last completed session rather than "now" so the requested
        window and the completed-session write gate agree on where the series ends.
        """
        anchor = last_completed_session()
        if anchor is None:
            anchor = pd.Timestamp.now(tz="UTC").tz_localize(None).normalize()
        return anchor - pd.DateOffset(years=settings.OHLCV_HISTORY_YEARS)

    def _write(self, db: Database, rows: pd.DataFrame) -> None:
        """Full replace per symbol — except for symbols flagged as truncated.

        A destructive write is only safe when the response is trustworthy. Any
        symbol `_check_coverage` flagged this run returned far fewer sessions than
        its own stored history implies (the Yahoo silent-truncation bug), so
        deleting its rows first would trade real history for a short one. Those
        fall back to upsert: the good rows survive, the fetch still lands, and the
        run-summary WARNING still names them. Everything else is fully replaced.

        Price flags (`data_layer/price_checks.py`) and split events
        (`data_layer/split_events.py`) are rewritten alongside for the
        fully-replaced symbols. A truncated symbol keeps its old flags — its stored
        series is a merge, not the response.
        """
        if rows.empty:
            return
        flagged = {f["symbol"] for f in getattr(self, "_flagged", [])}
        suspect = rows["symbol"].isin(flagged)
        if not flagged:
            super()._write(db, rows)
        else:
            super()._write(db, rows[~suspect])                       # write_mode: replace_by
            db.upsert(self.table, rows[suspect], key=self.upsert_key)
        self._write_price_flags(db, rows[~suspect])
        split_events.write_for(db, rows[~suspect])      # fix list §32

    def _write_price_flags(self, db: Database, rows: pd.DataFrame) -> None:
        """Replace these symbols' rows in `price_flags` (fix list §3, §20)."""
        syms = rows["symbol"].unique().tolist()
        if not syms:
            return
        flags = price_checks.flags_for(rows)
        if db.table_exists(price_checks.TABLE):
            db.execute(
                f'DELETE FROM "{price_checks.TABLE}" WHERE symbol IN ({", ".join("?" for _ in syms)})',
                syms,
            )
        db.append(price_checks.TABLE, flags)
        price_checks.ensure_index(db)
        self._price_flag_count += len(flags)

    def _check_coverage(
        self,
        symbol: str,
        rows: pd.DataFrame,
        db: Database,
        first_trade: str | None,
    ) -> None:
        """Flag a fetch that returned far fewer bars than this symbol ALREADY has
        stored (the Yahoo silent-truncation bug — see
        dev_docs/Yfinance_History_Truncation_Issue.md).

        The baseline is the symbol's own stored row count inside the request
        window, NOT the number of trading sessions in that window (changed
        2026-08-19). Counting calendar sessions asks "did the response cover
        every session up to today?", which a DELISTED symbol can never answer
        yes to — its history legitimately stops years ago, so a perfect response
        scored ~30% and tripped the guard. Measured against stored rows, the
        four delisted symbols checked (JHMDX/PIPDX/IDMAX/AMRHX) return exactly
        their stored count and score 1.00. That also makes the check ask the
        question the gate actually exists to answer: would replacing the stored
        rows with this response LOSE bars?

        This is a GATE, not just a flag (2026-08-15, when OHLCV moved to full
        per-symbol replace): a flagged symbol is written with upsert instead of
        replace_by, so a truncated response can never delete real history. See
        `_write`. A flag is surfaced three ways: a debug line now, a run-summary
        WARNING at the end of `run()`, and — via self._pending_flag, read by
        base.py right after fetch_one returns — persisted onto this symbol's
        fetch_status row for durable, queryable history (see
        fetch_status.coverage_flags()).

        A flag also records WHY, since only one of the three cases is worth ever
        refetching — see the COVERAGE_* constants in fetch_status:
          * too few stored bars to compare against -> THIN
          * `first_trade` (Yahoo's own firstTradeDate, ISO date or None) is LATER
            than the history we hold -> SOURCE_RESET; Yahoo has lost those years
            and no amount of refetching brings them back
          * otherwise -> TRUNCATED, the retryable Yahoo backend bug
        THIN is tested first: under settings.OHLCV_VALIDITY_MIN_BASELINE_BARS
        there isn't enough stored history to claim the source lost anything.

        Skipped when there's no existing stored data for the symbol — a
        first-ever fetch has no baseline to compare against.
        """
        if not settings.OHLCV_VALIDITY_CHECK_ENABLED:
            return
        # Same window the request used, so stored and returned rows are counted
        # over identical ground.
        window_start = self._history_start().strftime("%Y-%m-%d")
        stored = db.query(
            'SELECT COUNT(*) AS n, MIN(date) AS min_date FROM "ohlcv" '
            "WHERE symbol = ? AND date >= ?",
            [symbol, window_start],
        )
        if stored.empty:
            return
        expected = int(stored["n"].iloc[0] or 0)
        min_date = stored["min_date"].iloc[0]
        if expected <= 0 or min_date is None or pd.isna(min_date):
            return  # no baseline yet

        actual = len(rows)
        coverage = actual / expected
        if coverage >= settings.OHLCV_VALIDITY_MIN_COVERAGE_PCT:
            return

        if expected < settings.OHLCV_VALIDITY_MIN_BASELINE_BARS:
            reason = fetch_status.COVERAGE_THIN
        elif first_trade is not None and first_trade > str(min_date)[:10]:
            reason = fetch_status.COVERAGE_SOURCE_RESET
        else:
            reason = fetch_status.COVERAGE_TRUNCATED
        self._flagged.append(
            {"symbol": symbol, "actual": actual, "expected": expected, "reason": reason}
        )
        self._pending_flag = {
            "actual": actual,
            "expected": expected,
            "reason": reason,
            "first_trade": first_trade,
        }
        self.log.debug(
            "‖ %s coverage %.0f%% (%d returned vs %d stored since %s) — %s"
            " (yahoo first trade %s)",
            symbol, coverage * 100, actual, expected, window_start, reason,
            first_trade or "unknown",
        )

    def run(
        self, symbols_df: pd.DataFrame, status_db: Database, respect_lock: bool = True
    ) -> dict:
        self._flagged: list[dict] = []
        self._repair = _repair_available(self.log)
        self._repair_stats = {"tried": 0, "accepted": 0, "extra_requests": 0, "rejected": {}}
        self._price_flag_count = 0
        self._val_db = Database(settings.OHLCV_DB)
        try:
            result = super().run(symbols_df, status_db, respect_lock)
        finally:
            self._val_db.close()
        if self._flagged:
            by_reason: dict[str, list[dict]] = {}
            for f in self._flagged:
                by_reason.setdefault(f["reason"], []).append(f)
            counts = ", ".join(
                f"{reason}={len(items)}" for reason, items in sorted(by_reason.items())
            )
            retryable = by_reason.get(fetch_status.COVERAGE_TRUNCATED, [])
            sample = ", ".join(
                f"{f['symbol']} ({f['actual']}/{f['expected']})" for f in retryable[:20]
            )
            self.log.warning(
                "Coverage check — %d symbol(s) returned far fewer bars than they have "
                "stored; kept via upsert rather than replaced (%s). Only 'truncated' is "
                "worth refetching (see dev_docs/Yfinance_History_Truncation_Issue.md)%s",
                len(self._flagged), counts,
                f": {sample}{', ...' if len(retryable) > 20 else ''}" if sample else ".",
            )
        st = self._repair_stats
        if self._repair and st["tried"]:
            self.log.info(
                "OHLCV — broken adj_close on %d symbol(s): repaired %d, kept Yahoo's "
                "series for %d (%s); %d extra Yahoo request(s), paced within the rate limit",
                st["tried"], st["accepted"], st["tried"] - st["accepted"],
                ", ".join(f"{k} {v}" for k, v in sorted(st["rejected"].items())) or "-",
                st["extra_requests"],
            )
        result["repaired_symbols"] = st["accepted"]
        result["price_flags"] = self._price_flag_count
        if self._price_flag_count:
            self.log.info("OHLCV — %d price flag(s) written (bad prints, level shifts, "
                          "stale runs, gaps; see ohlcv.db price_flags)", self._price_flag_count)
        return result


# --------------------------------------------------------------------------- #
# Financial statements (annual + quarterly)
# --------------------------------------------------------------------------- #
def _norm_col(name: str) -> str:
    """Normalize a yfinance line-item label to a snake_case column name."""
    if name in ("symbol", "period_end", "freq", "is_complete"):
        return name
    out = []
    for ch in str(name).strip():
        out.append(ch.lower() if (ch.isalnum()) else "_")
    col = "".join(out)
    while "__" in col:
        col = col.replace("__", "_")
    return col.strip("_")


# First-pass completeness definition (Topic 2.2 deferred this to coding phase):
# a period is "complete" when the core income figures are present. Tunable later.
_COMPLETENESS_FIELDS = ("total_revenue", "net_income")

# Period-end drift detector. Financials upsert on (symbol, period_end, freq), so a
# period_end that yfinance shifts by a few days (a fiscal-calendar change or a
# vendor revision) inserts a NEW row instead of updating the old one — leaving two
# near-duplicate periods. There's no safe automatic answer to "which date is
# canonical", so we surface it as a WARNING for manual review rather than merge.
# A genuine adjacent period is ~90 days (quarterly) / ~365 (annual) away, so any
# gap at/under this many days between two stored periods is almost certainly drift.
_PERIOD_DRIFT_DAYS = 20


def sanitize_financials(
    symbol: str,
    annual: tuple,
    quarterly: tuple,
) -> pd.DataFrame:
    """Merge income/balance/cashflow per period into wide rows, one per period.

    `annual` / `quarterly` are (income_stmt, balance_sheet, cashflow) tuples of
    yfinance DataFrames (line items x period-end dates). Each is transposed so
    period-ends become rows, then the three statements are joined on period-end.
    """
    frames: list[pd.DataFrame] = []
    for freq, statements in (("annual", annual), ("quarterly", quarterly)):
        parts = [
            d.T for d in statements
            if d is not None and not d.empty
        ]
        if not parts:
            continue
        merged = pd.concat(parts, axis=1)
        merged = merged.loc[:, ~merged.columns.duplicated()]  # drop repeated line items
        merged = merged.reset_index().rename(columns={"index": "period_end"})
        merged["period_end"] = pd.to_datetime(
            merged["period_end"], errors="coerce"
        ).dt.strftime("%Y-%m-%d")
        merged = merged.dropna(subset=["period_end"])
        merged.insert(0, "symbol", symbol)
        merged.insert(2, "freq", freq)
        frames.append(merged)

    if not frames:
        return pd.DataFrame()

    out = pd.concat(frames, ignore_index=True)
    out.columns = [_norm_col(c) for c in out.columns]
    out = out.loc[:, ~pd.Index(out.columns).duplicated()]

    # field-level sanitize on numeric line items
    for col in out.columns:
        if col in ("symbol", "period_end", "freq"):
            continue
        out[col] = pd.to_numeric(out[col], errors="coerce")
        out[col] = out[col].where(out[col].notna(), None)

    out = out.copy()  # defragment after per-column edits (silences PerformanceWarning)
    out = drop_empty_periods(out)[0]  # leftover periods would block the EDGAR backfill
    if out.empty:
        return out
    present = [c for c in _COMPLETENESS_FIELDS if c in out.columns]
    if present:
        out["is_complete"] = out[present].notna().all(axis=1).astype(int)
    else:
        out["is_complete"] = 0
    # Explicit provenance. yfinance is the primary financials source; EDGAR backfill
    # rows carry source="edgar". Set after the numeric sanitize loop so this text
    # column isn't coerced to NaN. (Added here, not in the loop above, for that
    # reason.)
    out["source"] = "yfinance"
    return clean_financials(out)[0]


class YFinanceFinancials(BaseFetcher):
    name = "yfinance_financials"
    api = "yfinance"
    applies_to = ("stock", "reit", "adr")  # financials only for these (Topic 3.3)
    target_db = "FINANCIALS_DB"
    table = "financials"
    write_mode = "upsert"
    upsert_key = ["symbol", "period_end", "freq"]

    def stale_symbols(self, candidates: list[str], status_db: Database) -> set[str]:
        return staleness.financials_stale(
            candidates, fetch_status.last_fetched_dates(status_db, self.name)
        )

    def not_due_symbols(self, candidates: list[str]) -> set[str]:
        # Statements appear ~4x/year; defer symbols whose next filing can't
        # exist yet (cycle + FINANCIALS_REPORT_LAG_DAYS), judged on Yahoo's own
        # rows. Trade-off: mid-cycle restatements wait for the next due window —
        # except a split since the last fetch, which Yahoo restates the share
        # counts for (fix list §30).
        not_due = staleness.financials_not_due(candidates, source="yfinance")
        with Database(settings.SYMBOLS_DB) as status_db:
            last = fetch_status.last_fetched_dates(status_db, self.name)
        resplit = staleness.split_since_fetch(not_due, last)
        if resplit:
            self.log.info("Split since the last fetch — %d symbols due for restated "
                          "share counts", len(resplit))
        return not_due - resplit

    def fetch_one(self, symbol: str) -> pd.DataFrame | None:
        import yfinance as yf

        t = yf.Ticker(symbol)
        annual = (t.income_stmt, t.balance_sheet, t.cashflow)
        quarterly = (
            t.quarterly_income_stmt,
            t.quarterly_balance_sheet,
            t.quarterly_cashflow,
        )
        rows = sanitize_financials(symbol, annual, quarterly)
        return rows if not rows.empty else None

    def _write(self, db: Database, rows: pd.DataFrame) -> None:
        """Upsert, then put the written symbols' stored Yahoo rows on today's split
        basis where Yahoo served them unrestated (fix list §30). Yahoo re-sends the
        old basis on every fetch until it restates, so this runs after each write."""
        self._warn_period_drift(db, rows)
        own = [c for c in ("diluted_average_shares", "diluted_eps") if c in rows.columns]
        yahoo_per_share = rows[own].notna().any(axis=1) if own else pd.Series(False, index=rows.index)
        marked = db.table_exists(self.table) and "per_share_source" in db.columns(self.table)
        if marked and yahoo_per_share.any() and "per_share_source" not in rows.columns:
            # the column joins BEFORE _keep_stored_values, so every other row keeps
            # its stored marker (2026-12-13 fetch: added after it, the column's
            # empty cells wiped 147 'edgar' markers of rows Yahoo hadn't supplied)
            rows = rows.assign(per_share_source=None)
        rows = self._keep_stored_values(db, rows)
        if marked and yahoo_per_share.any():
            # Yahoo sent its own EPS / shares again: they replace the SEC fill
            # (EDGARFinancials._fill_yahoo_per_share), so drop that marker
            rows = rows.copy()
            rows["per_share_source"] = rows["per_share_source"].astype(object)
            rows.loc[yahoo_per_share, "per_share_source"] = None
        super()._write(db, rows)
        if not rows.empty:
            split_events.restate_financials(db, symbols=rows["symbol"].unique().tolist())

    def _keep_stored_values(self, db: Database, rows: pd.DataFrame) -> pd.DataFrame:
        """A line Yahoo leaves out keeps its stored Yahoo value.

        A batch is upserted as one frame, so a line one company's response lacks
        is a NULL column cell for it — and the upsert wrote that NULL over the
        stored value. On 2026-12-06 (00:38-01:25) Yahoo served income statements
        without the share-count and EPS lines: 5,624 stored diluted counts (1,067
        companies) were blanked. Now a NULL never replaces a stored value of a
        row that is already Yahoo's own. A row EDGAR filled first is taken over
        as before (Yahoo's values, NULLs included).
        """
        if rows.empty or not db.table_exists(self.table):
            return rows
        have = set(db.columns(self.table))
        key = list(self.upsert_key)
        cols = [c for c in rows.columns if c in have and c not in key and c != "source"]
        if not cols:
            return rows
        syms = rows["symbol"].unique().tolist()
        stored = db.query(
            f'SELECT {", ".join(key + cols)} FROM "{self.table}" WHERE source = \'yfinance\' '
            f'AND symbol IN ({", ".join("?" for _ in syms)})', syms)
        if stored.empty:
            return rows
        merged = rows[key].merge(stored, on=key, how="left")
        merged.index = rows.index
        rows = rows.copy()
        filled = 0
        for c in cols:
            gap = rows[c].isna() & merged[c].notna()
            if gap.any():
                col = rows[c].where(~gap, merged[c])
                if col.dtype == object:    # sqlite3 can't bind numpy scalars in object columns
                    col = col.map(lambda v: v.item() if isinstance(v, np.generic) else v)
                rows[c] = col
                filled += int(gap.sum())
        if filled:
            self.log.info("Kept %d stored values Yahoo left out of this batch", filled)
        return rows

    def _warn_period_drift(self, db: Database, rows: pd.DataFrame) -> None:
        """WARN when two periods for the same (symbol, freq) fall within
        `_PERIOD_DRIFT_DAYS` of each other — the upsert-duplicate situation that
        arises when yfinance shifts a reported period_end. Checks the union of
        what's already stored and what's incoming, so it keeps flagging the
        duplicate on every run until it is resolved by hand.
        """
        if rows.empty:
            return
        syms = rows["symbol"].unique().tolist()
        if db.table_exists(self.table):
            placeholders = ", ".join("?" for _ in syms)
            stored = db.query(
                f'SELECT symbol, period_end, freq FROM "{self.table}" '
                f"WHERE symbol IN ({placeholders})",
                syms,
            )
        else:
            stored = pd.DataFrame(columns=["symbol", "period_end", "freq"])

        combined = pd.concat(
            [stored, rows[["symbol", "period_end", "freq"]]], ignore_index=True
        ).drop_duplicates(subset=["symbol", "period_end", "freq"])
        combined["_pe"] = pd.to_datetime(combined["period_end"], errors="coerce")
        combined = combined.dropna(subset=["_pe"])

        for (sym, freq), grp in combined.groupby(["symbol", "freq"]):
            grp = grp.sort_values("_pe")
            dates = grp["_pe"].tolist()
            labels = grp["period_end"].tolist()
            for i in range(1, len(dates)):
                gap = (dates[i] - dates[i - 1]).days
                if 1 <= gap <= _PERIOD_DRIFT_DAYS:
                    self.log.warning(
                        "Period-end drift — %s %s has near-duplicate periods %s and "
                        "%s (%d days apart); upsert keeps both, manual review needed",
                        sym, freq, labels[i - 1], labels[i], gap,
                    )


# --------------------------------------------------------------------------- #
# Analyst estimates (Topic 3.3 — forward-looking consensus)
# --------------------------------------------------------------------------- #
# Five yfinance Ticker properties, all derived from the one cached `earningsTrend`
# module (so reading all five is ~one network fetch), share a forward-HORIZON index
# (0q / +1q / 0y / +1y, plus LTG only on growth_estimates) — NOT a reported
# period_end. We store them tidy/long, one row per (symbol, horizon), each re-fetch
# replacing the row in place (no dated history: eps_trend already carries the
# 7/30/60/90-days-ago values within a single snapshot).
#
# Each property maps its yfinance columns to a prefixed snake_case column EXPLICITLY
# (not via a generic normalizer): eps_revisions mixes casings — `upLast7days` (lower
# d) vs `downLast7Days` (capital D) — that a normalizer would silently mishandle.
_EE_COLS = {  # earnings_estimate
    "avg": "eps_avg", "low": "eps_low", "high": "eps_high",
    "yearAgoEps": "eps_year_ago", "numberOfAnalysts": "eps_num_analysts",
    "growth": "eps_growth",
}
_RE_COLS = {  # revenue_estimate
    "avg": "rev_avg", "low": "rev_low", "high": "rev_high",
    "numberOfAnalysts": "rev_num_analysts", "yearAgoRevenue": "rev_year_ago",
    "growth": "rev_growth",
}
_GE_COLS = {  # growth_estimates (the only property that fills the LTG horizon)
    "stockTrend": "growth_stock_trend", "indexTrend": "growth_index_trend",
}
_ET_COLS = {  # eps_trend — the estimate's own revision history, in one snapshot
    "current": "eps_trend_current", "7daysAgo": "eps_trend_7d",
    "30daysAgo": "eps_trend_30d", "60daysAgo": "eps_trend_60d",
    "90daysAgo": "eps_trend_90d",
}
_ER_COLS = {  # eps_revisions — note the casing quirk on downLast7Days
    "upLast7days": "eps_rev_up_7d", "upLast30days": "eps_rev_up_30d",
    "downLast30days": "eps_rev_down_30d", "downLast7Days": "eps_rev_down_7d",
}

# Final column order for the stored frame (keys, then each property group, then
# bookkeeping). currency rides on every property except growth_estimates.
_ESTIMATE_COLUMNS = [
    "symbol", "horizon",
    *_EE_COLS.values(), *_RE_COLS.values(), *_GE_COLS.values(),
    *_ET_COLS.values(), *_ER_COLS.values(),
    "currency", "fetched_at",
]


def sanitize_estimates(symbol, earnings, revenue, growth, trend, revisions) -> pd.DataFrame:
    """Merge the five horizon-indexed estimate frames into tidy (symbol, horizon) rows.

    Each input is a yfinance DataFrame (or None/empty). Horizons are unioned across
    all five so LTG (growth_estimates only) is included; a horizon row with no metric
    value at all is dropped. Numerics are coerced (bad -> NaN -> stored NULL). Empty
    DataFrame when nothing usable survives -> base class records no-data.
    """
    sources = [
        (earnings, _EE_COLS), (revenue, _RE_COLS), (growth, _GE_COLS),
        (trend, _ET_COLS), (revisions, _ER_COLS),
    ]
    cells: dict[str, dict] = {}      # horizon -> {dest_col: value}
    currency: dict[str, str] = {}    # horizon -> currency (first source carrying it)
    for df, mapping in sources:
        if df is None or not hasattr(df, "empty") or df.empty:
            continue
        for horizon in df.index:
            dest = cells.setdefault(str(horizon), {})
            for src_col, dst_col in mapping.items():
                if src_col in df.columns:
                    dest[dst_col] = pd.to_numeric(df.at[horizon, src_col], errors="coerce")
            if "currency" in df.columns and str(horizon) not in currency:
                cv = _clean_value(df.at[horizon, "currency"])
                if cv:
                    currency[str(horizon)] = cv

    fetched = datetime.now(timezone.utc).isoformat()
    out_rows = []
    for horizon, vals in cells.items():
        if not any(pd.notna(v) for v in vals.values()):  # record-level reject
            continue
        out_rows.append({"symbol": symbol, "horizon": horizon, **vals,
                         "currency": currency.get(horizon), "fetched_at": fetched})
    if not out_rows:
        return pd.DataFrame()
    out = pd.DataFrame(out_rows)
    return clean_estimates(out[[c for c in _ESTIMATE_COLUMNS if c in out.columns]])[0]


def _estimate_frame(ticker, prop: str):
    """One yfinance Ticker property as a DataFrame, or None on any failure.

    Best-effort per property (mirrors `_fund_overview`): a single property can raise
    or come back unpopulated, and that must not reject the whole symbol. Used for
    every DataFrame-valued property this fetcher reads (the estimate frames, plus
    earnings_history / insider_purchases / major_holders).
    """
    try:
        df = getattr(ticker, prop)
    except Exception:
        return None
    if df is None or not hasattr(df, "empty") or df.empty:
        return None
    return df


def _safe_calendar(ticker):
    """`Ticker.calendar` (a dict of next-event dates) or None on any failure."""
    try:
        cal = ticker.calendar
    except Exception:
        return None
    return cal if isinstance(cal, dict) else None


def _as_iso_date(v):
    """A date / datetime / Timestamp -> 'YYYY-MM-DD' string, else None."""
    if v is None:
        return None
    try:
        ts = pd.Timestamp(v)
    except Exception:
        return None
    if pd.isna(ts):
        return None
    return ts.date().isoformat()


# --------------------------------------------------------------------------- #
# Earnings-surprise history (one cached `earningsHistory` request)
# --------------------------------------------------------------------------- #
# Tidy/long, one row per reported quarter. Stored RAW (surprise_percent is the
# yfinance fraction, e.g. 0.10; the analysis layer converts to a percent number and
# derives avg / beat-streak — calculations belong there, not here).
_SURPRISE_COLS = [
    "symbol", "period_end", "eps_estimate", "eps_actual",
    "eps_difference", "surprise_percent", "fetched_at",
]


def sanitize_earnings_surprise(symbol: str, eh) -> pd.DataFrame:
    """`earnings_history` -> tidy (symbol, period_end) rows. Empty -> no rows."""
    if eh is None or not hasattr(eh, "empty") or eh.empty:
        return pd.DataFrame()
    fetched = datetime.now(timezone.utc).isoformat()
    rows = []
    for q in eh.index:
        period = _as_iso_date(q)
        if not period:
            continue
        rows.append({
            "symbol": symbol,
            "period_end": period,
            "eps_estimate": pd.to_numeric(eh.at[q, "epsEstimate"], errors="coerce")
                if "epsEstimate" in eh.columns else float("nan"),
            "eps_actual": pd.to_numeric(eh.at[q, "epsActual"], errors="coerce")
                if "epsActual" in eh.columns else float("nan"),
            "eps_difference": pd.to_numeric(eh.at[q, "epsDifference"], errors="coerce")
                if "epsDifference" in eh.columns else float("nan"),
            "surprise_percent": pd.to_numeric(eh.at[q, "surprisePercent"], errors="coerce")
                if "surprisePercent" in eh.columns else float("nan"),
            "fetched_at": fetched,
        })
    if not rows:
        return pd.DataFrame()
    out = pd.DataFrame(rows)
    return out[[c for c in _SURPRISE_COLS if c in out.columns]]


# --------------------------------------------------------------------------- #
# Ownership / events snapshot (calendar + Holders request)
# --------------------------------------------------------------------------- #
# One row per symbol. calendar = next-event dates; insider_purchases
# (netSharePurchaseActivity) + major_holders both come from the single Holders
# request. Ownership PERCENTAGES (heldPercentInsiders / heldPercentInstitutions)
# already ride in quotes.db `info`, so we keep only the new institutionsCount here.
_INSIDER_SHARES = {  # netSharePurchaseActivity label -> "Shares" column dest
    "Purchases": "insider_buy_shares",
    "Sales": "insider_sell_shares",
    "Net Shares Purchased (Sold)": "insider_net_shares",
    "Total Insider Shares Held": "insider_total_held",
    "% Net Shares Purchased (Sold)": "insider_pct_net",
    "% Buy Shares": "insider_buy_pct",
    "% Sell Shares": "insider_sell_pct",
}
_INSIDER_TRANS = {  # netSharePurchaseActivity label -> "Trans" column dest
    "Purchases": "insider_buy_trans",
    "Sales": "insider_sell_trans",
    "Net Shares Purchased (Sold)": "insider_net_trans",
}
_OWNERSHIP_COLS = [
    "symbol", "next_earnings_date", "ex_dividend_date", "dividend_date",
    "insider_buy_shares", "insider_sell_shares", "insider_net_shares",
    "insider_total_held", "insider_pct_net", "insider_buy_pct", "insider_sell_pct",
    "insider_buy_trans", "insider_sell_trans", "insider_net_trans",
    "insider_period_months", "institutions_count", "fetched_at",
]


def sanitize_ownership(symbol: str, calendar, insider, major) -> pd.DataFrame:
    """calendar + insider_purchases + major_holders -> one snapshot row. Empty when
    nothing usable survives (record-level reject)."""
    vals: dict = {}

    if isinstance(calendar, dict):
        ed = calendar.get("Earnings Date")
        if isinstance(ed, (list, tuple)) and ed:
            vals["next_earnings_date"] = _as_iso_date(min(ed))
        elif ed:
            vals["next_earnings_date"] = _as_iso_date(ed)
        vals["ex_dividend_date"] = _as_iso_date(calendar.get("Ex-Dividend Date"))
        vals["dividend_date"] = _as_iso_date(calendar.get("Dividend Date"))

    if insider is not None and hasattr(insider, "empty") and not insider.empty:
        label_col = insider.columns[0]  # header carries the window, e.g. "...Last 6m"
        m = re.search(r"(\d+)\s*m", str(label_col))
        if m:
            vals["insider_period_months"] = int(m.group(1))
        for _, r in insider.iterrows():
            label = str(r[label_col]).strip()
            if label in _INSIDER_SHARES and "Shares" in insider.columns:
                vals[_INSIDER_SHARES[label]] = pd.to_numeric(r["Shares"], errors="coerce")
            if label in _INSIDER_TRANS and "Trans" in insider.columns:
                vals[_INSIDER_TRANS[label]] = pd.to_numeric(r["Trans"], errors="coerce")

    if major is not None and hasattr(major, "empty") and not major.empty:
        col = major.columns[0]
        if "institutionsCount" in major.index:
            vals["institutions_count"] = pd.to_numeric(
                major.at["institutionsCount", col], errors="coerce")

    meaningful = any(
        (isinstance(v, str) and v) or (not isinstance(v, str) and pd.notna(v))
        for v in vals.values()
    )
    if not meaningful:
        return pd.DataFrame()

    vals["symbol"] = symbol
    vals["fetched_at"] = datetime.now(timezone.utc).isoformat()
    out = pd.DataFrame([vals])
    return out[[c for c in _OWNERSHIP_COLS if c in out.columns]]


class YFinanceSignals(BaseFetcher):
    """Per-symbol forward / ownership signals — read off ONE Ticker, written RAW.

    Folds three yfinance request groups into one fetch_one (one throttle pass):
      * estimates       — earningsTrend + growth_estimates (existing)   -> `estimates`
      * earnings_history — earningsHistory                              -> `earnings_surprise`
      * calendar + Holders — calendarEvents + the 7-module Holders req  -> `ownership`
    ~5 Yahoo requests/symbol (under the Financials ~6 envelope — see
    dev_docs/yfinance_request_groups.md). Each property is best-effort; one missing
    property never rejects the symbol. fetch_one returns one frame tagged by
    `__table__`; `_write` splits it to the three tables (each its own key) in
    signals.db. Calculations are deferred to the analysis layer (raw storage).
    """

    name = "yfinance_signals"
    api = "yfinance"
    applies_to = ("stock", "reit", "adr")  # these signals exist only for operating cos.
    target_db = "SIGNALS_DB"
    table = "estimates"          # primary; `_write` fans out per `__table__`
    write_mode = "upsert"
    upsert_key = ["symbol", "horizon"]
    # Standard weekly lock (inherits FETCH_LOCK_DAYS); no not_due/stale overrides —
    # this data revises continuously (no filing cycle) and the snapshot is replaced
    # in place, so no-coverage names self-abandon via the no-data strike counter.

    _TABLE_KEYS = {
        "estimates": ["symbol", "horizon"],
        "earnings_surprise": ["symbol", "period_end"],
        "ownership": "symbol",
    }

    def fetch_one(self, symbol: str) -> pd.DataFrame | None:
        import yfinance as yf

        t = yf.Ticker(symbol)
        estimates = sanitize_estimates(
            symbol,
            _estimate_frame(t, "earnings_estimate"),
            _estimate_frame(t, "revenue_estimate"),
            _estimate_frame(t, "growth_estimates"),
            _estimate_frame(t, "eps_trend"),
            _estimate_frame(t, "eps_revisions"),
        )
        surprise = sanitize_earnings_surprise(
            symbol, _estimate_frame(t, "earnings_history")
        )
        ownership = sanitize_ownership(
            symbol,
            _safe_calendar(t),
            _estimate_frame(t, "insider_purchases"),
            _estimate_frame(t, "major_holders"),
        )

        frames = []
        for tbl, df in (
            ("estimates", estimates),
            ("earnings_surprise", surprise),
            ("ownership", ownership),
        ):
            if df is not None and not df.empty:
                df = df.copy()
                df["__table__"] = tbl
                frames.append(df)
        if not frames:
            return None
        return pd.concat(frames, ignore_index=True)

    def _write(self, db: Database, rows: pd.DataFrame) -> None:
        """Fan the tagged frame out to its tables, each with its own upsert key.

        The base run() concats per-symbol frames (union columns, NaN-filled) before
        calling _write; we split back on `__table__` and drop the all-NaN columns a
        table didn't fill, so each table keeps only its own schema (added dynamically
        on first write). One signals.db connection — no base-loop change needed.
        """
        if rows is None or rows.empty or "__table__" not in rows.columns:
            return
        for tbl, sub in rows.groupby("__table__"):
            sub = sub.drop(columns="__table__").dropna(axis=1, how="all")
            if sub.empty:
                continue
            db.upsert(str(tbl), sub, key=self._TABLE_KEYS[str(tbl)])
