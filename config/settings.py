"""
Central configuration for all NON-SENSITIVE settings.

API keys never live here — they live in `.env` (see `.env.template`).
This file holds the committed DEFAULTS for everything the Settings page in the
Streamlit UI is allowed to edit: file paths, batch sizes, rate limits, scoring
weights, indicator parameters, etc. Keep it a plain module of module-level
constants.

The UI no longer rewrites this file. It saves only the CHANGED keys to a
gitignored, machine-local override (`settings.local.json`, see
`config/settings_overrides.py`); the bottom of this module lays those overrides
on top of the defaults at import time. Hand-edit a default here (committed) or the
override file (local-only). Updated 2026-06-12 — replaced the previous in-place
AST rewrite of this file (config/settings_io.py).

Roadmap references: Topic 3.4 (config split + override model), Topic 4.4 (scoring
weights), Topic 4.2 (indicator params), Topic 9 (logging / fetch locks).
"""

from __future__ import annotations

from pathlib import Path

# --------------------------------------------------------------------------- #
# Paths
# --------------------------------------------------------------------------- #
# Project root = parent of the config/ package.
BASE_DIR: Path = Path(__file__).resolve().parent.parent

# Single knob for where all SQLite databases live, plus one path per database.
DB_DIR: Path = BASE_DIR / "databases"
SYMBOLS_DB: Path = DB_DIR / "symbols.db"
QUOTES_DB: Path = DB_DIR / "quotes.db"
OHLCV_DB: Path = DB_DIR / "ohlcv.db"
FINANCIALS_DB: Path = DB_DIR / "financials.db"
ANALYSIS_DB: Path = DB_DIR / "analysis.db"
MACRO_DB: Path = DB_DIR / "macro.db"
INDICES_DB: Path = DB_DIR / "indices.db"  # sector / sub-industry index level series
SIGNALS_DB: Path = DB_DIR / "signals.db"  # yfinance per-symbol signals: estimates + earnings_surprise + ownership
SCORE_HISTORY_DB: Path = DB_DIR / "score_history.db"  # one snapshot of the scores per full run (fix list §18)

# Rotating backups of every .db file, taken before each fetch run.
BACKUP_DIR: Path = BASE_DIR / "backups"
BACKUP_VERSIONS: int = 5  # keep _1 (newest) .. _5 (oldest); _5 is dropped each run

# Logs (terminal + file). The log is rolled once per fetch run: the prior run is
# archived into BACKUP_DIR as a rotating versioned backup (famarket_1.log ..
# famarket_5.log, same scheme as the databases) — see roll_log(). Empty logs aren't
# backed up.
LOG_DIR: Path = BASE_DIR / "logs"
LOG_FILE: Path = LOG_DIR / "famarket.log"   # the run log (fetch/analysis) — rolled per run
# The Streamlit app logs HERE, never to the run log. The fetch runs as its own
# detached process and owns famarket.log (it rolls it at the start of each run);
# if the app also held famarket.log open, that roll's unlink() would fail on Windows
# (WinError 32 — file in use). Keeping the app on its own file removes that conflict.
APP_LOG_FILE: Path = LOG_DIR / "app.log"
LOG_LEVEL: str = "INFO"

# Detached-fetch lifecycle state (the fetch runs as its own OS process so it
# survives closing the app — see data_layer/run_state.py + data_layer/launcher.py).
# STATE_DIR holds tiny machine-local control files (gitignored):
#   - fetch_run.json : run lifecycle + summary, the single source of truth for
#     "is a fetch running" across processes/app restarts.
#   - fetch_stop.flag: a cross-process Stop request (cancel.py writes/reads it).
# FETCH_CONSOLE_LOG captures the detached process's stdout/stderr for the rare
# crash that happens before logging is set up (the run itself logs to LOG_FILE).
STATE_DIR: Path = BASE_DIR / "state"
FETCH_RUN_STATE_FILE: Path = STATE_DIR / "fetch_run.json"
FETCH_STOP_FILE: Path = STATE_DIR / "fetch_stop.flag"
FETCH_CONSOLE_LOG: Path = LOG_DIR / "fetch_console.log"
# Summary-level format; timestamp prefix on every entry (Topic 9.3).
LOG_FORMAT: str = "%(asctime)s [%(name)s] %(levelname)s %(message)s"
LOG_DATEFMT: str = "%Y-%m-%d %H:%M:%S"

# User-managed file collections (paths configurable from the Settings page).
FILTERS_DIR: Path = BASE_DIR / "filters"        # .filt files (saved filter sets)
# One shared folder for all "selection" files (ui/selection_io): symbol sets (.syms)
# and parameter/column sets (.prms). The suffix distinguishes the kind.
SELECTIONS_DIR: Path = BASE_DIR / "selections"

# Email sending (Utilities ▸ Email a symbol selection). Non-sensitive SMTP config;
# the username + password are secrets and live in .env (SMTP_USER / SMTP_PASSWORD,
# see config/secrets.py + .env.template). Defaults target Gmail — change HOST/PORT
# for another provider. Port 587 = STARTTLS (SMTP_USE_TLS), 465 = implicit SSL.
SMTP_HOST: str = "smtp.gmail.com"
SMTP_PORT: int = 587
SMTP_USE_TLS: bool = True
EMAIL_FROM: str = ""   # sender address; blank falls back to SMTP_USER from .env

# Per-parameter scoring RULES (heatmap coloring / future scoring). A dedicated JSON
# file (like the .filt filter sets) holding the user's edits on top of the committed
# defaults in analysis_layer/scoring_rules.py. Delete it to reset rules to defaults.
SCORING_RULES_PATH: Path = BASE_DIR / "scoring_rules.json"

# Saved filter-run results (Topic 6): each Run Filter writes one parquet (rows) +
# json (metadata) pair here, so every run opens in its own browser tab at
# /output?run=<id> and survives app restarts. Newest N kept, pruned on each save.
OUTPUT_RUNS_DIR: Path = BASE_DIR / "results"
OUTPUT_RUNS_KEEP: int = 20

# Generated PDF reports (the report pipeline — core/pdf.py + reporting/). Every
# report a screen requests is written here as a timestamped .pdf; newest N kept,
# pruned on each save (same scheme as OUTPUT_RUNS / core/backup.py). A data
# directory like the rest: override REPORTS_DIR in settings.local.json to relocate.
REPORTS_DIR: Path = BASE_DIR / "reports"
REPORTS_KEEP: int = 50

