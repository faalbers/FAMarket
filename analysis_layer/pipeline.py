"""
Analysis orchestrator (Topic 4.2 — FETCH / ANALYSIS PHASE DESIGN).

Runs the recalculation after a fetch:
  1. Load the Phase 1 DBs into pandas (symbols, quotes, financials, ohlcv, macro)
     — restricted to the subset symbols when one is given.
  2. Universe = symbols with is_active=True AND is_validated=True.
  3. Per symbol: metrics (+reconcile) · technical · intrinsic value.
  4. Subset runs only: merge with the existing analysis table — rows for subset
     symbols are replaced, every other symbol's row is kept as-is.
  5. Cross-symbol stages on the (merged) frame: peer comparisons, then category
     scores + Overall + rs_rank (added with the peers/scoring modules) — so on a
     subset run the ranks/medians still span the full stored universe.
  6. Database.replace() analysis.db — the frame (full or merged) becomes the table.
  7. Record analysis_meta: analyzed_at + prices_as_of + n_symbols.

Prices: each symbol's canonical price is the adj_close of the last completed
session (the OHLCV fetch already caps to it, so it's the latest stored date).

The Streamlit Fetch Control panel calls run_analysis() right after a fetch; it can
also be run standalone. `subset=[...]` recomputes only those symbols (dev testing)
and leaves the rest of analysis.db intact; without it, the classic full
clean-slate rebuild.

rs_rank needs each symbol's raw weighted trailing return, so that input is
persisted as the `rs_raw` column — on a subset run the un-recomputed rows feed
their stored rs_raw back into the universe-wide re-rank. Rows written before
rs_raw existed rank NaN until the next full run.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd

from config import settings
from core.database import Database
from core.logging_config import get_logger
from core import meminfo
from analysis_layer import _periods as P
from analysis_layer import metrics, technical, intrinsic_value, valuation_scenarios, peers, scoring
from analysis_layer import estimates as estimates_metrics
from analysis_layer import signals as signals_metrics
from analysis_layer import (benchmark_push, ffo, health, industry_rs, labels, price_quality,
                            sector_index, strength)
from config.industry_overrides import INDUSTRY_OVERRIDES
from data_layer import price_checks, split_events
from core.market_calendar import last_completed_session
from analysis_layer.screen_type import classify as classify_screen_type

log = get_logger("analysis")

TABLE = "analysis"
META_TABLE = "analysis_meta"

# Heartbeat cadence for the per-symbol loop — a "still alive" pulse on long full-
# universe runs without per-symbol noise. Small dev subsets never reach it.
_PROGRESS_EVERY = 500

# Identity columns carried alongside the computed metrics (symbol is the key).
# `screen_type` is the sector/industry-derived filtering group (standard / bank /
# insurance / reit / etf / …) — computed here so Filter/Output read one canonical value.
_IDENTITY = ["symbol", "name", "security_type", "screen_type", "sector", "industry",
             "country", "fund_family", "price"]


# Lower bound on the OHLCV window: rs_rank's 4 quarters × ~63 trading days + 1
# mark ≈ 253 trading days ≈ 365 calendar days, plus weekend/holiday slack.
_MIN_OHLCV_LOOKBACK_DAYS = 400

# Bar columns the analysis actually consumes (technical indicators + canonical
# price). `open` is unused; `dividends`/`splits` come from the sparse side reads.
_OHLCV_COLS = "symbol, date, high, low, close, adj_close, volume"


def _subset_clause(subset: list[str] | None) -> tuple[str | None, list[str] | None]:
    """SQL `symbol IN (…)` filter (clause, params) — (None, None) for a full run."""
    if not subset:
        return None, None
    return f"symbol IN ({', '.join('?' for _ in subset)})", list(subset)


def _load(subset: list[str] | None = None) -> dict[str, pd.DataFrame]:
    """Read every Phase 1 database needed by the analysis layer into pandas.

    With a subset, the per-symbol tables are read pre-filtered to those symbols
    (symbols.db and macro.db stay full — the universe gate needs the former, the
    latter has no symbol column).
    """
    out: dict[str, pd.DataFrame] = {}
    with Database(settings.SYMBOLS_DB) as db:
        out["symbols"] = db.read("symbols")
    where, params = _subset_clause(subset)
    for name, path in (("quotes", settings.QUOTES_DB), ("financials", settings.FINANCIALS_DB)):
        with Database(path) as db:
            out[name] = db.read(name, where=where, params=params)
    # Analyst estimates (forward growth / PEG / revision momentum). Optional — the
    # DB may not exist on a setup that never ran the estimates fetcher; read() over a
    # missing table/DB just yields an empty frame, which estimates.compute tolerates.
    with Database(settings.SIGNALS_DB) as db:
        out["estimates"] = db.read("estimates", where=where, params=params)
        # RAW earnings-surprise + ownership tables (analysis_layer/signals.py derives
        # the per-symbol metrics). Missing tables read back empty -> NaN metrics.
        out["earnings_surprise"] = db.read("earnings_surprise", where=where, params=params)
        out["ownership"] = db.read("ownership", where=where, params=params)
    with Database(settings.MACRO_DB) as db:
        out["macro"] = db.read("macro")
    fin = out["financials"]
    if not fin.empty and "period_end" in fin.columns:
        # One vectorized parse for the whole table; _periods.prepare() consumes it
        # instead of re-parsing period_end strings per symbol.
        fin["period_end_dt"] = pd.to_datetime(fin["period_end"], errors="coerce")
    out.update(_load_ohlcv(subset))
    return out


def _load_ohlcv(subset: list[str] | None = None) -> dict[str, pd.DataFrame]:
    """Date-floored OHLCV bars + full-history sparse dividend/split events.

    The full table (~70M rows at a 50k universe) balloons past physical RAM in
    pandas, but no indicator needs more than ~253 trading days — so only the
    trailing ANALYSIS_OHLCV_LOOKBACK_DAYS of bars are read. The two deep-history
    consumers — dividends (div_cagr_1y/3y/5y, streaks) and splits (EPS adjustment) —
    are event rows (a handful per symbol-year), read separately with NO floor.
    `ohlcv_first_date` (one row per symbol, MIN(date)) is a third deep-history
    side read — cheap aggregate, no bar data — feeding `history_years`.
    `date` is parsed to datetime64 once here, not per symbol in the loop.
    """
    empty = {"ohlcv": pd.DataFrame(), "dividends": pd.DataFrame(), "splits": pd.DataFrame(),
             "ohlcv_first_date": pd.DataFrame(), "price_flags": pd.DataFrame()}
    with Database(settings.OHLCV_DB) as db:
        if db.is_empty("ohlcv"):
            return empty
        lookback = settings.ANALYSIS_OHLCV_LOOKBACK_DAYS
        if lookback < _MIN_OHLCV_LOOKBACK_DAYS:
            log.warning("Analysis — ANALYSIS_OHLCV_LOOKBACK_DAYS=%d is below the %d-day "
                        "floor rs_rank needs; clamping to %d",
                        lookback, _MIN_OHLCV_LOOKBACK_DAYS, _MIN_OHLCV_LOOKBACK_DAYS)
            lookback = _MIN_OHLCV_LOOKBACK_DAYS
        last = db.query("SELECT MAX(date) AS d FROM ohlcv")["d"].iloc[0]
        cutoff = (pd.Timestamp(last) - pd.Timedelta(days=lookback)).strftime("%Y-%m-%d")
        sub_clause, sub_params = _subset_clause(subset)
        sub_sql = f" AND {sub_clause}" if sub_clause else ""
        sub_params = sub_params or []
        chunks = list(db.query(f"SELECT {_OHLCV_COLS} FROM ohlcv WHERE date >= ?{sub_sql}",
                               [cutoff, *sub_params], chunksize=2_000_000))
        out = {"ohlcv": pd.concat(chunks, ignore_index=True) if chunks else pd.DataFrame()}
        del chunks
        have = db.columns("ohlcv")
        out["dividends"] = (db.query("SELECT symbol, date, dividends FROM ohlcv "
                                     f"WHERE dividends > 0{sub_sql} ORDER BY symbol, date",
                                     sub_params)
                            if "dividends" in have else pd.DataFrame())
        # Real splits only — spin-off price factors are left out (fix list §32,
        # data_layer/split_events.py). Falls back to the raw column on a database
        # whose OHLCV hasn't been fetched since that table shipped.
        real = split_events.load_real(db, where_sql=sub_sql, params=sub_params)
        out["splits"] = (real if real is not None
                         else db.query("SELECT symbol, date, splits FROM ohlcv "
                                       f"WHERE splits != 0 AND splits != 1{sub_sql} "
                                       "ORDER BY symbol, date", sub_params)
                         if "splits" in have else pd.DataFrame())
        first_where = f" WHERE {sub_clause}" if sub_clause else ""
        out["ohlcv_first_date"] = db.query(
            f"SELECT symbol, MIN(date) AS first_date FROM ohlcv{first_where} "
            "GROUP BY symbol", sub_params)
        # Price flags overlapping the window (data_layer/price_checks.py) — a small
        # table, applied per symbol by price_quality.clean_window.
        out["price_flags"] = (db.query(
            f"SELECT symbol, \"check\", start_date, end_date FROM {price_checks.TABLE} "
            f"WHERE end_date >= ?{sub_sql}", [cutoff, *sub_params])
            if db.table_exists(price_checks.TABLE) else pd.DataFrame())
    for key, df in out.items():
        if df.empty:
            continue
        if key == "price_flags":
            df["start_date"] = pd.to_datetime(df["start_date"])
            df["end_date"] = pd.to_datetime(df["end_date"])
            continue
        date_col = "first_date" if key == "ohlcv_first_date" else "date"
        df[date_col] = pd.to_datetime(df[date_col])
    return out


def _events_by_symbol(events: pd.DataFrame, col: str) -> dict[str, pd.Series]:
    """{symbol -> datetime-indexed Series of event values} from a sparse frame."""
    if events.empty:
        return {}
    return {s: pd.Series(g[col].to_numpy(), index=pd.DatetimeIndex(g["date"]))
            for s, g in events.groupby("symbol", sort=False)}


def _secondary_lines(universe: pd.DataFrame, quotes: pd.DataFrame) -> set[str]:
    """Company second lines: no Yahoo market cap of their own, while another listing
    of the same company (`company_id`) has one — preferreds, units, warrants and
    foreign duplicates typed as stocks (36 Fannie Mae / Freddie Mac preferreds; 181
    lines on 2026-11-14). They get no market cap, price ratios or fair values: the
    company's figures on this line's price are wrong (fix list §17). ADRs are left
    out: an ADR is the US listing even when Yahoo omits its cap (WDS). A subset run
    only loads the subset's quotes, so it catches a second line only when the
    main listing is in the subset too."""
    if "company_id" not in universe.columns or quotes.empty or "marketCap" not in quotes.columns:
        return set()
    u = universe[["symbol", "company_id", "security_type"]].dropna(subset=["company_id"])
    mc = pd.to_numeric(quotes["marketCap"], errors="coerce").reindex(u["symbol"]).to_numpy()
    u = u.assign(has_mc=mc > 0)
    priced = set(u.loc[u["has_mc"], "company_id"])
    sec = u[~u["has_mc"] & u["company_id"].isin(priced) & (u["security_type"] != "adr")]
    return set(sec["symbol"])


# Annual fields the health check, Peer Strength and REIT FFO read (one table per symbol).
_ANNUAL_FIELDS = tuple(dict.fromkeys(health.FIELDS + strength.FIELDS + ffo.FIELDS))


def _in_peer_universe(security_type, quote, market_cap) -> bool:
    """The fixed set peer medians are taken over (fix list §19): a stock or ADR,
    listed on an exchange (Yahoo's exchange name is not "OTC Markets ..."), with a
    market cap of its own (so not a company second line, §17). 5,551 of 7,561
    stocks / ADRs on 2026-11-15. OTC rows are still compared against it."""
    if security_type not in ("stock", "adr") or quote is None:
        return False
    exch = quote.get("fullExchangeName")
    if not isinstance(exch, str) or not exch or exch.startswith("OTC"):
        return False
    return market_cap is not None and pd.notna(market_cap) and market_cap > 0


def _universe(symbols: pd.DataFrame, subset: list[str] | None) -> pd.DataFrame:
    """Active + validated symbols (Topic 8: the analysis processing gate).

    Indices are excluded outright: an index has no fundamentals, so every ratio,
    score and peer comparison computed for one is meaningless, and it lands in
    Filter/Output as a junk row. The is_active/is_validated flags do NOT catch
    them — `reassess_state` validates security_type "index" on a quote alone, so
    410 pre-validated indices (^AAPLCW, ^BOX15F27, ...) had leaked into
    analysis.db by 2026-08-15. Benchmark indices now carry OHLCV as well (see
    settings.BENCHMARK_SYMBOLS), which makes this gate load-bearing rather than
    just corrective — price history for charting must not become a screening row.

    Delisted symbols (`is_delisted = 1`) are excluded too.
    """
    df = symbols
    for flag in ("is_active", "is_validated"):
        if flag in df.columns:
            df = df[df[flag] == 1]
    # Price history stopped (symbols.mark_delisted, fix list §15): kept in
    # symbols.db with its history, but out of every ranking, peer group and screen.
    if "is_delisted" in df.columns:
        df = df[df["is_delisted"].fillna(0) != 1]
    if "security_type" in df.columns:
        df = df[df["security_type"] != "index"]
    if subset is not None:
        df = df[df["symbol"].isin(subset)]
    return df.reset_index(drop=True)


def _apply_industry_overrides(quotes: pd.DataFrame) -> pd.DataFrame:
    """Replace Yahoo's industry tag for the symbols in config/industry_overrides.py.

    Done once, on the quotes frame every industry consumer reads — the screen_type
    routing, peer groups and the sector index (fix list §25). quotes.db is untouched.
    """
    if quotes.empty or "industry" not in quotes.columns:
        return quotes
    hits = [s for s in INDUSTRY_OVERRIDES if s in quotes.index]
    if not hits:
        return quotes
    quotes = quotes.copy()
    quotes.loc[hits, "industry"] = [INDUSTRY_OVERRIDES[s] for s in hits]
    log.info("Analysis — industry overrides applied to %d symbols", len(hits))
    return quotes


def _risk_free(macro: pd.DataFrame) -> float:
    """Latest 10-year Treasury yield as an annual fraction (for the DCF)."""
    if macro.empty or "series" not in macro.columns:
        return settings.DCF_TERMINAL_GROWTH + settings.DCF_MIN_DISCOUNT_SPREAD
    s = macro[macro["series"] == "treasury_10y"].sort_values("date")
    return float(s["value"].iloc[-1]) / 100 if not s.empty else 0.04


def run_analysis(subset: list[str] | None = None) -> dict:
    """Recalculate analysis.db. Returns a run summary.

    Without a subset: full clean-slate rebuild of the whole universe. With one:
    only the subset is recomputed, merged into the existing table (their old rows
    replaced, everything else kept), and the cross-symbol stages re-run over the
    merged frame so ranks and peer medians stay universe-wide.
    """
    subset = list(subset) if subset else None  # treat [] like None (full run)
    data = _load(subset)
    universe = _universe(data["symbols"], subset)
    if universe.empty:
        log.warning("Analysis — no active+validated symbols; nothing to do")
        return {"symbols": 0}

    quotes = data["quotes"].set_index("symbol") if not data["quotes"].empty else pd.DataFrame()
    quotes = _apply_industry_overrides(quotes)
    financials, ohlcv = data["financials"], data.pop("ohlcv")
    risk_free = _risk_free(data["macro"])
    prices_as_of = ohlcv["date"].max().strftime("%Y-%m-%d") if not ohlcv.empty else None
    log.info("Analysis — %d symbols, prices as of %s, risk-free %.3f",
             len(universe), prices_as_of, risk_free)

    # Index the big frames ONCE by symbol — the per-symbol loop otherwise
    # re-scans the whole OHLCV table (millions of rows) on every iteration. One
    # groupby turns 38k full-frame boolean masks into O(1) pre-sorted slices.
    empty_ohlcv = ohlcv.iloc[0:0]
    ohlcv_by = ({s: g.sort_values("date") for s, g in ohlcv.groupby("symbol", sort=False)}
                if not ohlcv.empty else {})
    del ohlcv  # the groups copy the data; don't hold a second full frame alive
    div_by = _events_by_symbol(data.pop("dividends"), "dividends")
    split_by = _events_by_symbol(data.pop("splits"), "splits")
    fd = data.pop("ohlcv_first_date")
    first_date_by = (dict(zip(fd["symbol"], fd["first_date"])) if not fd.empty else {})
    pf = data.pop("price_flags")
    flags_by = ({s: g for s, g in pf.groupby("symbol", sort=False)} if not pf.empty else {})
    # Prepare each symbol's period frames ONCE (freq split + date index + sort);
    # the ~50 _periods calls per symbol then reduce to column lookups. Doing it
    # here moves ~2/3 of the old loop cost into one upfront pass.
    empty_fin = P.prepare(financials.iloc[0:0])
    fin_by = ({s: P.prepare(g) for s, g in financials.groupby("symbol", sort=False)}
              if not financials.empty and "symbol" in financials.columns else {})
    # Estimates: one row per (symbol, horizon) -> {symbol: frame indexed by horizon},
    # so the per-symbol lookup is O(1) (same pre-group pattern as the other panels).
    est = data.pop("estimates")
    est_by = ({s: g.set_index("horizon") for s, g in est.groupby("symbol", sort=False)}
              if not est.empty and "symbol" in est.columns else {})
    # Earnings-surprise (many rows/symbol) + ownership (one row/symbol), pre-grouped
    # O(1). `signals_asof` = the analysis vintage, so days_to_next_earnings is one
    # date diff against the last completed session (computed once, not per symbol).
    surp = data.pop("earnings_surprise")
    surp_by = ({s: g for s, g in surp.groupby("symbol", sort=False)}
               if not surp.empty and "symbol" in surp.columns else {})
    own = data.pop("ownership")
    own_by = ({s: g.iloc[0] for s, g in own.groupby("symbol", sort=False)}
              if not own.empty and "symbol" in own.columns else {})
    signals_asof = pd.Timestamp(last_completed_session())
    secondary = _secondary_lines(universe, quotes)

    reconcile: list = []
    rows: list[dict] = []
    health_pending: dict[str, health.Pending] = {}  # ordinary cos. waiting for their industry line
    n_universe = len(universe)
    for i, rec in enumerate(universe.itertuples(index=False), start=1):
        sym = rec.symbol
        fsym = fin_by.get(sym, empty_fin)
        # Flagged bad bars out BEFORE any price-based number (fix list §3, §20).
        osym, price_issues = price_quality.clean_window(ohlcv_by.get(sym, empty_ohlcv),
                                                        flags_by.get(sym))
        price = float(osym["adj_close"].iloc[-1]) if len(osym) else float("nan")
        quote = quotes.loc[sym] if sym in quotes.index else None
        # Computed up front (not after metrics.compute) so metrics.py can gate
        # concept-Standard-only metrics (e.g. quick_health_score) on it directly.
        sec = quote.get("sector") if quote is not None else None
        ind = quote.get("industry") if quote is not None else None
        sec_type = getattr(rec, "security_type", None)
        screen_type = classify_screen_type(sec_type, sec, ind)
        # regulatory is 0/1/NaN (NaN = not yet EDGAR-checked) -- NaN is truthy in
        # Python, so `bool(nan or 0)` would wrongly read "unknown" as "regulated".
        reg_raw = getattr(rec, "regulatory", None)
        regulated = bool(reg_raw) if pd.notna(reg_raw) else False

        m = metrics.compute(sym, fsym, quote, price,
                            dividends=div_by.get(sym), splits=split_by.get(sym),
                            as_of=(osym["date"].iloc[-1] if len(osym) else None),
                            screen_type=screen_type,
                            reconcile=reconcile,
                            risk_free=risk_free,
                            secondary_line=sym in secondary)
        # health check / peak check / dividend warning (fix list §21, Group H part 1)
        ctype = health.company_type(sec_type, ind)
        # one row per fiscal year, built once for the health check and Peer Strength
        ann = P.annual_table(fsym, _ANNUAL_FIELDS) if ctype else None
        hc, hp = health.assess(fsym, ctype, m, div_by.get(sym), split_by.get(sym), table=ann)
        if hp is not None:
            health_pending[sym] = hp
        # first price bar: per-share growth starts a year after it (pre-listing share counts)
        fd = first_date_by.get(sym)
        listed_from = pd.Timestamp(fd) if fd is not None and pd.notna(fd) else None
        hc.update(strength.measures(ann if ann is not None else pd.DataFrame(), ctype,
                                    split_by.get(sym), listed_from))
        t = technical.compute(sym, osym, first_date=first_date_by.get(sym))
        iv = intrinsic_value.compute(sym, fsym, quote, price, m, risk_free,
                                      screen_type=screen_type, regulated=regulated)
        vs = valuation_scenarios.compute(sym, fsym, quote, price, m, risk_free, iv,
                                          screen_type=screen_type, regulated=regulated)
        est_m = estimates_metrics.compute(sym, est_by.get(sym), forward_pe=m.get("forward_pe"))
        sig_m = signals_metrics.compute(sym, surp_by.get(sym), own_by.get(sym), asof=signals_asof)
        hc.update(labels.compute(ann, ctype, m, est_m, split_by.get(sym),  # labels (§21)
                                 history_years=t.get("history_years", float("nan")),
                                 listed_from=listed_from))
        hc.update(ffo.compute(ann, ctype))  # REIT payout on FFO (§21 part 3c)
        # Fund provider/sponsor — funds only (NULL for stocks). Filtered as a
        # classification value on the Filter page; lives only in quotes.db, so it
        # must be copied into the analysis row to be screenable (no cross-DB joins).
        fund_family = quote.get("fund_family") if quote is not None else None
        # Company HQ country (yfinance asset profile) -- operating companies only;
        # NULL for ETFs/mutual funds, which carry no HQ. Copied in for the same
        # reason as fund_family: it lives in quotes.db and there are no cross-DB joins.
        country = quote.get("country") if quote is not None else None
        rows.append({
            "symbol": sym,
            "name": getattr(rec, "name", None),
            "security_type": sec_type,
            "screen_type": screen_type,
            "sector": sec,
            "industry": ind,
            "country": country,
            "fund_family": fund_family,
            "price": price,
            "price_issues": price_issues,
            # raw weighted return -> universe-ranked into rs_rank in scoring; kept
            # in the table so subset runs can re-rank the un-recomputed rows too
            "rs_raw": technical.relative_strength_raw(osym),
            # peer-median reference set (§19), stored so subset runs keep it
            "peer_universe": int(_in_peer_universe(sec_type, quote, m.get("market_cap"))),
            **{k: v for k, v in m.items() if not k.startswith("_")},  # private keys stay in memory
            **hc, **t, **iv, **vs, **est_m, **sig_m,
        })
        if i % _PROGRESS_EVERY == 0:
            log.info("Analysis — per-symbol metrics %d/%d (%d to go)…",
                     i, n_universe, n_universe - i)

    df = pd.DataFrame(rows)
    n_recomputed = len(df)
    if subset is not None:
        df, prices_as_of = _merge_existing(df, subset, prices_as_of)
    df = _order_columns(df)

    # -- cross-symbol stages --------------------------------------------------- #
    df = health.finalize(df, health_pending)  # industry debt lines for ordinary companies
    df = strength.compute(df)                 # Peer Strength (needs peer_universe, piotroski)
    # relative strength vs the industry ETF (§21 part 4); full runs rebuild the map
    df, bench_map = industry_rs.run(df, quotes, first_date_by, prices_as_of, subset)
    log.info("Analysis — peer comparisons across %d symbols…", len(df))
    df = peers.compute(df)
    log.info("Analysis — scoring (ranks + category scores)…")
    syms = data["symbols"]
    series_ids = (syms.set_index("symbol")["series_id"].dropna()
                  if "series_id" in syms.columns else None)
    df = scoring.assign_rank_universe(df, series_ids)  # fixed ranking universe (§18)
    df = scoring.compute(df)  # rs_rank, category scores, overall_score

    log.info("Analysis — writing analysis.db…")
    _write(df, prices_as_of)
    if bench_map is not None:
        industry_rs.write_map(bench_map)
    if subset is None:
        _save_score_history(df, prices_as_of)
    _log_reconcile(reconcile, n_recomputed)
    log.info("analysis.db — %d symbols (%d recomputed), %d columns written",
             len(df), n_recomputed, df.shape[1])

    # Sector / sub-industry index series — universe-wide, so full runs only. Built
    # from the panels already in memory; isolated in try/except so a failure here
    # never discards the analysis.db write that just succeeded.
    index_summary: dict | None = None
    if subset is None:
        try:
            log.info("Analysis — building sector/industry indices…")
            company_ids = (dict(zip(universe["symbol"], universe["company_id"]))
                           if "company_id" in universe.columns else {})
            index_summary = sector_index.build_and_write(
                universe["symbol"].tolist(), quotes, financials, ohlcv_by, prices_as_of,
                company_ids=company_ids)
        except Exception:
            log.exception("Sector/industry index build failed; analysis.db is unaffected")
        # Hand the fresh indices to FAPortfolio's GitHub Track — only after a build
        # that actually wrote rows. Off unless BENCHMARK_PUSH_ENABLED; never raises.
        if index_summary and index_summary.get("rows"):
            benchmark_push.push_after_analysis()

    ram = meminfo.peak_ram_summary()
    if ram:
        log.info("Analysis — %s", ram)

    return {"symbols": len(df), "recomputed": n_recomputed, "columns": df.shape[1],
            "reconcile_divergences": len(reconcile), "prices_as_of": prices_as_of,
            "indices": index_summary}


def _merge_existing(df: pd.DataFrame, subset: list[str],
                    prices_as_of: str | None) -> tuple[pd.DataFrame, str | None]:
    """Subset run: splice the recomputed rows into the stored analysis table.

    Every stored row whose symbol is in the subset is dropped — replaced by its
    fresh row, or removed outright if the symbol no longer passes the universe
    gate — and all other rows are kept untouched. The cross-symbol stages then
    run over this merged frame, so peer medians, percentile scores and rs_rank
    are recomputed universe-wide (rs_rank via the persisted rs_raw column; rows
    written before rs_raw existed rank NaN until the next full run).
    prices_as_of becomes the newer of the two vintages.
    """
    with Database(settings.ANALYSIS_DB) as db:
        existing = db.read(TABLE)
        meta = db.read(META_TABLE)
    if existing.empty:
        return df, prices_as_of
    kept = existing[~existing["symbol"].isin(subset)]
    log.info("Analysis — subset run: %d fresh rows merged with %d kept rows "
             "(%d replaced/removed)", len(df), len(kept), len(existing) - len(kept))
    if not meta.empty and "prices_as_of" in meta.columns:
        prev = meta["prices_as_of"].iloc[-1]
        if prev is not None and (prices_as_of is None or str(prev) > prices_as_of):
            prices_as_of = str(prev)
    return pd.concat([kept, df], ignore_index=True), prices_as_of


def _order_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Identity columns first, then everything else in stable insertion order."""
    ident = [c for c in _IDENTITY if c in df.columns]
    return df[ident + [c for c in df.columns if c not in ident]]


def _write(df: pd.DataFrame, prices_as_of: str | None) -> None:
    meta = pd.DataFrame([{
        "analyzed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "prices_as_of": prices_as_of,
        "n_symbols": len(df),
        **scoring.universe_sizes(df),  # rank_universe_company / _fund / … (§18)
    }])
    with Database(settings.ANALYSIS_DB) as db:
        db.replace(TABLE, df)
        db.replace(META_TABLE, meta)


_HISTORY_COLS = ("security_type", "price", "rank_universe", "value_score", "quality_score",
                  "growth_score", "momentum_score", "income_score", "overall_score")


def _save_score_history(df: pd.DataFrame, prices_as_of: str | None) -> None:
    """Keep one snapshot of the scores per full run in score_history.db (fix list
    §18), so their accuracy can be checked later: later returns per score decile.
    Rows with no score at all are skipped. A rerun on the same price date replaces
    that date's snapshot. Never fails the analysis."""
    if not prices_as_of:
        return
    try:
        cols = [c for c in _HISTORY_COLS if c in df.columns]
        scores = [c for c in cols if c.endswith("_score")]
        snap = df.loc[df[scores].notna().any(axis=1), ["symbol", *cols]].copy()
        snap.insert(0, "as_of", prices_as_of)
        with Database(settings.SCORE_HISTORY_DB) as db:
            db.replace_by("score_history", snap, key="as_of")
        log.info("score_history.db — %d rows for %s", len(snap), prices_as_of)
    except Exception:
        log.exception("Score history snapshot failed; analysis.db is unaffected")


def _log_reconcile(reconcile: list, n_symbols: int) -> None:
    """One summary line for the compute-vs-yfinance divergences (no per-row noise)."""
    if not reconcile:
        log.info("Reconciliation — no divergences > %.0f%%", settings.RECONCILE_TOLERANCE_PCT * 100)
        return
    rdf = pd.DataFrame(reconcile)
    by_metric = rdf["metric"].value_counts().to_dict()
    log.info("Reconciliation — %d divergences > %.0f%% across %d/%d symbols; by metric: %s",
             len(rdf), settings.RECONCILE_TOLERANCE_PCT * 100,
             rdf["symbol"].nunique(), n_symbols, by_metric)
