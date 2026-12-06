"""
Data-staleness gates — stop fetching symbols whose stored data has gone stale.

A delisted/dead ticker often keeps returning its *existing* history on each fetch,
so it never counts as "no data" and never trips the no_data_count abandonment in
fetch_status. These checks read the newest stored date straight from the data DB
and skip a symbol whose latest value is older than the configured window.

The age is measured from the symbol's LAST ACTUAL FETCH (fetch_status.last_fetched
for that fetcher), NOT from today (changed 2026-11-08). "Stale" means: when we last
asked the source, what it gave back was already too old — evidence the symbol has
stopped producing data. Measuring from today instead confused "dead" with "not
fetched lately": after a 5-week break every symbol's newest bar was > 4 weeks old,
38,019 of 38,524 OHLCV symbols were skipped as stale, and — since a skipped symbol's
stored date never advances — they would have stayed skipped forever.

A symbol with no stamped last_fetched (never fetched, or only errors) is never
stale — it gets fetched, and that fetch becomes the evidence. A truly dead symbol
costs at most one extra fetch before it is caught. The gate stays self-perpetuating
for genuinely stale symbols (their last fetch is what condemned them) until
FETCH_ABANDONMENT_ENABLED is turned off (this is a viability gate, not the 5-day
lock) and a refetch returns fresh data.

Thresholds (config/settings.py), each counted back from last_fetched:
  * OHLCV                 — newest `date` older than OHLCV_STALE_WEEKS weeks.
  * financials quarterly  — newest quarterly `period_end` older than
                            FINANCIALS_QUARTERLY_STALE_QUARTERS quarters.
  * financials annual     — newest annual `period_end` older than
                            FINANCIALS_YEARLY_STALE_QUARTERS quarters.

The financials rule abandons a symbol when EITHER stored stream that exists has
gone stale — so an annual-only filer with a current 10-K is kept, while a name that
has stopped filing quarterlies is dropped. A symbol with no stored financials at all
is never "stale" (nothing to age out); the no-data counter governs that case.

This module also hosts the financials DUE-DATE gate (financials_not_due) — the
opposite-direction check that defers fetching while the next statement cannot
exist yet (reporting cycle + FINANCIALS_REPORT_LAG_DAYS filing window), and the
EDGAR refresh gate (edgar_not_due): re-fetch SEC data only for a new filing.
"""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

from config import settings
from core.database import Database


def _older_than(stored, cutoff: date) -> bool:
    """True if a stored date value parses and falls strictly before `cutoff`."""
    if not stored:
        return False
    try:
        return pd.to_datetime(stored).date() < cutoff
    except (ValueError, TypeError):
        return False


def _quarters_before(ref: date, quarters: int) -> date:
    return (pd.Timestamp(ref) - pd.DateOffset(months=3 * quarters)).date()


def stale_by_max_date(
    db_path, table: str, column: str, max_age_days: int, candidates: list[str],
    last_fetched: dict[str, date],
) -> set[str]:
    """Generic frontier-age gate: candidates whose newest `column` was already too
    old at their last fetch (`last_fetched`, from fetch_status.last_fetched_dates).

    Used by BaseFetcher.stale_symbols for the single-stream case (e.g. OHLCV by
    `date`); `table`/`column` come from trusted fetcher class attributes. The
    financials rule has two streams (freq) and uses financials_stale instead.
    """
    cand = set(candidates)
    age = timedelta(days=max_age_days)
    with Database(db_path) as db:
        if not db.table_exists(table):
            return set()
        rows = db.query(f"SELECT symbol, MAX({column}) d FROM {table} GROUP BY symbol")
    return {
        s for s, d in rows.itertuples(index=False, name=None)
        if s in cand and s in last_fetched and _older_than(d, last_fetched[s] - age)
    }