# Per-symbol AI news reports (the Charts news "Generate AI news reports" action):
# one <symbol>_ai_news_report.md per symbol, scraped article text in plain markdown
# for an AI to read. Overwritten each run (no count cap). Machine-local / gitignored.
AI_NEWS_REPORTS_DIR: Path = BASE_DIR / "ai_news_reports"
ARTICLE_SCRAPE_TIMEOUT: int = 20   # per-article HTTP timeout (seconds)
# When a direct article fetch comes back empty (JS shell / light bot-block), retry
# via the Jina Reader proxy (data_layer/news.fetch_article). Recovers many free pages
# a plain fetch can't, but sends the article URL to a third party — set False to stay
# fully local (direct fetch only). Won't crack true paywalls either way.
ARTICLE_SCRAPE_USE_JINA: bool = True
# Jina Reader boilerplate control. X-Remove-Selector drops these page elements
# (nav/ads/footer/related) before extraction — deterministic and keeps the FULL
# article (e.g. an IBD page 38k -> ~8k chars). Set "" to disable.
JINA_READER_REMOVE_SELECTOR: str = (
    "header,footer,nav,aside,form,.related,.newsletter,.ad,.ads,.advertisement,figure,iframe"
)
# Optional Jina extraction engine. "readerlm-v2" uses Jina's reader language model
# for the cleanest main-text (~4k chars) BUT is non-deterministic and can truncate
# the article on some runs — so it's OFF by default. "" = Jina's default engine.
JINA_READER_ENGINE: str = ""

# Filter page — categorical multi-pick. A filter column with few distinct values is
# offered as a searchable multi-pick list ("is any of" / "is none of") instead of a
# free-text/number box. Two caps so continuous numerics stay range filters:
#   - text/classification columns (sector, industry, fund_family, trend, …)
#   - numeric columns — small, so 0-100 scores / 1-99 ranks keep >, <, between and
#     only tiny numeric enums (e.g. bb_squeeze 0/1, 1-10 risk scores) become lists.
FILTER_CATEGORICAL_MAX_UNIQUE: int = 100
FILTER_CATEGORICAL_MAX_UNIQUE_NUMERIC: int = 12

# UI-saved setting overrides (gitignored, machine-local). Holds ONLY the keys the
# Settings page changed from the defaults above; applied on top at the bottom of
# this module. Lives at the project root for now — the "Standalone executable"
# Future Idea (ROADMAP) will relocate writable paths like this to a user-data dir.
SETTINGS_OVERRIDES_PATH: Path = BASE_DIR / "settings.local.json"

# --------------------------------------------------------------------------- #
# Fetch behaviour
# --------------------------------------------------------------------------- #
# A successful (symbol, fetcher) fetch is locked for this many days; the weekly
# Friday cadence naturally falls outside the window so normal runs refetch.
FETCH_LOCK_DAYS: int = 4

# --------------------------------------------------------------------------- #
# Fetch viability / abandonment (data_layer/fetch_status.py + staleness.py)
# --------------------------------------------------------------------------- #
# Policy: a (symbol, fetcher) pair is ABANDONED — skipped on normal runs — when it
# stops producing fresh data. Two probes implement that one idea:
#   * strike probe    — for symbols that return NOTHING (no date to age).
#   * staleness probe — for symbols that return only OLD data (a frontier to age).
# This switch (NOT the 5-day lock) governs the whole viability policy — abandonment,
# staleness, and the financials due-date gate. Turn it off to make one run touch
# every symbol regardless of viability; data returning resets the probes. The 5-day
# lock is separate (respect_lock) and gates only the fetch cadence.
FETCH_ABANDONMENT_ENABLED: bool = True

# Strike probe: after this many actual fetches that return no data, the pair is
# abandoned. The counter resets the moment data is returned (a relisted symbol
# recovers).
MAX_NO_DATA_FETCHES: int = 4

# Staleness probe: skip a symbol whose newest STORED value was already older than
# the window at its LAST FETCH (not today — a long break between runs must not age
# healthy symbols out; changed 2026-11-08). Self-perpetuating for genuinely stale
# symbols — the stored date can't advance while skipped.
OHLCV_STALE_WEEKS: int = 4                     # newest OHLCV date older than this
# Re-check instead of giving up for good (2026-11-12, fix list §15): a symbol the
# abandonment gates skip (prices stale, or repeated no-data answers) is still
# price-fetched once every OHLCV_RECHECK_DAYS while its newest stored bar is within
# RECHECK_WINDOW_DAYS; a switched-off symbol (is_active = 0) is switched back on for
# one attempt on the same cadence while it was deactivated within that window.
# Yahoo drops weeks of bars for many symbols at once (150 symbols missing
# 2026-10-02..11-06), so a permanent give-up after 4 weeks lost live symbols.
OHLCV_RECHECK_DAYS: int = 30
RECHECK_WINDOW_DAYS: int = 183
# Warn in the run log when this many symbols are newly marked delisted with the
# same last bar date — the fingerprint of a Yahoo outage (or a fund-family closure).
DELISTED_BURST_WARN: int = 25
FINANCIALS_QUARTERLY_STALE_QUARTERS: int = 2   # newest quarterly period_end older than this
FINANCIALS_YEARLY_STALE_QUARTERS: int = 6      # newest annual period_end older than this

# Financials due-date gate: defer a symbol while its NEXT statement cannot exist
# yet — newest quarterly period_end + ~91 days (annual-only: + 365 days) + this
# lag. The lag covers the SEC filing window (a 10-Q is due 40-45 days after the
# quarter ends). Deferral, not abandonment: the symbol comes due again on its
# own. A viability gate — governed by FETCH_ABANDONMENT_ENABLED, not the 5-day lock.
FINANCIALS_REPORT_LAG_DAYS: int = 45

# EDGAR refresh (2026-11-11). EDGAR was a one-time backfill; it now also supplies
# columns Yahoo never has (filed_date, non_interest_expense), so it re-fetches a
# company to pick up each NEW filing: when its newest stored period has no
# filed_date yet and is at least FINANCIALS_REPORT_LAG_DAYS old. Tries at most
# every EDGAR_REFRESH_LOCK_DAYS, and stops trying EDGAR_REFRESH_WINDOW_DAYS after
# the period ended (a 10-K can take 90 days; a foreign filer's quarters never
# reach XBRL). Viability gate — governed by FETCH_ABANDONMENT_ENABLED.
EDGAR_REFRESH_LOCK_DAYS: int = 30
EDGAR_REFRESH_WINDOW_DAYS: int = 120

# Price history window pulled on EVERY OHLCV fetch, not just the first (renamed
# from OHLCV_INITIAL_YEARS 2026-08-15). Each fetch fully replaces the symbol's
# stored rows over this window, so it defines the entire depth of ohlcv.db.
# Raising it deepens history on the next fetch; LOWERING it discards the
# difference, since rows outside the window are deleted rather than kept stale.
OHLCV_HISTORY_YEARS: int = 30

# yfinance price repair, ONLY for a symbol whose adj_close comes back broken
# (<= 0 or above the close) — 2026-11-12, fix list §3. Foreign-currency dividends
# drove adj_close negative on ~80 OTC lines; repair rebuilds them. Not run on
# healthy symbols: there it deleted real dividends (CRH, QQQ, DNP). The repaired
# series is kept only if clean, with dividends on the same dates (amounts may be
# corrected: 100x unit mix-ups) and no fewer bars. Needs
# scikit-learn; its requests are paced inside the yfinance rate limit.
OHLCV_REPAIR_ENABLED: bool = True

# Price checks after each OHLCV fetch (data_layer/price_checks.py -> ohlcv.db
# `price_flags`, 2026-11-12, fix list §3/§20). A one-day move of this ratio or
# more either way is a bad print (it reverses next day) or a level shift (it stays:
# unrecorded reverse split, old + new company, or a real collapse — flagged only).
# A run of this many bars with an
# unchanged close and zero volume is "stale" — carried, not traded. The analysis
# drops / works around flagged bars (analysis_layer/price_quality.py).
OHLCV_PRICE_BREAK_RATIO: float = 10.0
OHLCV_STALE_RUN_DAYS: int = 10

# Market indices that DO get price history (2026-08-15). Indices are otherwise
# excluded from fetching entirely — orchestrator.load_fetch_universe() drops
# security_type == "index" — because they carry no fetchable fundamentals. Price
# history is the exception: these are the benchmarks worth charting against.
#
# An ALLOW-LIST, not a blanket un-exclusion: of the ~13.4k index symbols Polygon
# discovers, only a handful have real history on Yahoo. The rest (e.g. ^NQAULC,
# ^DWCBSS) return a single bar for today, so fetching them all would cost hours
# per run to store thousands of one-row symbols.
#
# Fetched via load_ohlcv_universe(), which adds these to the OHLCV step ONLY —
# never to the shared universe, since YFinanceQuotes applies to ALL types and a
# quote alone is enough to mark an index is_validated (see reassess_state), which
# would pull it into the analysis universe.
#
# Use ^GSPC, NOT ^SPX: they are the same series under two tickers (verified
# identical closes). symbols.db carries Polygon's ^SPX, but ^GSPC is the
# Yahoo-canonical name. ^GSPC and ^IXIC aren't in symbols.db at all — harmless,
# the rows are built from this constant and fetch_status has no FK to symbols.
#
# NOT the SPDR sector ETFs (XLK, XLF, XLRE, ...): those are security_type "etf",
# already in the shared universe, and already fully fetched. Adding them here
# would fetch them twice a run and mislabel their security type.
# Symbol -> display name. The name seeds the symbols.db row for any benchmark
# discovery never found (see symbols.ensure_benchmark_symbols), so every symbol
# holding price data also has an identity row to label a chart with.
BENCHMARK_SYMBOLS: dict[str, str] = {
    "^GSPC": "S&P 500",
    "^IXIC": "NASDAQ Composite",
    "^DJI": "Dow Jones Industrial Average",
    "^NDX": "NASDAQ-100",
    "^RUT": "Russell 2000 Index",
    "^VIX": "Cboe Volatility Index",
    "^TNX": "Cboe Interest Rate 10 Year T Note",
    "^IRX": "Cboe Short-Term Interest Rate Index",
}

# OHLCV recency window for validation: a symbol whose newest OHLCV bar is older
# than this fails the "recent data" check in reassess_state (is_validated=False)
# and so drops out of the analysis universe. (Distinct from the staleness probe
# above, which stops *fetching* a stale symbol.)
OHLCV_INACTIVE_AFTER_WEEKS: int = 8

# Fetch-time validity check for the Yahoo silent-truncation bug (see
# dev_docs/Yfinance_History_Truncation_Issue.md): a fetch can return far fewer
# rows than a symbol's known trading history without raising an exception.
# Detected by comparing the returned row count against the rows this symbol
# ALREADY has stored in the same window (skipped when there's no prior data to
# compare against — e.g. a symbol's first-ever fetch). Since OHLCV moved to full
# per-symbol replace (2026-08-15) this also GATES the destructive write: a symbol
# under the coverage threshold is upserted instead of replaced, so a truncated
# response keeps the stored history rather than deleting it. The symbol still
# retries on the normal fetch cadence.
OHLCV_VALIDITY_CHECK_ENABLED: bool = True
OHLCV_VALIDITY_MIN_COVERAGE_PCT: float = 0.5   # flag if returned/stored bars < this
# Below this many stored bars the ratio above carries no signal, so the flag is
# recorded as "thin" rather than as truncation worth retrying. Money-market
# funds, rights and warrants sit here: Yahoo only ever serves ONE bar for them,
# so their stored series is whatever has accumulated one fetch at a time, and
# "1 returned vs 12 stored" is normal rather than a fault. The write gate still
# applies — that upsert fallback is exactly what lets those bars accumulate.
OHLCV_VALIDITY_MIN_BASELINE_BARS: int = 30

# Default batch size for batched API fetches (per-API overrides below).
DEFAULT_BATCH_SIZE: int = 100

# Per-API rate limits: (max_calls, period_seconds). Tune with the rate-limit
# testing utility (Topic 2.3) and store the safe ceiling here.
#
# NOTE: the throttle counts one slot per `fetch_one` (per SYMBOL), not per real
# HTTP request — see base.py. A single fetch_one may make several Yahoo requests
# (one per cached quoteSummary group), so the real load ≈ limit × requests-per-
# symbol. The heaviest yfinance fetcher, YFinanceFinancials (~6 requests/symbol ≈
# 600 req/min at 100/60), runs safely here and sets the proven envelope: a new
# yfinance fetcher making ≤6 requests/symbol needs no rate change. See the per-
# property request-group map in dev_docs/yfinance_request_groups.md.
RATE_LIMITS: dict[str, tuple[int, int]] = {
    "yfinance": (100, 60),  # tested safe by Frank (per-symbol; see note above)
    "polygon": (5, 60),    # free tier: 5 req/min
    "fmp": (250, 86400),   # free tier: ~250 req/day
    "fred": (120, 60),
    "etrade": (10, 1),
    "edgar": (9, 1),       # SEC fair-access policy: max ~10 req/sec
    "finviz": (3, 1),      # on-demand news scrape; gentle 3/sec avoids IP blocks
    "article_scrape": (10, 1),  # AI news report: polite article-page fetch throttle
    "jina_reader": (15, 60),    # Jina Reader fallback; free no-key tier is ~20/min
}

# Retry policy for tenacity (auto-retry on transient API failure).
RETRY_MAX_ATTEMPTS: int = 3
RETRY_WAIT_SECONDS: float = 2.0