def financials_not_due(candidates: list[str], source: str = "yfinance") -> set[str]:
    """Candidates whose NEXT financial statement cannot exist yet (due-date gate).

    The inverse of financials_stale: a statement cycle is ~91 days (quarterly) /
    365 days (annual), plus FINANCIALS_REPORT_LAG_DAYS for the SEC filing window.
    A symbol is deferred while EVERY stream it has on file is inside that window
    — fetching it would be guaranteed to find nothing new. It comes due again by
    itself once the window passes (deferral, not abandonment). Symbols with no
    stored financials are always due.

    Only the calling source's own rows count (fix list §30, 2026-12-05). Since
    2026-11 the EDGAR refresh adds each new SEC quarter as soon as it is filed,
    where Yahoo doesn't have it yet; counting those made Yahoo look current, so
    3,543 companies' Yahoo statements went unfetched from June to December
    (Monster: SEC quarters to 2026-09-30, Yahoo's stuck at 2026-03-31 and on the
    pre-split share basis).
    """
    cand = set(candidates)
    lag = settings.FINANCIALS_REPORT_LAG_DAYS
    q_cut = date.today() - timedelta(days=91 + lag)   # newest q before this -> due
    a_cut = date.today() - timedelta(days=365 + lag)  # newest annual before this -> due
    with Database(settings.FINANCIALS_DB) as db:
        if not db.table_exists("financials"):
            return set()
        rows = db.query(
            "SELECT symbol, freq, MAX(period_end) d FROM financials "
            "WHERE source = ? GROUP BY symbol, freq", [source]
        )
    latest: dict[str, dict[str, object]] = {}
    for s, freq, d in rows.itertuples(index=False, name=None):
        if s in cand and d:
            latest.setdefault(s, {})[freq] = d
    reported = _newest_reported_quarters(cand)
    not_due = set()
    for s, by_freq in latest.items():
        q, a = by_freq.get("quarterly"), by_freq.get("annual")
        q_due = q is not None and _older_than(q, q_cut)
        a_due = a is not None and _older_than(a, a_cut)
        # A quarter already REPORTED but not yet stored (fix list §7): due now, not
        # 136 days after the last quarter-end. 462 of 4,657 companies were a quarter
        # behind on 2026-11-12 (AAPL's Sep quarter, reported Oct 30).
        r = reported.get(s)
        newer_reported = (r is not None and q is not None
                          and _older_than(q, r - timedelta(days=_REPORTED_QUARTER_SLACK_DAYS)))
        if not q_due and not a_due and not newer_reported:
            not_due.add(s)
    return not_due


# Earnings-history quarter ends are real fiscal dates (AAPL 2026-09-27); stored
# quarters are snapped to month-end — this slack keeps them from looking "newer".
_REPORTED_QUARTER_SLACK_DAYS = 20


def split_since_fetch(candidates, last_fetched: dict[str, date]) -> set[str]:
    """Candidates with a real split after their last fetch (fix list §30).

    Yahoo restates a company's statement share counts and per-share values for a
    split only in a response fetched after it; rows fetched before stay on the old
    basis (Monster 2-for-1 on 2026-08-11: FY2025 984M diluted shares vs 1,958M
    outstanding). Such a symbol is due whatever the filing cycle says. Real splits
    only — a spin-off factor changes no count (`data_layer/split_events.py`).
    Symbols never fetched are left to the other gates.
    """
    from data_layer import split_events   # local: data_layer imports staleness early

    cand = {s for s in candidates if s in last_fetched}
    if not cand:
        return set()
    with Database(settings.OHLCV_DB) as db:
        ev = split_events.load_real(db, symbols=sorted(cand))
    if ev is None or ev.empty:
        return set()
    today = date.today()
    out = set()
    for s, d in zip(ev["symbol"], pd.to_datetime(ev["date"]).dt.date):
        if last_fetched[s] <= d <= today:   # a fetch on the ex-date may predate the restatement
            out.add(s)
    return out


def _newest_reported_quarters(candidates: set[str]) -> dict[str, date]:
    """{symbol: newest quarter with a reported EPS} from signals.db earnings history."""
    with Database(settings.SIGNALS_DB) as db:
        if not db.table_exists("earnings_surprise"):
            return {}
        rows = db.query("SELECT symbol, MAX(period_end) AS d FROM earnings_surprise "
                        "WHERE eps_actual IS NOT NULL GROUP BY symbol")
    out: dict[str, date] = {}
    for s, d in rows.itertuples(index=False, name=None):
        if s in candidates and d:
            try:
                out[s] = pd.to_datetime(d).date()
            except (ValueError, TypeError):
                continue
    return out