# --------------------------------------------------------------------------- #
# Analysis — indicator parameters (Topic 4.2)
# --------------------------------------------------------------------------- #
MOVING_AVERAGES: tuple[int, ...] = (50, 150, 200)
RSI_PERIOD: int = 14
MACD_FAST, MACD_SLOW, MACD_SIGNAL = 12, 26, 9
MACD_CROSSOVER_PERSIST_DAYS: int = 5
BOLLINGER_PERIOD: int = 20
BOLLINGER_STD: float = 2.0
ATR_PERIOD: int = 14
VOLUME_AVG_PERIOD: int = 20
RS_RANK_MIN_HISTORY_DAYS: int = 252  # NULL rs_rank below this

# Daily price history loaded by run_analysis(), in CALENDAR days back from the
# newest stored bar. Indicators need at most ~253 trading days (rs_rank is the
# deepest), so ~2 years is generous. Dividends and splits are side-read in full
# regardless, so deep-history metrics (div_cagr_1y/3y/5y, EPS split-adjust) are
# unaffected. The pipeline clamps low values so rs_rank never loses its window.
# RAISE THIS if a metric is ever added that needs deeper *price* history (e.g.
# 5y price CAGR, historical P/E bands). RAM scales ~linearly with it: +365 days
# ≈ +8.5M loaded rows at a 50k-symbol universe.
ANALYSIS_OHLCV_LOOKBACK_DAYS: int = 730

# Peak detection (scipy.signal.find_peaks) — calibrated via the in-UI tool.
PEAK_PROMINENCE: float = 0.05  # placeholder; tune in calibration tool
PEAK_DISTANCE: int = 20        # min trading days between detected peaks

# Growth metric windows (years); gated until enough history exists.
GROWTH_WINDOWS_YEARS: tuple[int, ...] = (1, 3, 5)
# Annual points used for the polyfit trend stats (residual vol %, R², CV); the
# series is truncated to its last N years so the consistency measure reflects
# recent behaviour rather than deep EDGAR history.
GROWTH_TREND_YEARS: int = 5
# Pre-launch years (2026-12-06): leading years whose revenue is under this share of
# the newest year's are left out of the revenue growth stats and the margin
# statistics — a growth rate from ~0 means nothing (IonQ 2020 $0, Rivian 2021 $55M
# beside $5.4B). Only LEADING years: a later collapse (Carnival 2021, 7%) stays.
PRE_REVENUE_SHARE: float = 0.02

# Sector / sub-industry index (analysis_layer/sector_index.py) — daily base-100
# level series per Yahoo sector and 'sector | industry', SPDR Select Sector formula.
# Built on full analysis runs from the panels already loaded; written to INDICES_DB.
INDEX_FIELD: str = "adj_close"            # 'adj_close' total return | 'close' price return
# Liquidity floor: drop names whose average daily dollar volume (adj_close*volume)
# over the trailing window is below this, so illiquid/penny names can't distort a
# group's index (mutual-fund flat-NAV series are removed for free). Set 0 to disable.
# Checked twice: on today's data for membership, and at every quarterly rebalance on
# the data of that time (close*volume, split-invariant) for weighting.
INDEX_MIN_AVG_DOLLAR_VOLUME: float = 1_000_000.0
INDEX_LIQUIDITY_WINDOW_DAYS: int = 63     # trailing bars for the dollar-volume average
INDEX_MIN_INDUSTRY_MEMBERS: int = 3       # skip 'sector | industry' groups smaller than this
# Price-break guard: a constituent whose price changes more than this factor in one
# day (up or down) is treated as a data break / corporate action (unadjusted reverse
# split, bankruptcy re-listing), not a move — that day counts as 0% for it and the
# index carries on from its new price. Real liquid stocks practically never move 10x
# in a day (TRON's real +534% on 2025-06-16 stays in). Set 0 to disable.
INDEX_PRICE_BREAK_RATIO: float = 10.0
# Liquidity-ratio guard (S&P's float-adjusted liquidity ratio idea): at a rebalance a
# name is only weighted if its annualised dollar volume is at least this fraction of
# its float market cap. Catches phantom caps from bad share counts (REGN 2012 came out
# at $8.5T with a ratio of 0.002) and barely-traded US listings of foreign companies.
# Real large caps sit far above it (lowest seen: AAPL 0.66, LLY 0.61). Set 0 to disable.
INDEX_MIN_LIQUIDITY_RATIO: float = 0.1
# Share-unit calibration: if a constituent's market cap today (latest close x our share
# count) differs from Yahoo's quoted marketCap by more than this factor either way, the
# share count is in the wrong units (Class A counts on a Class B ticker — BRK-B ~1,500x
# — or home-market shares on an ADR), so its whole share history is rescaled by the
# measured factor. 89% of constituents agree within 2x (median 1.00). Set 0 to disable.
INDEX_SHARE_UNIT_TOLERANCE: float = 2.0
# Breadth before a series starts: an index begins on the first day at least this many
# of its constituents can be weighted (or the group's own most-ever, if it never gets
# there, so no series disappears). With the old minimum of 2, sectors began Feb 2008
# on a handful of names (Consumer Cyclical: Macy's, LVS, eBay, DHI, SBH) because most
# share data starts with the end-2008 filings, and that thin start caused most of the
# remaining gaps to the SPDR ETFs (Financials 7.7x vs XLF 3.7x -> 7.8x vs 7.7x).
# Industries stay at 2: they are small by nature (Home Improvement Retail is HD + LOW),
# and the other guards already drop junk names. Swept 2-5 on 2026-11-08: each step up
# cut >15% days (364 -> 183, mostly real crash days) but cost real history — at 5, 26
# industries started inside FAPortfolio's 4-year window instead of 5.
INDEX_MIN_ACTIVE_SECTOR: int = 20
INDEX_MIN_ACTIVE_INDUSTRY: int = 2
# Index history is read back to the earliest date by which this many constituents
# have a share report in financials.db (data-driven start; a breadth guard so one
# deep-history outlier can't drag the price read back decades). Prices for the index
# come from a dedicated narrow deep read, NOT the bounded ANALYSIS_OHLCV_LOOKBACK_DAYS.
INDEX_START_MIN_REPORTERS: int = 25

# Benchmark push (analysis_layer/benchmark_push.py) — after a full run rebuilds INDICES_DB,
# push a trimmed gzipped copy to FAPortfolio's `benchmark-data` branch for GitHub
# Track. The branch name and trim window are FAPortfolio's contract and live in the
# module, not here. Off until the deploy key is set up; turn on via settings.local.json.
BENCHMARK_PUSH_ENABLED: bool = False
BENCHMARK_PUSH_REMOTE: str = "git@github.com:faalbers/FAPortfolio.git"
BENCHMARK_PUSH_KEY: Path = Path.home() / ".ssh" / "famarket_faportfolio_deploy"
BENCHMARK_PUSH_AUTHOR_EMAIL: str = "faalbers@users.noreply.github.com"
BENCHMARK_PUSH_STATE_FILE: Path = STATE_DIR / "benchmark_push.json"

# Compute-and-reconcile (Analysis): every fundamental ratio is computed from
# financials.db; where yfinance (quotes.db) has the same ratio we cross-check and
# log a summary WARNING when they diverge by more than this fraction.
RECONCILE_TOLERANCE_PCT: float = 0.10

# --------------------------------------------------------------------------- #
# Dividends — regular payments, cuts (analysis_layer/dividends.py, fix list §9 / §21)
# --------------------------------------------------------------------------- #
# A payment whose annual pay rate is above this multiple of the lower-half median
# rate within ±400 days is a special (the review's method, tested downstream).
DIV_SPECIAL_MULTIPLE: float = 2.5
# A yearly regular rate this fraction below the year before still counts as "not
# cut" in the streak: split-adjusted amounts are rounded (EFSC 0.053 -> 0.052).
DIV_CUT_TOLERANCE: float = 0.02
# Same for companies reporting in another currency: their dividends arrive converted
# to dollars, so a weaker home currency looks like a cut (Manulife and Capital Power
# raised every year in CAD, yet fell 5% in USD in 2022).
DIV_CUT_TOLERANCE_FX: float = 0.10

# --------------------------------------------------------------------------- #
# Intrinsic value (Topic 4.1)
# --------------------------------------------------------------------------- #
GRAHAM_MULTIPLIER: float = 22.5        # Graham's 15 (P/E) × 1.5 (P/B)
LYNCH_GROWTH_CAP: float = 25.0         # cap on growth% used as Lynch fair P/E
DCF_PROJECTION_YEARS: int = 10         # explicit projection horizon (DCF + DDM)
DCF_TERMINAL_GROWTH: float = 0.025     # perpetual growth after the horizon (DCF + DDM)
DCF_EQUITY_RISK_PREMIUM: float = 0.05  # added to risk-free via beta (CAPM; DCF + DDM)
DCF_DEFAULT_BETA: float = 1.0          # used when a symbol has no beta
# Growth FADES linearly from its year-1 start rate to DCF_TERMINAL_GROWTH across the
# projection horizon (DCF + DDM), rather than holding one flat capped rate for the
# whole decade and then cliff-dropping to terminal. This cap bounds only the year-1
# START of that fade — it exists to reject corrupted trend inputs (yfinance can report
# 300%+ trend growth), not to model the business. Replaced a flat DCF_GROWTH_CAP=0.15
# on 2026-08-13: any symbol whose trend growth exceeded that cap projected the SAME
# 15% in bear, base and bull alike, collapsing the scenario range to a single number
# on exactly the high-growth names where uncertainty is largest (NVMI: bear 27.5% /
# base 43.3% / bull 59.0% all clipped to 15%). Per Damodaran, a growth cap belongs to
# the TERMINAL stage; explicit-period hypergrowth is faded toward terminal instead.
#
# 0.35 calibrated against the live universe 2026-08-13: the old flat 15% clipped 57% of
# FCF growers (median trend 18.4%, 90th pct 71%), which is why so many ranges collapsed;
# 35% clips 25% of them and cuts the DCF's zero-width-range rate to ~8%. Raising it
# further keeps chasing a thinner tail (50% clips 16%) at the cost of trusting trend
# figures that are increasingly likely to be one-off artifacts rather than a real growth
# rate. NOTE the fade is materially MORE conservative than the old flat cap for ordinary
# growers — a 10%-trend name compounds 1.83x over the horizon vs 2.59x flat, a 15% name
# 2.30x vs 4.05x — so fair_value fell across most of the universe when this landed. That
# is the intended correction (nothing grows at its trailing rate for a decade), not drift.
DCF_FADE_START_CAP: float = 0.35
DCF_MIN_DISCOUNT_SPREAD: float = 0.02  # floor on (discount − terminal growth)
# Betas beyond this are corrupted yfinance data, not real risk (checked against the
# live quotes.db 2026-08-09: 97.2% of reported betas sit within ±5, the rest jump
# straight to the hundreds/billions — no plausible middle ground). Used by WACC to
# reject rather than trust a beta that would blow up CAPM.
WACC_BETA_MAX_ABS: float = 10.0
# Pretax cost of debt (interest expense / total debt) beyond this is treated as
# unreliable data, not a real borrowing cost — even deeply distressed corporate debt
# rarely prices above ~50%. Catches quarter-to-quarter total_debt reporting glitches
# (e.g. a balance that drops 99% between quarters while TTM interest expense stays
# at its prior level) that would otherwise blow up the ratio despite a normal beta.
WACC_MAX_COST_OF_DEBT: float = 0.5