def edgar_not_due(candidates: list[str], last_fetched: dict[str, date]) -> set[str]:
    """Candidates EDGAR has nothing new to fetch for (the EDGAR refresh gate).

    EDGAR re-fetches a company only to pick up a NEW filing (its filed_date and
    the EDGAR-only columns, e.g. a bank's non_interest_expense). A company that
    EDGAR already fetched is due only when ALL of these hold:

      * it has SEC data at all (some stored row carries a `filed_date`) —
        otherwise it is not an XBRL filer and stays deferred;
      * its newest stored period (any source) has no `filed_date` yet;
      * that period ended at least FINANCIALS_REPORT_LAG_DAYS ago, so a filing
        can exist;
      * it is still inside EDGAR_REFRESH_WINDOW_DAYS of that period's end, or
        has not been tried since the filing could exist.

    Attempts are spaced by EDGARFinancials.lock_days (EDGAR_REFRESH_LOCK_DAYS).
    Never-fetched companies are always due. Companies whose rows were restored
    from backup (no filed_date anywhere) are never refreshed.
    """
    fetched = [s for s in candidates if s in last_fetched]
    if not fetched:
        return set()
    with Database(settings.FINANCIALS_DB) as db:
        if not db.table_exists("financials") or "filed_date" not in db.columns("financials"):
            return set()
        rows = db.query(
            "SELECT symbol, MAX(period_end) AS newest, "
            "MAX(CASE WHEN filed_date IS NOT NULL THEN period_end END) AS newest_filed "
            "FROM financials GROUP BY symbol"
        )
    info = {s: (n, f) for s, n, f in rows.itertuples(index=False, name=None)}
    today = date.today()
    lag = timedelta(days=settings.FINANCIALS_REPORT_LAG_DAYS)
    window = timedelta(days=settings.EDGAR_REFRESH_WINDOW_DAYS)
    not_due: set[str] = set()
    for s in fetched:
        newest, newest_filed = info.get(s, (None, None))
        if not newest or not newest_filed or newest == newest_filed:
            not_due.add(s)  # no SEC data, or the newest period already has its filing
            continue
        try:
            period = pd.to_datetime(newest).date()
        except (ValueError, TypeError):
            not_due.add(s)
            continue
        filing_possible = period + lag
        if today < filing_possible:
            not_due.add(s)  # too early: no filing can exist yet
        elif today > period + window and last_fetched[s] >= filing_possible:
            not_due.add(s)  # tried after the filing could exist; window has closed
    return not_due


def financials_stale(candidates: list[str], last_fetched: dict[str, date]) -> set[str]:
    """Candidate symbols whose stored financials streams have gone stale.

    Stale if, at the symbol's last fetch (`last_fetched`, for the calling
    fetcher), the newest quarterly period_end OR the newest annual period_end that
    exists was already older than its respective window (see module docstring).
    """
    cand = set(candidates)
    q_n = settings.FINANCIALS_QUARTERLY_STALE_QUARTERS
    a_n = settings.FINANCIALS_YEARLY_STALE_QUARTERS
    with Database(settings.FINANCIALS_DB) as db:
        if not db.table_exists("financials"):
            return set()
        rows = db.query(
            "SELECT symbol, freq, MAX(period_end) d FROM financials GROUP BY symbol, freq"
        )
    latest: dict[str, dict[str, object]] = {}
    for s, freq, d in rows.itertuples(index=False, name=None):
        if s in cand and d:
            latest.setdefault(s, {})[freq] = d
    stale = set()
    for s, by_freq in latest.items():
        ref = last_fetched.get(s)
        if ref is None:
            continue
        q_old = _older_than(by_freq.get("quarterly"), _quarters_before(ref, q_n))
        a_old = _older_than(by_freq.get("annual"), _quarters_before(ref, a_n))
        if q_old or a_old:
            stale.add(s)
    return stale