# --------------------------------------------------------------------------- #
# Valuation scenarios (bear / base / bull) — analysis_layer/valuation_scenarios.py
# --------------------------------------------------------------------------- #
# Bear/bull growth = the low / high end of the trend growth's own confidence range:
# the Theil-Sen slope interval (Sen 1968, scipy.stats.theilslopes) at this confidence,
# from metrics._robust_trend. Fix list §17 (2026-11-15) — replaced trend ∓ the residual
# spread (eps/fcf/div_growth_vol), which measured how far single years sit off the
# line, not how sure the growth rate is: MNST's 4 tidy EPS years gave bear ≈ bull
# (false certainty); the interval gives 5-38%. Few or scattered years -> a wide range,
# automatically. 0.80 = a 10th-90th percentile range.
VALUATION_SCENARIO_CONFIDENCE: float = 0.80
# Floor on the BEAR scenario's year-1 growth (percent). Negative on purpose: a bear
# case that shrinks for a while before stabilising at terminal growth is a legitimate
# story (revenue decline, dividend cut), and practitioner guidance is that coded bear
# cases are systematically too gentle. Base/bull keep a 0% floor. NOTE: Lynch requires
# positive growth, so a negative bear growth NaNs its bear value and — via the
# coherent-method-set rule — drops Lynch from that symbol's bear AND bull blend.
# That's honest (P/E ≈ growth says nothing about a shrinking company), not a bug.
VALUATION_SCENARIO_BEAR_GROWTH_FLOOR: float = -10.0
# Guardrail: flag when the assumed terminal ROIC-WACC spread (roic_vs_wacc,
# percentage points) is wide enough that the Gordon terminal value is implicitly
# assuming an implausibly persistent excess return forever (Damodaran: terminal
# growth alone isn't the risk — the excess-return spread paired with it is).
GUARDRAIL_ROIC_WACC_SPREAD_MAX: float = 20.0
# A fair value above this multiple of the price is a model tail (an input outside
# what the model can handle: distressed price, book far above market value, a past
# cash flow that won't recur), not a bargain -> `fair_value_tail` (fix list §17).
# 10% of stocks / ADRs with a fair value sat above 3x on 2026-11-14.
FAIR_VALUE_TAIL_MULTIPLE: float = 3.0
# Qualitative red-flag thresholds (visible on Output, never auto-applied to
# fair_value_bear — see valuation_scenarios.py module docstring for why).
BEAR_FLAG_CASH_CONVERSION_MIN: float = 100.0   # ocf_to_ni_3y/5y (%) below this = weak
BEAR_FLAG_MOAT_GAP_MIN: float = 3.0            # roic_vs_wacc (pp) below this = thin/no moat
BEAR_FLAG_INTEREST_COVERAGE_MIN: float = 2.0   # interest_coverage (x) below this = weak
BEAR_FLAG_BENEISH_THRESHOLD: float = -1.78     # beneish_m_score above this = likely manipulator
# Right-hand limit of the valuation-range chart's axis, in percent above today's
# price (the left limit is fixed at -100%: fair value can't go below zero). Trend
# growth produces a brutal upside tail — measured 2026-08-13, the bull case runs to
# p99 ~ +3,700% and max ~ +318,000% — and on a shared axis one such symbol flattens
# every ordinary bar to a hairline. Bars past this are drawn clipped, with an
# overflow marker and their true value kept for the tooltip, so nothing is hidden.
VALUATION_CHART_AXIS_MAX_PCT: float = 200.0
# ROIC beyond +/-500% is treated as an invested_capital-near-zero artifact, not real
# capital efficiency (checked 2026-08-09: 98.4% of reported ROIC sits within +/-500%,
# the 99.9th percentile jumps straight to ~10,900% — same near-zero-denominator
# pattern as the WACC/cash-conversion fixes above, e.g. invested_capital of
# -$21,562 or $164,000 on an otherwise normal-scale operating loss).
ROIC_MAX_ABS: float = 5.0  # fraction (500%), applied before the x100 percent scale
# A fiscal year is excluded from the ocf_to_ni_Ny average when OCF/NI exceeds this
# (500%) — that magnitude means net income was too close to zero to be a meaningful
# denominator that year (a rounding-level profit swamped by normal-scale cash flow),
# not a real cash-conversion signal.
CASH_CONVERSION_YEAR_CAP: float = 5.0
# Altman Z assumes retained_earnings reflects accumulated economic performance —
# breaks for a large, genuinely profitable company whose retained earnings has been
# driven deeply negative by decades of share buybacks (accounting reduces retained
# earnings, not a separate line), not accumulated losses (checked 2026-08-10: VRSN,
# $26.6B market cap, 50% net margin, retained_earnings/total_assets of -8.9 -> altman_z
# of -4.4, reading as distressed while being one of the most profitable names in the
# universe). A magnitude cap alone would ALSO suppress real distress signal for ~900
# genuinely unprofitable small/mid-caps with an equally extreme ratio from real losses
# (deliberately kept, unlike the ROIC guards — see rule_hints "negatives are kept"),
# so this instead requires BOTH scale and current profitability alongside the extreme
# ratio before treating the score as inapplicable.
ALTMAN_RE_TA_EXTREME: float = -3.0        # retained_earnings / total_assets below this...
ALTMAN_BUYBACK_MKTCAP_FLOOR: float = 1e9  # ...at/above this market cap AND currently
# profitable (operating_margin > 0 and net_margin > 0) is treated as a buyback artifact,
# not distress, and the score is dropped rather than trusted either way.

# --------------------------------------------------------------------------- #
# Peer comparison (Topic 4.3)
# --------------------------------------------------------------------------- #
# Metrics that get _vs_sector / _vs_industry columns (% above/below peer median).
# ps/pb/p_fcf/ev_revenue added 2026-08-13: they were computed but never peer-compared,
# which left the two multiples that need a peer anchor MOST without one. P/S is the most
# sector-dependent multiple there is (software ~10x sales vs grocery ~0.3x), so a raw
# threshold is close to meaningless across sectors; P/B is the core multiple for banks,
# insurers and REITs, whose peer-comparable set is otherwise the thinnest of any type.
# Non-positive values are masked before the median for the ones whose scoring rule says
# `positive_only` — see analysis_layer/peers._peer_input.
PEER_COMPARABLE_METRICS: tuple[str, ...] = (
    "pe", "forward_pe", "peg", "gross_margin", "operating_margin", "net_margin",
    "roe", "roa", "ev_ebitda", "revenue_cagr_3y", "debt_to_equity",
    "ps", "pb", "p_fcf", "ev_revenue",
    "debt_to_ebitda", "interest_coverage",  # health vs peers (fix list §19)
)
MIN_PEERS_FOR_MEDIAN: int = 5       # below this a sector/industry median is too noisy (3 before
                                    # 2026-11-15, §19); counted in the peer universe only
MIN_PEERS_FOR_PERCENTILE: int = 5   # below this fall back to the universe for scoring

# Category/overall scores that get a _vs_type column (% above/below their own
# screen_type's median) — the coarser, structurally-correct peer group for a
# score that's already sector/industry-relative by construction (Topic 4.4 follow-up).
SCORE_VS_TYPE_COLUMNS: tuple[str, ...] = (
    "value_score", "quality_score", "growth_score",
    "momentum_score", "income_score", "overall_score",
)
RS_RANK_MIN_PER_TYPE: int = 30      # min members for a security_type to rank RS within itself
                                    # (else fall back to universe — funds vs stocks don't distort)

# --------------------------------------------------------------------------- #
# Health check, peak check, dividend warning (fix list §21, Group H part 1)
# --------------------------------------------------------------------------- #
# Ordinary companies / utilities / telecoms: (max debt / EBITDA, min interest cover).
# Ordinary lines follow how steady the industry's operating margin is (the S&P
# business-risk idea); utility / telecom lines from rating-agency benchmarks.
HEALTH_LINES: dict[str, tuple[float, float]] = {
    "steady": (5.0, 2.0), "normal": (3.5, 3.0), "swinging": (2.5, 4.0),
    "utility": (6.5, 2.0), "telecom": (4.0, 2.5),
}
# Below its line the interest cover is a warn; below this it fails (2026-11-15: the
# line alone failed 31% of companies >= $2B — Amgen 3.3x vs 4x — this gives ~21%).
HEALTH_COVER_FAIL: float = 1.5
HEALTH_STEADINESS_YEARS: int = 10      # yearly operating margins for `op_margin_std` (max)
HEALTH_STEADINESS_MIN_YEARS: int = 5   # ... and at least this many
HEALTH_STEADINESS_MIN_PEERS: int = 5   # listed companies an industry needs for its own class
# REITs (Moody's downgrade triggers): fail below 2x EBITDA / interest or EBITDA <= 0;
# warn above 6.5x debt / EBITDA or below 3x cover.
HEALTH_REIT_DEBT_EBITDA_WARN: float = 6.5
HEALTH_REIT_COVER_FAIL: float = 2.0
HEALTH_REIT_COVER_WARN: float = 3.0
# Insurers: fail below 2x (pre-tax + interest) / interest, warn below 4x or debt > 35% of capital.
HEALTH_INSURER_COVER_FAIL: float = 2.0
HEALTH_INSURER_COVER_WARN: float = 4.0
HEALTH_INSURER_DEBT_CAPITAL_WARN: float = 35.0
# Banks (warn only): tangible equity < 4% of tangible assets, ROA < 0.5%.
HEALTH_BANK_TCE_WARN: float = 4.0
HEALTH_BANK_ROA_WARN: float = 0.5
# Mortgage REITs: economic return over up to 3 years; fail below -20%, warn below 0%.
HEALTH_MREIT_ECON_FAIL: float = -20.0
# Cyclical peak: margin above its own normal by > 15 points, > 1.5x normal, and
# > 15 points above the trend line through the earlier years.
PEAK_MARGIN_GAP_PP: float = 15.0
PEAK_MARGIN_RATIO: float = 1.5
PEAK_MIN_EARLIER_YEARS: int = 5
# Dividend outgrowing earnings: dividend growth > net-income growth + this (pp/yr),
# with a payout of at least DIV_OUTGROW_PAYOUT % or shrinking earnings.
DIV_OUTGROW_GAP_PP: float = 5.0
DIV_OUTGROW_PAYOUT: float = 50.0
# Peer Strength (fix list §21, Group H part 2): ranked against listed companies of at
# least this size; the industry is the peer group when it holds this many of them.
PEER_STRENGTH_MIN_CAP: float = 2e9
PEER_STRENGTH_MIN_PEERS: int = 8
# Stock category label (fix list §21, Group H part 3): growth = past revenue-per-share
# growth and next year's forecast average at least this (%/yr); income = regular yield
# at least this (%) with a dividend in each of the last N calendar years; early = a
# loss-maker with revenue under this ($).
CATEGORY_GROWTH_MIN: float = 12.0
CATEGORY_INCOME_YIELD_MIN: float = 2.5
CATEGORY_INCOME_YEARS: int = 5
CATEGORY_EARLY_MAX_REVENUE: float = 1e9
# Growth phase labels (fix list §21, Group H part 3b). Growth so far: revenue-per-share
# track record over up to GROWTH_PHASE_YEARS fiscal years; "recently listed" under
# GROWTH_PHASE_LISTED_YEARS of price history; a long record needs MIN_YEARS of revenue;
# "long-running" = long-run growth >= LONG_RATE %/yr with Mann-Kendall tau >= TAU;
# "picked up" = the recent (~6y) rate >= the long-run rate + PICKUP_PP.
GROWTH_PHASE_YEARS: int = 12
GROWTH_PHASE_LISTED_YEARS: float = 6.0
GROWTH_PHASE_MIN_YEARS: int = 8
GROWTH_PHASE_LONG_RATE: float = 10.0
GROWTH_PHASE_TAU: float = 0.6
GROWTH_PHASE_PICKUP_PP: float = 5.0
# Growth ahead: "starting" = past < START_PAST % with a forecast >= CATEGORY_GROWTH_MIN;
# a change needs >= CHANGE_PP points AND >= CHANGE_REL x |past rate|.
GROWTH_AHEAD_START_PAST: float = 5.0
GROWTH_AHEAD_CHANGE_PP: float = 5.0
GROWTH_AHEAD_CHANGE_REL: float = 0.25

# --------------------------------------------------------------------------- #
# Scoring & ranking (Topic 4.4) — all adjustable from the Settings page
# --------------------------------------------------------------------------- #
# Fixed ranking universe (fix list §18, 2026-11-15): percentiles are taken within a
# POOL, against its reference rows (`rank_universe`). Types not listed are their own
# pool. Companies: listed with their own market cap (`peer_universe`); funds: one
# share class per mutual fund.
RANK_POOL_BY_TYPE: dict[str, str] = {
    "stock": "company", "adr": "company",
    "etf": "fund", "mutual_fund": "fund", "closed_end_fund": "fund",
}
# A category score (and overall_score) needs at least this share of its weight
# present, else NULL (§18): a loss-maker's value score from P/S + P/B alone (22% of
# the weight) ranked it cheaper than profitable companies.
SCORE_MIN_INPUT_SHARE: float = 0.5

# Weights of each category score within the Overall Score (must sum to 1.0).
# Mix re-derived 2026-06-20 (was Q25/G25/M20/V20/I10): the five category scores are
# near-uncorrelated on the live universe (all |r|≈0, value↔momentum −0.23), so this is
# a pure emphasis call. Growth down (weak standalone factor, overlaps quality); value &
# income up (robust / independent + one of only two categories funds even have).
OVERALL_SCORE_WEIGHTS: dict[str, float] = {
    "quality": 0.25,
    "value": 0.22,
    "momentum": 0.20,
    "growth": 0.18,
    "income": 0.15,
}

# Metric weights WITHIN each category score (Topic 4.4) — all adjustable from the
# Settings page. Each category's score is the weight-averaged 0-100 rule GOODNESS
# of whichever of these metrics the symbol has (NaN metrics drop out, so funds/ETFs
# gate themselves naturally). Weights are positive magnitudes; metric DIRECTION and
# the peer/universe/absolute anchor live per-metric in analysis_layer/scoring_rules.py.
#
# Re-derived 2026-06-20 from the live 37,753-row analysis.db (intra-category goodness
# correlation + coverage + discriminating spread) plus factor-investing robustness.
# PRINCIPLE: weight by UNIQUE INFORMATION + robustness, not by count — a correlated
# cluster shares one "slot"; independent / sustainability metrics keep weight even when
# sparse (gating handles absence). Notable collapses: momentum's MA trio (corr up to
# 0.96), value's ps↔ev_revenue (0.82), quality's roa/operating/net margin blob (0.82-0.84).
CATEGORY_METRIC_WEIGHTS: dict[str, dict[str, float]] = {
    "value": {  # favor EV/EBITDA, FCF, DCF gap; down-weight redundant multiples
        "ev_ebitda": 1.0, "p_fcf": 1.0, "margin_of_safety": 1.0, "pe": 0.75,
        "peg": 0.5, "pb": 0.5, "ps": 0.5, "ev_revenue": 0.25,
        # forward_pe left out 2026-11-15 (§18): optimistic EPS forecasts make it look cheap.
    },
    "quality": {  # gross_margin + roic + safety carry; margin blob shares one slot
        "roic": 1.0, "gross_margin": 1.0, "roe": 0.75, "altman_z": 0.75,
        "fcf_margin": 0.75, "net_margin": 0.5, "debt_to_equity": 0.5,
        "current_ratio": 0.5, "interest_coverage": 0.5, "operating_margin": 0.25,
        "roa": 0.25, "debt_to_ebitda": 0.25,
    },
    "growth": {  # robust trends anchor (§16); since 2026-11-15 (§18) they replace the
        # endpoint 3y / 5y CAGRs, and an analyst forecast can only pull them DOWN
        # (`_growth_checked`) — forward_eps_growth is no longer its own input.
        "eps_growth_checked": 1.0, "revenue_growth_checked": 1.0, "eps_yoy_q": 0.75,
        "revenue_yoy_q": 0.75, "fcf_growth_trend": 0.5, "eps_growth_tau": 0.5,
        "eps_revision_1m": 0.5, "revenue_accel": 0.5,
        # earnings beating estimates = growth surprising to the upside (sparse).
        "earnings_surprise_avg": 0.5,
    },
    "momentum": {  # rs_rank is the canonical factor; collapse the MA trio
        "rs_rank": 1.0, "pct_from_52w_high": 0.75, "price_vs_ma_50": 0.5,
        "price_vs_ma_200": 0.5, "price_vs_ma_150": 0.25,
        # net insider buying — the CAN-SLIM "smart money confirms" signal (sparse).
        "insider_net_buy_pct": 0.25,
    },
    "income": {  # near-independent already; keep sustainability weighted
        # cagr_3y is the anchor (like growth's revenue/eps_cagr_3y), cagr_5y half
        # weight; cagr_1y is filter-only (too noisy for the category score).
        "div_yield": 1.0, "div_cagr_3y": 0.75, "div_cagr_5y": 0.375, "div_coverage": 0.75,
        "div_consistency": 0.75, "div_payout_ratio": 0.5, "div_consecutive_years": 0.5,
        "div_years_paid": 0.25,
    },
}

# rs_rank (Topic 4.2): IBD-style weighted percentile vs the whole universe.
# Weighted return over four ~3-month windows (most recent weighted heaviest);
# NULL below RS_RANK_MIN_HISTORY_DAYS of price history.
RS_RANK_QUARTER_DAYS: int = 63                          # ~3 trading months
RS_RANK_WEIGHTS: tuple[float, ...] = (0.4, 0.2, 0.2, 0.2)  # newest -> oldest quarter

# Industry benchmark ETF overrides (analysis_layer/industry_rs.py), {industry: ETF}.
# Used instead of the holdings + correlation pick when the ETF has 3 years of
# prices. Banks - Regional (2026-12-06): the pick was DFNL, an actively run
# financials fund 31% in regional banks, because the yardstick's big regional banks
# move with its big-bank holdings; KRE holds only regional banks.
INDUSTRY_BENCHMARK_OVERRIDES: dict[str, str] = {"Banks - Regional": "KRE"}
# ETFs never picked for an industry, {industry: [ETF, ...]} — the pair only: the
# ETF stays a candidate everywhere else, and other funds for the industry still
# qualify. Leisure / IBUY (2026-12-14, fix list §35): the theme tier picked the
# online-retail fund through one leisure holding (Peloton, ~3% of the fund) — no
# yardstick for Hasbro, Mattel or Planet Fitness. Leisure falls back to XLY.
INDUSTRY_BENCHMARK_EXCLUDE: dict[str, list[str]] = {"Leisure": ["IBUY"]}

# Split events set by hand (data_layer/split_events.py, fix list §36), {"SYMBOL
# YYYY-MM-DD": split_ratio} — the part of Yahoo's factor that moved the share
# count: the ratio itself = a real split, 1 = a spin-off only, anything else = a
# split + spin-off on one day. A FALLBACK for companies with no SEC share counts
# (non-SEC filers): SEC statement and cover-page counts decide the rest.
SPLIT_EVENT_OVERRIDES: dict[str, float] = {}

# orphan_score (expansion idea, Topic 1): "neglected firm effect" candidates —
# growth_score carried through only for under-covered, still-solvent stocks.
# Only screen_types where BOTH analyst_count and current_ratio are reliably
# populated (checked against the live analysis.db, 2026-07-26); current_ratio
# is missing for most banks/insurers, so they'd unfairly zero out on data
# availability rather than real risk.
ORPHAN_ELIGIBLE_SCREEN_TYPES: tuple[str, ...] = ("standard", "reit")
# Reuses the make_filters skill's validated growth-screen solvency floor
# (see dev_docs — current_ratio >= 1.1) rather than inventing a second number.
ORPHAN_CURRENT_RATIO_FLOOR: float = 1.1

# --------------------------------------------------------------------------- #
# Output / charts
# --------------------------------------------------------------------------- #
# Color-blind safe palette (no red/green); blue-to-orange for heatmaps.
CHART_COLORWAY: tuple[str, ...] = (
    "#0072B2", "#E69F00", "#56B4E9", "#009E73",
    "#F0E442", "#D55E00", "#CC79A7", "#999999",
)
HEATMAP_COLORSCALE: str = "RdBu_r"  # blue-to-orange/red, perceptually safe

# External analysis sites (Topic 6.2). Symbols joined per each site's format.
EXTERNAL_SITES: dict[str, str] = {
    "finviz": "https://finviz.com/screener.ashx?v=111&t={symbols}",   # comma-joined
    "yahoo": "https://finance.yahoo.com/quotes/{symbols}/",            # comma-joined
    "tradingview": "https://www.tradingview.com/symbols/{symbol}/",    # one tab per symbol
    # "koyfin": URL format confirmed during coding phase
}

# --------------------------------------------------------------------------- #
# Symbol news (Output "Latest news" action — on-demand, NOT part of fetch runs)
# --------------------------------------------------------------------------- #
# Aggregated from yfinance + Polygon + finviz into one de-duplicated table.
NEWS_SOURCES: tuple[str, ...] = ("yfinance", "polygon", "finviz")
NEWS_ARTICLES_PER_SOURCE: int = 10   # cap fetched per symbol per source
NEWS_LOOKBACK_DAYS: int = 30         # drop articles older than this (0 = no limit)

# FRED macro series pulled into macro.db (Topic 8 — FRED DATA).
FRED_SERIES: dict[str, str] = {
    "treasury_10y": "DGS10",
    "fed_funds_rate": "FEDFUNDS",
    "cpi": "CPIAUCSL",
    "gdp_growth": "A191RL1Q225SBEA",
}


def ensure_runtime_dirs() -> None:
    """Create the directories the app writes to. Safe to call on every startup."""
    for path in (DB_DIR, BACKUP_DIR, LOG_DIR, FILTERS_DIR, SELECTIONS_DIR, OUTPUT_RUNS_DIR,
                 REPORTS_DIR, AI_NEWS_REPORTS_DIR, STATE_DIR):
        path.mkdir(parents=True, exist_ok=True)


# Lay the gitignored local overrides on top of the defaults above. Done at the very
# bottom so every default is already defined; `apply` reads the path from this
# module's own globals (no re-import mid-load) and quietly ignores a missing or
# malformed file, so defaults always stand on their own.
from config import settings_overrides as _settings_overrides  # noqa: E402

_settings_overrides.apply(globals())
