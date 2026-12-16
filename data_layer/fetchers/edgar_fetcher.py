"""
SEC EDGAR financials fetcher (Topic 3.1) — deep-history fallback for financial
statements. Free, no key (descriptive User-Agent only), SEC fair-access ~10 req/s.

WHY this exists: yfinance only exposes a rolling ~5-year / ~7-quarter window of
financials (see the [[yfinance-financials-depth-and-drift]] note). EDGAR's XBRL
company-facts API serves every figure a company has ever reported in a 10-K/10-Q,
often back 15+ years. This fetcher backfills that history into the SAME
`financials` table, in the SAME canonical columns yfinance uses, so the analysis
layer reads one unified statement history.

ADDITIVE-ONLY (the safety property): EDGAR is a *fallback*, never an override. The
write drops any incoming period already owned by yfinance and only inserts periods
yfinance doesn't have — mirroring the symbol-discovery rule that gap-fill sources
are additive and never clobber an authoritative source. A `source="edgar"` column
marks provenance; yfinance rows keep `source` NULL.

SHAPE: companyfacts JSON is `facts.us-gaap.<Concept>.units.<unit>[ {start, end,
val, fy, fp, form, filed, frame}, ... ]`. We map a curated set of us-gaap concepts
to yfinance-style snake_case columns and reshape to one wide row per
(symbol, period_end, freq).

CLASSIFICATION (verified against live AAPL data; tightened 2026-11-11, fix list §4/§12):
  * Flows (income/cashflow, have `start`): freq starts from DURATION — ~365d annual,
    ~90d quarterly; year-to-date (6mo/9mo) and odd spans are dropped. A ~365d span
    is NOT enough for `annual`, though: Amazon's 10-Qs report trailing-12-month
    cash flows (Apr→Mar), and JBTM's FY2013 10-K tagged FY values under wrong
    dates (Apr→Mar). Fiscal-year-end months = the month of the LATEST annual end
    in each annual-report filing (`accn`; 10-K / 20-F / 40-F, else any
    non-quarterly filing for a company with none). Then two tiers:
      1. a ~365d fact from an annual report in a fiscal-year-end month — accepted;
      2. a ~365d fact from any other non-quarterly filing in such a month (6-K
         results, 8-K recast, proxy table), or from an annual report at another
         month-end (a year-end change: Goldman Nov -> Dec 2008) — accepted only
         >= 300 days from every accepted year (`_fiscal_year_ends`).
    At a fiscal-year change two tier-1 years can sit months apart (Royal Gold FY
    June-2021 beside calendar 2021): one is kept per ~12 months, ranked by revenue,
    then "the filing's own year, not a comparative", then support
    (`_resolve_regular_years`, fix list §34, 2026-12-14). SEC years < 300 days from
    a Yahoo year are dropped at the write (`_drop_near_yahoo_years`).
    Quarterly reports (10-Q) never supply a year. TTM and misdated spans fail
    both tiers. Revised 2026-11-11 after the full re-fetch: annual-report-only
    lost Canadian National (6-K only), Disney/P&G recast years and Goldman's
    November years. The `frame` field was tested as an alternative and rejected:
    some of Amazon's TTM facts carry a CY frame.
  * Instants (balance sheet, no `start`): the same date appears as both a 10-Q
    comparative and a 10-K, so form/fp is unreliable FOR INSTANTS. A balance-sheet
    date is `annual` when it equals a fiscal-year-end (the accepted annual flow
    ends), else `quarterly`.
  * Facts dated after their own filing (`end` > `filed`) are dropped — debt-
    maturity amounts tagged at future dates, not reporting periods.
  * Cross-tag history: a company can switch the us-gaap tag it uses over the years
    (e.g. SalesRevenueNet -> RevenueFromContractWithCustomer...). Tags are tried in
    preference order and a later tag fills only the periods earlier tags left
    blank, so the full history survives the switch.
  * Restatements (10-K/A with revised values) -> keep the latest `filed` for money
    columns. Per-share and share-count columns keep the FIRST filed value instead
    (`_FIRST_FILED_COLS`): later filings restate them for splits, so "latest" mixes
    split bases inside one series (NVDA FY2020 0.618B first filed, 2.472B after a
    later 10-K restated it for the 2021 4:1). First-filed values all sit on the
    basis of their own filing date, so value x splits after `filed_date` = today's
    basis, exactly.
  * `filed_date` = the earliest `filed` among the facts that make up a row.
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Iterator
from datetime import date, timedelta
from typing import TYPE_CHECKING

import pandas as pd
from ratelimit import limits, sleep_and_retry

from config import secrets, settings
from data_layer import fetch_status, sec_cover_shares, split_events, staleness
from data_layer.cleaning_rules import clean_financials, repair_share_scale
from data_layer.fetchers.base import BaseFetcher

if TYPE_CHECKING:
    from core.database import Database

SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
COMPANYFACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
# CIK-resolution fallbacks for tickers missing from SEC_TICKERS_URL (a curated,
# occasionally-incomplete convenience file — see EDGARFinancials._resolve_missing_ciks).
CIK_LOOKUP_URL = "https://www.sec.gov/Archives/edgar/cik-lookup-data.txt"
BROWSE_EDGAR_URL = "https://www.sec.gov/cgi-bin/browse-edgar"

# Duration windows (days) for flow concepts. A genuine annual span is ~365 days
# and a fiscal quarter ~91; the slack absorbs 52/53-week fiscal calendars and the
# occasional short/long stub period. Anything else (YTD 6mo/9mo, transition
# periods) is intentionally dropped.
_ANNUAL_DAYS = (330, 400)
_QUARTER_DAYS = (80, 100)

# Mirrors yfinance's completeness rule so both sources agree on the flag.
_COMPLETENESS_FIELDS = ("total_revenue", "net_income")

# --------------------------------------------------------------------------- #
# Concept maps: canonical column -> ordered us-gaap tag preference list.
# Column names match yfinance's _norm_col output so values share one column.
# Earlier tags win; a later tag only fills a (period, freq) the earlier left blank.
# --------------------------------------------------------------------------- #
FLOW_CONCEPTS: dict[str, list[str]] = {
    # Broad total first (fix list §13). The ASC 606 contract-revenue tags are a
    # SUB-LINE for REITs, insurers and banks (no lease income, premiums or interest):
    # MetLife FY2018 1.26B vs Revenues 67.9B. On 57 sample companies, matching Yahoo
    # within 2% went 149/220 -> 185/220 with Revenues first; the rest are definition
    # gaps (excise tax, bank netting), not sub-lines.
    # RevenuesNetOfInterestExpense (since 2026-11-22): the total Yahoo uses for
    # banks, brokers and card issuers (American Express 52.9B FY2022, where the
    # contract-revenue tag is the 34.2B of fees); it agreed with Yahoo for 17 of 23
    # sampled filers. Which tag survives is checked against Yahoo's own years
    # (`_off_reference`).
    "total_revenue": [
        "Revenues",
        "RevenuesNetOfInterestExpense",
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
        "SalesRevenueNet",
    ],
    "cost_of_revenue": [
        "CostOfRevenue",
        "CostOfGoodsAndServicesSold",
        "CostOfGoodsSold",
    ],
    "gross_profit": ["GrossProfit"],
    "operating_income": ["OperatingIncomeLoss"],
    "pretax_income": [
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
    ],
    "tax_provision": ["IncomeTaxExpenseBenefit"],
    "net_income": ["NetIncomeLoss", "ProfitLoss"],
    "research_and_development": ["ResearchAndDevelopmentExpense"],
    "interest_expense": ["InterestExpense", "InterestExpenseNonoperating"],
    "basic_eps": ["EarningsPerShareBasic"],
    "diluted_eps": ["EarningsPerShareDiluted"],
    # Weighted-average share counts (fix list §14) — Yahoo only covers ~4 recent years.
    "diluted_average_shares": ["WeightedAverageNumberOfDilutedSharesOutstanding"],
    "basic_average_shares": ["WeightedAverageNumberOfSharesOutstandingBasic"],
    # Bank total non-interest expense (fix list §23) — Yahoo returns only some of
    # its pieces. An EDGAR-only column: also written onto Yahoo-owned periods.
    "non_interest_expense": ["NoninterestExpense"],
    "operating_cash_flow": [
        "NetCashProvidedByUsedInOperatingActivities",
        "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
    ],
    "capital_expenditure": [
        "PaymentsToAcquirePropertyPlantAndEquipment",
        "PaymentsToAcquireProductiveAssets",
    ],
    "investing_cash_flow": ["NetCashProvidedByUsedInInvestingActivities"],
    "financing_cash_flow": ["NetCashProvidedByUsedInFinancingActivities"],
    "cash_dividends_paid": ["PaymentsOfDividendsCommonStock", "PaymentsOfDividends"],
}

INSTANT_CONCEPTS: dict[str, list[str]] = {
    "total_assets": ["Assets"],
    "current_assets": ["AssetsCurrent"],
    "total_liabilities_net_minority_interest": ["Liabilities"],
    "current_liabilities": ["LiabilitiesCurrent"],
    "stockholders_equity": [
        "StockholdersEquity",
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
    ],
    "cash_and_cash_equivalents": ["CashAndCashEquivalentsAtCarryingValue"],
    "retained_earnings": ["RetainedEarningsAccumulatedDeficit"],
    "inventory": ["InventoryNet"],
    "long_term_debt": ["LongTermDebtNoncurrent", "LongTermDebt"],
    # Share counts (balance-sheet cover-page figures) — same columns yfinance's
    # OrdinarySharesNumber/ShareIssued fill, so sector_index.py's shares-outstanding
    # panel picks up EDGAR-backfilled history for free. Reported per CIK, not per
    # listed class, so a multi-class company gets the SAME count on every one of its
    # tickers — sector_index._dedupe_share_classes() is what guards against that.
    "ordinary_shares_number": ["CommonStockSharesOutstanding"],
    "share_issued": ["CommonStockSharesIssued"],
}

# EPS columns are reported in USD/shares, not USD.
_SHARE_PRICE_COLS = frozenset({"basic_eps", "diluted_eps"})
# Point-in-time share counts: subject to the isolated-spike filter.
_SHARE_COUNT_COLS = frozenset({"ordinary_shares_number", "share_issued"})
# Every column reported in the XBRL "shares" unit, not USD.
_SHARES_UNIT_COLS = _SHARE_COUNT_COLS | {"diluted_average_shares", "basic_average_shares"}
# Keep the first-filed value (see CLASSIFICATION above): later filings restate
# these for splits, which would mix split bases inside one series.
_FIRST_FILED_COLS = _SHARE_PRICE_COLS | _SHARES_UNIT_COLS
# Columns Yahoo never supplies: written onto Yahoo-owned periods too (`_write`).
_EDGAR_ONLY_COLS = ("filed_date", "non_interest_expense")
# Filled onto Yahoo-owned periods only where Yahoo's cell is empty (`_write`,
# 2026-12-13: Yahoo has sent no EPS / average-share lines since 2026-12-06), when
# the SEC net income agrees with Yahoo's within this fraction.
_PER_SHARE_FILL_COLS = ("diluted_eps", "basic_eps", "diluted_average_shares", "basic_average_shares")
_PER_SHARE_FILL_NI_MAX_OFF = 0.10
# Columns whose XBRL sign is the opposite of yfinance's convention. EDGAR reports
# cash outflows as positive payments (PaymentsToAcquire..., PaymentsOfDividends...);
# yfinance stores these cash-flow lines negative. Negate so the shared column keeps
# one consistent sign across both sources.
_NEGATE_COLS = frozenset({"capital_expenditure", "cash_dividends_paid"})
# Always stored negative: a positive raw capex is a filer sign slip (fix list §4 —
# 227 of 243 affected companies were negative in every other period).
_ALWAYS_NEGATIVE_COLS = frozenset({"capital_expenditure"})
# Forms that are an annual report. 20-F / 40-F: foreign filers reporting in US GAAP.
_ANNUAL_FORMS = ("10-K", "20-F", "40-F")
# Quarterly reports (10-Q, 10-Q/A, 10-QT): never a source of a full-year figure —
# Amazon's 10-Qs carry trailing-12-month cash flows. Every other form may be: an
# 8-K recast, a proxy's pay-vs-performance table, a foreign filer's 6-K results.
_QUARTERLY_FORMS = ("10-Q",)
# A full-year figure ending outside the fiscal-year-end months (a company that
# changed its year-end: Goldman Sachs Nov -> Dec 2008) is kept only this far from
# every regular year — a misdated span (JBTM, 3 months off) sits closer.
_MIN_YEAR_GAP_DAYS = 300

# --------------------------------------------------------------------------- #
# CIK-resolution fallback name matching (Layers 2/3 — see
# EDGARFinancials._resolve_missing_ciks). SEC_TICKERS_URL is a curated,
# occasionally-incomplete convenience file; these clean a symbol's `name` for
# matching against the broader, name-keyed CIK_LOOKUP_URL registry and against
# BROWSE_EDGAR_URL's prefix-matching company search.
# --------------------------------------------------------------------------- #
# Security-type noise Polygon appends to `name` that SEC's registries never have.
_NAME_SECURITY_SUFFIXES = (
    r"common stock", r"class [a-z] common stock", r"class [a-z] ordinary shares",
    r"ordinary shares", r"depositary shares", r"american depositary shares",
    r"[0-9.]+ percent series [a-z][^,]*", r"series [a-z] preferred stock",
    r"warrants", r"units", r"rights",
)
_NAME_SECURITY_SUFFIX_RE = re.compile(
    r"[,\s]+(" + "|".join(_NAME_SECURITY_SUFFIXES) + r")\s*\Z", re.IGNORECASE
)
# Generic legal-entity words SEC's registered name usually abbreviates (Corp not
# Corporation) — browse-edgar's company search is a prefix match against that
# abbreviated form, so a query ending in the unabbreviated word often misses.
_NAME_LEGAL_SUFFIX_RE = re.compile(
    r"[,\s]+(corporation|incorporated|limited|company)\s*\Z", re.IGNORECASE
)


def _norm_name(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", s.upper()) if isinstance(s, str) and s else ""


def _clean_security_suffix(name: str) -> str:
    """Strip ticker-metadata noise (Common Stock, Ordinary Shares, ...) that
    SEC's own company registries never carry.
    """
    name = name.replace("%", " percent ")
    prev = None
    while prev != name:
        prev = name
        name = _NAME_SECURITY_SUFFIX_RE.sub("", name).strip()
    return name


def _browse_query_name(name: str) -> str:
    """Further-trimmed name for the browse-edgar prefix search — also drops the
    generic legal-suffix word, since SEC's registered name is usually abbreviated.
    """
    name = _clean_security_suffix(name)
    prev = None
    while prev != name:
        prev = name
        name = _NAME_LEGAL_SUFFIX_RE.sub("", name).strip()
    return name


# ASC 980 "Regulated Operations" tags — only rate-regulated entities (utilities,
# some REITs/pipelines) report these at all, so presence alone is the signal;
# we never need the dollar values themselves. Checked directly against the raw
# facts (not run through INSTANT_CONCEPTS) since this is a one-time per-company
# detection, not a financials.db time series.
_REGULATORY_TAGS = (
    "RegulatoryAssets", "RegulatoryAssetsCurrent", "RegulatoryAssetsNoncurrent",
    "RegulatoryLiabilities", "RegulatoryLiabilityCurrent", "RegulatoryLiabilityNoncurrent",
)


def _has_regulatory_data(facts: dict) -> bool:
    return any(
        facts.get(tag, {}).get("units") for tag in _REGULATORY_TAGS
    )


def _to_date(s: str | None) -> date | None:
    try:
        return date.fromisoformat(s) if s else None
    except (TypeError, ValueError):
        return None


def _month_end(d: date) -> date:
    """Snap a date to the NEAREST calendar month-end.

    yfinance reports period_end as a fiscal month-end (e.g. AAPL FY -> 09-30)
    while EDGAR keeps the true 52/53-week date (09-24, or occasionally a day or
    two into the next month). Snapping EDGAR to the nearest month-end puts both
    sources on one uniform grid, so the same fiscal period keys and dedupes
    exactly. "Nearest" (not just this month's end) sends a period that closes in
    the first days of a month back to the prior month-end, matching yfinance.
    """
    last = calendar.monthrange(d.year, d.month)[1]
    cur_end = date(d.year, d.month, last)
    prev_end = date(d.year, d.month, 1) - timedelta(days=1)
    return cur_end if (cur_end - d).days <= (d - prev_end).days else prev_end


def _month_end_str(s: str | None) -> str | None:
    """Month-end normalize an ISO date string; pass through if unparseable."""
    d = _to_date(s)
    return _month_end(d).isoformat() if d else s


def _flow_freq(start: str | None, end: str | None) -> str | None:
    """Annual/quarterly from a flow concept's reported duration, else None."""
    d0, d1 = _to_date(start), _to_date(end)
    if d0 is None or d1 is None:
        return None
    dur = (d1 - d0).days
    if _ANNUAL_DAYS[0] <= dur <= _ANNUAL_DAYS[1]:
        return "annual"
    if _QUARTER_DAYS[0] <= dur <= _QUARTER_DAYS[1]:
        return "quarterly"
    return None


_CURRENCY_UNIT_RE = re.compile(r"^[A-Z]{3}$")


def _reporting_currency(facts: dict) -> str:
    """The company's ONE reporting currency: the ISO currency unit carrying the
    most data points across the mapped money concepts (USD when there are none).

    Foreign filers add a USD "convenience translation" of their latest year to a
    20-F, so a USD series exists next to the home-currency one but covers only a
    few years. Picking USD whenever present (the old rule) mixed USD and yen/yuan
    years in one history, and even inside one row when another concept had no USD
    copy (Toyota, Alibaba, Nomura; 2026-11-22). The home currency has by far the
    most points; for a domestic filer it is USD.
    """
    counts: dict[str, int] = {}
    for col, tags in {**FLOW_CONCEPTS, **INSTANT_CONCEPTS}.items():
        if col in _SHARES_UNIT_COLS or col in _SHARE_PRICE_COLS:
            continue
        for tag in tags:
            for unit, pts in facts.get(tag, {}).get("units", {}).items():
                if _CURRENCY_UNIT_RE.match(unit):
                    counts[unit] = counts.get(unit, 0) + len(pts)
    return max(counts, key=lambda u: counts[u]) if counts else "USD"


def _pick_unit(units: dict, col: str, currency: str) -> list | None:
    """Choose the unit series for a concept: `<currency>/shares` for EPS, shares
    for share counts, else `<currency>`. Values in any other currency are dropped,
    so every money column of a company shares one currency."""
    if col in _SHARE_PRICE_COLS:
        return units.get(f"{currency}/shares")
    if col in _SHARES_UNIT_COLS:
        return units.get("shares")
    return units.get(currency)


# Same-year revenue test (fix list, revenue-per-share seams part 4, 2026-11-22): a
# revenue tag whose annual values differ from Yahoo's in the years both have by more
# than this (median) is another line — banks' ASC 606 contract revenue is fees only
# (Western Alliance 3% of Yahoo's revenue, Huntington 19%, American Express 60%),
# General Mills' `Revenues` 10%. Gross-vs-net-of-interest gaps (Raymond James,
# Stifel ~15%) are definitions, not sub-lines, and stay under it.
_REFERENCE_MAX_OFF = 1.25


def _off_reference(points: dict[tuple[str, str], tuple[float, str, str]],
                   reference: dict[str, float]) -> bool:
    """True when the tag's annual points sit > `_REFERENCE_MAX_OFF` (median ratio)
    from the reference in their shared years. No shared year -> False (untestable)."""
    ratios = []
    for (end, freq), (val, *_) in points.items():
        ref = reference.get(_month_end_str(end) or end) if freq == "annual" else None
        if ref and ref > 0 and val and val > 0:
            ratios.append(val / ref)
    if not ratios:
        return False
    med = float(pd.Series(ratios).median())
    return not (1 / _REFERENCE_MAX_OFF <= med <= _REFERENCE_MAX_OFF)


# Bridge fill (fix list §26, 2026-12-06): a revenue period left empty may be filled
# by another tag — a listed one the same-year test dropped, or one of these
# fallbacks — when that tag agrees with the revenue actually kept in the nearest
# period on BOTH sides of the gap. Of 216 lost SEC years at listed companies
# >= $2B, 165 had no listed tag at all: the company used one of these for those
# years (Merck, Kraft Heinz, Zimmer `SalesRevenueGoodsNet` 2011-15; DTE, Xcel,
# NextEra `RegulatedAndUnregulatedOperatingRevenue`; ArcBest
# `SalesRevenueServicesNet`). A listed tag can also be the total early and a
# sub-line later (MercadoLibre's contract revenue: 2.3B = total in 2019, 72% of it
# by 2022), so the same-year test dropped its good years. Requiring agreement on
# both sides keeps sub-lines out (Entergy's `ElectricUtilityRevenue` is 0.76 of the
# total) and a pre-separation business (Crane's 3.4B vs Crane NXT's 1.3B).
_REVENUE_BRIDGE_TAGS = [
    "SalesRevenueGoodsNet",
    "SalesRevenueServicesNet",
    "RegulatedAndUnregulatedOperatingRevenue",
    "RevenueMineralSales",
    "RealEstateRevenueNet",
    "ElectricUtilityRevenue",
]
# A filled value must also lie within this factor of the revenue on either side of
# the gap: the tag can agree at its ends yet carry a mis-scaled quarter in between
# (HOG Q4 2011 1.0M beside 1.2-1.7B quarters).
_BRIDGE_MAX_JUMP = 3.0
# Older-side fill (fix list §33, 2026-12-14): a tag that was the total early and a
# sub-line later disagrees on the NEWER side of the gap by construction (Herc's
# contract revenue: 1.75B = the total in FY2017, 0.27B of 2.07B in FY2021, so its
# FY2018-20 1.98 / 2.00 / 1.78B were lost). It may fill when it agrees on the older
# side, sits BELOW the kept revenue (> 25% under) at the newer side — a sub-line,
# not a bigger pre-separation company (Crane's 3.3B 2018-20 beside Crane NXT's
# 1.3B, which the both-sides rule keeps out) — and the tag's own values run from
# the older side into the gap with no step above this factor: the fill stops at
# the year the tag changed meaning.
_BRIDGE_OLDER_SIDE_MAX_STEP = 1.5


def _unbroken_run(seq: list[tuple[str, float]], start: str, end: str) -> bool:
    """True when the tag's own same-freq values from `start` to `end` (inclusive,
    in date order) never step by more than `_BRIDGE_OLDER_SIDE_MAX_STEP`."""
    run = [v for e, v in seq if start <= e <= end]
    return len(run) >= 2 and all(
        1 / _BRIDGE_OLDER_SIDE_MAX_STEP <= b / a <= _BRIDGE_OLDER_SIDE_MAX_STEP
        for a, b in zip(run, run[1:]))


def _bridge_revenue(
    facts: dict,
    chosen: dict[tuple[str, str], tuple[float, str, str]],
    classify,
    currency: str,
    yahoo_revenue: dict[str, float] | None = None,
) -> dict[tuple[str, str], tuple[float, str, str]]:
    """`chosen` plus gap periods filled by a tag that agrees with the kept revenue
    within `_REFERENCE_MAX_OFF` in the nearest same-freq period before AND after the
    gap where both have a value — or, failing the newer side, only the older one when
    the tag is > 25% BELOW the kept revenue at the newer side and runs into the gap
    unbroken (`_unbroken_run`, §33). References: the original `chosen` values, and for
    annual periods without one, Yahoo's revenue (DTE's regulated-revenue tag matches
    Yahoo's FY2022 19.228B exactly; its old `Revenues` tag stopped in 2017)."""
    out = dict(chosen)
    yahoo = yahoo_revenue or {}

    def ref(end: str, freq: str) -> float | None:
        if (end, freq) in chosen:
            return chosen[(end, freq)][0]
        return yahoo.get(_month_end_str(end) or end) if freq == "annual" else None

    for tag in FLOW_CONCEPTS["total_revenue"] + _REVENUE_BRIDGE_TAGS:
        pts = _merge_tags(facts, "total_revenue", [tag], classify, currency)
        for freq in ("annual", "quarterly"):
            refs = {end: r for (end, f), (v, *_) in pts.items()
                    if f == freq and v and v > 0 and (r := ref(end, f)) and r > 0}
            shared = sorted(refs)
            ok = {end for end in shared
                  if 1 / _REFERENCE_MAX_OFF <= pts[(end, freq)][0] / refs[end] <= _REFERENCE_MAX_OFF}
            seq = sorted((e, v) for (e, f), (v, *_) in pts.items() if f == freq and v and v > 0)
            # a gap is a MONTH with no value yet: rows are merged by month-end later,
            # so a fill dated 03-31 beside a kept 03-27 would overwrite it (HOG
            # 2011 quarters: a 10-K table in thousands tagged as dollars)
            held = {(_month_end_str(e) or e) for (e, ff) in out if ff == freq}
            for (end, f), (val, filed, _) in pts.items():
                me = _month_end_str(end) or end
                if f != freq or me in held or not val or val <= 0:
                    continue
                before = [e for e in shared if e < end]
                after = [e for e in shared if e > end]
                if not (before and before[-1] in ok):
                    continue
                if after and after[0] in ok:  # agrees on both sides (§26)
                    lo, hi = sorted((refs[before[-1]], refs[after[0]]))
                elif (after  # older side only (§33): a sub-line on the newer side
                      and pts[(after[0], freq)][0] / refs[after[0]] < 1 / _REFERENCE_MAX_OFF
                      and _unbroken_run(seq, before[-1], end)):
                    lo = hi = refs[before[-1]]
                else:
                    continue
                if lo / _BRIDGE_MAX_JUMP <= val <= hi * _BRIDGE_MAX_JUMP:
                    out[(end, f)] = (val, filed, tag)
                    held.add(me)
    return out


def _merge_tags(
    facts: dict,
    col: str,
    tags: list[str],
    classify,
    currency: str,
    reference: dict[str, float] | None = None,
) -> dict[tuple[str, str], tuple[float, str, str]]:
    """Resolve one canonical column to {(period_end, freq): (value, first_filed, tag)}.

    Tags are tried in preference order; a later tag only fills (period, freq) keys
    the earlier tags didn't supply (so a mid-history tag switch keeps both eras).
    Within a single tag, the latest `filed` wins (restatements) — or the first
    `filed` for `_FIRST_FILED_COLS`. `first_filed` is always the earliest filing
    that reported the period (for `filed_date`). `classify` maps a datapoint to a
    freq label (or None to drop it). Facts dated after their own filing are dropped.

    `reference` ({month-end period_end: annual value}, Yahoo's) drops a whole tag
    whose annual values in the years both have are off by more than
    `_REFERENCE_MAX_OFF` (median) — see `_off_reference`; a later tag can then fill
    its periods.
    """
    keep_first = col in _FIRST_FILED_COLS
    chosen: dict[tuple[str, str], tuple[float, str, str]] = {}
    claimed: set[tuple[str, str]] = set()
    for tag in tags:
        concept = facts.get(tag)
        if not concept:
            continue
        pts = _pick_unit(concept.get("units", {}), col, currency)
        if not pts:
            continue
        # key -> (value, filed of that value, earliest filed for the period)
        this_tag: dict[tuple[str, str], tuple[float, str, str]] = {}
        for pt in pts:
            filed = pt.get("filed", "") or ""
            if pt.get("val") is None or (filed and pt.get("end", "") > filed):
                continue
            freq = classify(pt)
            if freq is None:
                continue
            key = (pt["end"], freq)
            prev = this_tag.get(key)
            if prev is None:
                this_tag[key] = (pt["val"], filed, filed)
                continue
            earliest = min(prev[2], filed)
            take = filed < prev[1] if keep_first else filed >= prev[1]
            this_tag[key] = (pt["val"], filed, earliest) if take else (prev[0], prev[1], earliest)
        if reference and _off_reference(this_tag, reference):
            continue  # another line than the reference's: don't use or claim it
        for key, (val, _, earliest) in this_tag.items():
            if key not in claimed:  # higher-preference tag already owns it -> skip
                chosen[key] = (val, earliest, tag)
        claimed |= set(this_tag)
    return chosen


def _first_filed_values(facts: dict, tag: str, classify, currency: str) -> dict[tuple[str, str], float]:
    """{(month-end period_end, freq): value} of one revenue tag as FIRST filed —
    before any later restatement (the seam test's exception, §26)."""
    concept = facts.get(tag)
    pts = _pick_unit(concept.get("units", {}), "total_revenue", currency) if concept else None
    first: dict[tuple[str, str], tuple[str, float]] = {}
    for pt in pts or []:
        filed = pt.get("filed", "") or ""
        if pt.get("val") is None or (filed and pt.get("end", "") > filed):
            continue
        freq = classify(pt)
        if freq is None:
            continue
        key = (_month_end_str(pt["end"]) or pt["end"], freq)
        if key not in first or filed < first[key][0]:
            first[key] = (filed, pt["val"])
    return {k: v for k, (_, v) in first.items()}


def _drop_share_spikes(
    points: dict[tuple[str, str], tuple[float, str, str]],
    spike_ratio: float = 2.0,
) -> dict[tuple[str, str], tuple[float, str, str]]:
    """Drop an isolated bad share-count point (one-off XBRL tagging noise).

    Share counts drift slowly period to period. A real split/buyback shifts the
    level and STAYS there — the point right after it sits close to ITS OWN
    successor, just far from what came before. A bad tag instead reverts right
    back next period, so it reads as far from BOTH chronological neighbors —
    that shape, not sheer size of the jump, is what marks it as noise rather
    than a real corporate action. Quarterly and annual points are merged into
    one chronological timeline first (a company's true share count doesn't
    care which report cadence sampled it).

    A rare cost: two independently-bad points close together can make the one
    good point between them look like the outlier too, dropping it along with
    the real noise. That's an acceptable trade — a dropped point just gets
    interpolated from its neighbors in sector_index.py, a small smoothing,
    versus leaving a wildly wrong share count driving the float-cap weighting
    for a whole quarter.
    """
    seq = sorted(points.items(), key=lambda kv: kv[0][0])  # by period_end
    dropped: set[tuple[str, str]] = set()
    for i in range(1, len(seq) - 1):
        key, (val, *_) = seq[i]
        _, (prev, *_) = seq[i - 1]
        _, (nxt, *_) = seq[i + 1]
        if prev <= 0 or nxt <= 0 or val <= 0:
            continue
        far_from_prev = val / prev > spike_ratio or prev / val > spike_ratio
        far_from_next = val / nxt > spike_ratio or nxt / val > spike_ratio
        if far_from_prev and far_from_next:
            dropped.add(key)
    return {k: v for k, v in points.items() if k not in dropped}


def _is_annual_form(form: str | None) -> bool:
    return bool(form) and str(form).startswith(_ANNUAL_FORMS)


def _full_year_source(form: str | None) -> bool:
    """Any filing except a quarterly report may carry a full-year figure."""
    return bool(form) and not str(form).startswith(_QUARTERLY_FORMS)


def _annual_flow_points(facts: dict) -> Iterator[dict]:
    """Every ~1-year flow fact of the mapped flow concepts, any unit."""
    for tags in FLOW_CONCEPTS.values():
        for tag in tags:
            concept = facts.get(tag)
            if not concept:
                continue
            for pts in concept.get("units", {}).values():
                for pt in pts:
                    if _flow_freq(pt.get("start"), pt.get("end")) == "annual":
                        yield pt


def _fye_months(facts: dict) -> set[int]:
    """The company's fiscal-year-end month(s): the month (snapped to month-end) of
    the LATEST annual-duration end in each annual-report filing (`accn`).

    A filing's latest annual end is its own fiscal year, never a comparative or a
    TTM figure, so a misdated or trailing-12-month fact can't add a month. A
    change of fiscal year shows up as a second month. A company with no annual
    report in XBRL (Canadian National files its results as 6-Ks; a new registrant
    has only an S-1) falls back to its other non-quarterly filings.
    """
    annual: dict[str, str] = {}
    other: dict[str, str] = {}
    for pt in _annual_flow_points(facts):
        form, accn = pt.get("form"), pt.get("accn")
        if not accn or not _full_year_source(form):
            continue
        latest = annual if _is_annual_form(form) else other
        if pt["end"] > latest.get(accn, ""):
            latest[accn] = pt["end"]
    months = set()
    for end in (annual or other).values():
        d = _to_date(end)
        if d:
            months.add(_month_end(d).month)
    return months


_REVENUE_TAGS = frozenset(FLOW_CONCEPTS["total_revenue"] + _REVENUE_BRIDGE_TAGS)


def _resolve_regular_years(facts: dict, regular: set[str]) -> set[str]:
    """The regular year ends that survive a fiscal-year change (fix list §34,
    2026-12-14): one year per ~12 months.

    At a change both calendars' annual reports are "regular", so two years can sit
    months apart: Royal Gold FY June-2021 beside calendar 2021 (a comparative in
    its 2022 10-K), L3Harris June-2019 beside calendar 2019, RBC Bearings' 10-K/A
    re-dating each year from 03-31 to 04-30. Ends are grouped by month-end; two
    groups < `_MIN_YEAR_GAP_DAYS` apart conflict, and the higher-ranked one wins:
      1. has a ~1-year revenue fact (Mirion's December rows are the pre-merger
         SPAC shell: net income only);
      2. is a filing's OWN fiscal year — the latest ~1-year end of an annual
         report — rather than a comparative only (drops Royal Gold Dec-2021,
         L3Harris Dec-2019);
      3. more annual reports carry it (drops RBC's April re-dating);
      4. more facts; then the newer end.
    """
    if len(regular) < 2:
        return regular
    groups: dict[date, set[str]] = {}
    for e in regular:
        d = _to_date(e)
        if d is not None:
            groups.setdefault(_month_end(d), set()).add(e)
    if len(groups) < 2:
        return regular
    has_rev: set[date] = set()
    own: set[date] = set()
    accns: dict[date, set[str]] = {}
    npts: dict[date, int] = {}
    latest: dict[str, str] = {}  # annual-report accn -> its latest ~1-year end
    for col, tags in FLOW_CONCEPTS.items():
        for tag in tags + (_REVENUE_BRIDGE_TAGS if col == "total_revenue" else []):
            for pts in facts.get(tag, {}).get("units", {}).values():
                for pt in pts:
                    if _flow_freq(pt.get("start"), pt.get("end")) != "annual":
                        continue
                    form, accn = pt.get("form"), pt.get("accn") or ""
                    if _is_annual_form(form) and pt["end"] > latest.get(accn, ""):
                        latest[accn] = pt["end"]
                    d = _to_date(pt["end"])
                    if d is None or (g := _month_end(d)) not in groups or not _full_year_source(form):
                        continue
                    npts[g] = npts.get(g, 0) + 1
                    if tag in _REVENUE_TAGS:
                        has_rev.add(g)
                    if _is_annual_form(form):
                        accns.setdefault(g, set()).add(accn)
    for end in latest.values():
        d = _to_date(end)
        if d is not None and _month_end(d) in groups:
            own.add(_month_end(d))
    ranked = sorted(groups, key=lambda g: (g in has_rev, g in own, len(accns.get(g, ())),
                                           npts.get(g, 0), g), reverse=True)
    kept: list[date] = []
    for g in ranked:
        if all(abs((g - k).days) >= _MIN_YEAR_GAP_DAYS for k in kept):
            kept.append(g)
    return set().union(*(groups[g] for g in kept))


def _fiscal_year_ends(facts: dict, fye_months: set[int]) -> set[str]:
    """Raw end dates of every accepted full-year flow, in two tiers.

    1. **Regular:** a ~1-year fact from an annual report ending in a fiscal-year-
       end month. Accepted, except at a fiscal-year change where two such years
       sit < `_MIN_YEAR_GAP_DAYS` apart: one is kept (`_resolve_regular_years`).
    2. **Fill-in:** a ~1-year fact from another non-quarterly filing in a fiscal-
       year-end month (a 6-K results release, an 8-K recast, a proxy table), or
       from an annual report at another month-end (a company that changed its
       year-end). Accepted, oldest first, only when it sits at least
       `_MIN_YEAR_GAP_DAYS` from every year already accepted — a merger filing
       carrying a partner's differently-dated years, or a misdated span, sits closer.

    Also labels balance-sheet (instant) dates: an instant on one of these dates is
    annual, otherwise quarterly.
    """
    regular: set[str] = set()
    fill_in: set[str] = set()
    for pt in _annual_flow_points(facts):
        form = pt.get("form")
        d = _to_date(pt.get("end"))
        if d is None or not _full_year_source(form):
            continue
        in_fye_month = _month_end(d).month in fye_months
        if in_fye_month and _is_annual_form(form):
            regular.add(pt["end"])
        elif in_fye_month or _is_annual_form(form):
            fill_in.add(pt["end"])
    resolved = _resolve_regular_years(facts, regular)
    accepted = [d for e in resolved if (d := _to_date(e))]
    kept: set[str] = set()
    for e in sorted(fill_in - regular):
        d = _to_date(e)
        if d is not None and all(abs((d - a).days) >= _MIN_YEAR_GAP_DAYS for a in accepted):
            kept.add(e)
            accepted.append(d)
    return resolved | kept


def extract_financials(symbol: str, facts: dict,
                       yahoo_revenue: dict[str, float] | None = None) -> pd.DataFrame:
    """Reshape one company's us-gaap facts into wide financials rows.

    Returns columns: symbol, period_end, freq, <canonical line items>, filed_date,
    quarter_sum_flag, is_complete, source, plus the internal `_rev_tag` (the
    revenue tag behind each row, used by `_write`'s seam test) and `_currency` (the
    company's one reporting currency, `_reporting_currency`), both dropped before
    the write — one row per (period_end, freq). Empty if nothing maps.

    `yahoo_revenue` ({month-end period_end: annual revenue}, the stored Yahoo
    rows) drops revenue tags that disagree with it in shared years (`_off_reference`).
    """
    fye_months = _fye_months(facts)
    fye = _fiscal_year_ends(facts, fye_months)
    year_dates = sorted({_month_end(d) for e in fye if (d := _to_date(e))})
    year_me = set(year_dates)

    def _off_year_instant(d: date) -> str | None:
        """An annual-report instant in a fiscal-year-end month but on no accepted
        year (§34): `annual` when >= `_MIN_YEAR_GAP_DAYS` from every year, else
        dropped — not a quarterly row: as the later filing it would overwrite the
        10-Q's value for that date (test 2026-12-14: 58 quarterly equity values
        replaced, e.g. a reverse-merger shell's equity statement)."""
        near = min((abs((d - y).days) for y in year_dates), default=None)
        return "annual" if near is None or near >= _MIN_YEAR_GAP_DAYS else None

    def _flow_freq_checked(pt: dict) -> str | None:
        freq = _flow_freq(pt.get("start"), pt.get("end"))
        if freq == "annual" and not (
            _full_year_source(pt.get("form")) and pt.get("end") in fye
        ):
            return None  # TTM figure in a 10-Q, or a misdated span
        return freq

    def _instant_freq(pt: dict) -> str | None:
        if pt.get("start"):  # instants must not carry a duration
            return None
        end = pt.get("end")
        if not end:
            return None
        if end in fye:
            return "annual"
        # A fiscal-year end the flows didn't capture: an annual report's balance
        # sheet in a fiscal-year-end month. (Not every 10-K instant: a cover-page
        # share count dated weeks after year-end must not become a "year".) Not
        # within `_MIN_YEAR_GAP_DAYS` of an accepted year in another month (§34).
        d = _to_date(end)
        if d is None:
            return "quarterly"
        me = _month_end(d)
        if _is_annual_form(pt.get("form")) and me.month in fye_months:
            return "annual" if me in year_me else _off_year_instant(d)
        return "quarterly"

    # column -> {(period_end, freq): (value, first_filed, tag)}
    currency = _reporting_currency(facts)
    cols: dict[str, dict[tuple[str, str], tuple[float, str, str]]] = {}
    for col, tags in FLOW_CONCEPTS.items():
        m = _merge_tags(facts, col, tags, _flow_freq_checked, currency,
                        yahoo_revenue if col == "total_revenue" else None)
        if col == "total_revenue":
            m = _bridge_revenue(facts, m, _flow_freq_checked, currency, yahoo_revenue)
        if m:
            cols[col] = m
    for col, tags in INSTANT_CONCEPTS.items():
        m = _merge_tags(facts, col, tags, _instant_freq, currency)
        if col in _SHARE_COUNT_COLS:
            m = _drop_share_spikes(m)
        if m:
            cols[col] = m

    if not cols:
        return pd.DataFrame()

    # Pivot the per-column maps into one row per (period_end, freq). period_end is
    # month-end-normalized here so EDGAR shares one date grid with yfinance.
    rows: dict[tuple[str, str], dict] = {}
    first_by_tag: dict[str, dict[tuple[str, str], float]] = {}
    for col, valmap in cols.items():
        for (end, freq), (val, filed, tag) in valmap.items():
            if col in _ALWAYS_NEGATIVE_COLS:
                val = -abs(val)
            elif col in _NEGATE_COLS:
                val = -val
            me = _month_end_str(end) or end
            row = rows.setdefault((me, freq), {"period_end": me, "freq": freq})
            row[col] = val
            if filed and (not row.get("filed_date") or filed < row["filed_date"]):
                row["filed_date"] = filed
            if col == "total_revenue":
                row["_rev_tag"] = tag
                if tag not in first_by_tag:
                    first_by_tag[tag] = _first_filed_values(facts, tag, _flow_freq_checked, currency)
                row["_rev_first"] = first_by_tag[tag].get((me, freq))

    out = pd.DataFrame(list(rows.values()))
    out.insert(0, "symbol", symbol)
    out["quarter_sum_flag"] = _quarter_sum_flags(out)
    present = [c for c in _COMPLETENESS_FIELDS if c in out.columns]
    out["is_complete"] = (
        out[present].notna().all(axis=1).astype(int) if present else 0
    )
    out["source"] = "edgar"
    out["_currency"] = currency  # internal, like _rev_tag: _write's Yahoo-currency check
    out = clean_financials(out)[0]
    out = repair_share_scale(out)[0]  # share counts tagged at the wrong 1,000^k
    return out.sort_values(["freq", "period_end"]).reset_index(drop=True)


# Four quarters vs the year (fix list §4): a gap above this flags the year.
_QUARTER_SUM_TOLERANCE = 0.02


def _shift_month_end(me: str, months: int) -> str | None:
    d = _to_date(me)
    if d is None:
        return None
    y, m = divmod(d.year * 12 + d.month - 1 + months, 12)
    return date(y, m + 1, calendar.monthrange(y, m + 1)[1]).isoformat()


def _quarter_sum_flags(out: pd.DataFrame) -> pd.Series:
    """Per row: 1 when an annual row's four quarters (ending 0/3/6/9 months before
    it) sum to more than 2% away from the annual `total_revenue` or `net_income`,
    0 when they agree, NULL when fewer than four quarters exist or for quarterly rows.
    """
    # float, not object: an object column is created as TEXT in SQLite
    flags = pd.Series(float("nan"), index=out.index, dtype="float64")
    q = out[out["freq"] == "quarterly"].set_index("period_end")
    for idx, row in out[out["freq"] == "annual"].iterrows():
        ends = [_shift_month_end(row["period_end"], -k) for k in (0, 3, 6, 9)]
        checked = False
        for col in ("total_revenue", "net_income"):
            if col not in out.columns or pd.isna(row.get(col)):
                continue
            vals = [q[col].get(e) if col in q.columns and e in q.index else None for e in ends]
            if any(v is None or pd.isna(v) for v in vals):
                continue
            checked = True
            total = sum(float(v) for v in vals if v is not None)
            annual = float(row[col])
            if abs(total - annual) > _QUARTER_SUM_TOLERANCE * max(abs(annual), 1.0):
                flags[idx] = 1.0
                break
        else:
            if checked:
                flags[idx] = 0.0
    return flags


class EDGARFinancials(BaseFetcher):
    """Deep-history financials backfill from SEC company-facts (additive-only)."""

    name = "edgar_financials"
    api = "edgar"
    applies_to = ("stock", "reit", "adr")  # same scope tier as yfinance financials
    target_db = "FINANCIALS_DB"
    table = "financials"
    write_mode = "upsert"
    upsert_key = ["symbol", "period_end", "freq"]
    # Refresh cadence (2026-11-11). EDGAR began as a one-time backfill (lock
    # 36500 days); it now also supplies columns Yahoo never has (filed_date,
    # non_interest_expense), so a company is re-fetched when a new filing can
    # exist — see staleness.edgar_not_due. The lock only spaces the tries. Each
    # re-fetch replaces the company's own EDGAR rows; `_keep_unreproduced_history`
    # guards stored years against a re-pointed company record.
    lock_days = settings.EDGAR_REFRESH_LOCK_DAYS

    def __init__(self, batch_size: int | None = None):
        super().__init__(batch_size)
        self._cik: dict[str, int] | None = None  # symbol -> CIK, lazy-loaded
        # Cover-page share counts staged by fetch_one, written with the batch
        # (data_layer/sec_cover_shares.py, fix list §36).
        self._cover: list[pd.DataFrame] = []

    def stale_symbols(self, candidates: list[str], status_db: "Database") -> set[str]:
        return staleness.financials_stale(
            candidates, fetch_status.last_fetched_dates(status_db, self.name)
        )

    def not_due_symbols(self, candidates: list[str]) -> set[str]:
        from core.database import Database

        with Database(settings.SYMBOLS_DB) as sdb:
            last = fetch_status.last_fetched_dates(sdb, self.name)
        return staleness.edgar_not_due(candidates, last)

    def run(self, symbols_df: pd.DataFrame, status_db: "Database", respect_lock: bool = True) -> dict:
        """Resolve CIKs for the due symbols up front (bulk ticker map + name-
        based fallback layers for anything still missing), then fetch normally.

        `fetch_one()` itself stays a plain dict lookup — no fallback logic
        inside the per-symbol loop. `select_due` is called here and again
        inside `super().run()`; a cheap DB read, not worth restructuring the
        base class to avoid.
        """
        due, _ = self.select_due(symbols_df, status_db, respect_lock)
        cik_map = self._cik_map()
        missing = [s for s in due if s.upper() not in cik_map]
        if missing:
            self._resolve_missing_ciks(missing)
        # The same map gives every symbol its integer CIK / company_id (fix list §25).
        from data_layer import symbols as symbols_mod

        symbols_mod.refresh_company_ids(status_db, self._cik_map())
        return super().run(symbols_df, status_db, respect_lock)

    # -- CIK resolution ----------------------------------------------------- #
    def _cik_map(self) -> dict[str, int]:
        """symbol -> CIK from SEC company_tickers.json (cached for the run).

        SEC tickers already use the hyphenated convention that is our canonical
        `symbol`, so they key directly. A CIK can own several tickers; each ticker
        maps to one CIK, which is the direction we need.
        """
        if self._cik is None:
            import requests

            resp = requests.get(
                SEC_TICKERS_URL,
                headers={"User-Agent": secrets.SEC_USER_AGENT},
                timeout=30,
            )
            resp.raise_for_status()
            self._cik = {
                rec["ticker"].strip().upper(): int(rec["cik_str"])
                for rec in resp.json().values()
                if rec.get("ticker") and rec.get("cik_str") is not None
            }
            self.log.info("EDGAR CIK map — %d tickers", len(self._cik))
        return self._cik

    def _resolve_missing_ciks(self, symbols: list[str]) -> None:
        """Layer 2 (bulk name registry) then Layer 3 (per-symbol browse-edgar)
        for symbols missing from the primary ticker map. Conservative
        throughout — only a unique single-CIK match is accepted at either
        layer; ambiguous or unmatched symbols are simply left out of
        `self._cik`, which `fetch_one()` already treats as "nothing to add".
        """
        import requests

        from core.database import Database

        assert self._cik is not None
        with Database(settings.SYMBOLS_DB) as sdb:
            placeholders = ", ".join("?" for _ in symbols)
            names = sdb.query(
                f"SELECT symbol, name FROM symbols WHERE symbol IN ({placeholders})",
                symbols,
            )
        # Only real names: rows from the SEC mutual-fund list carry none (NaN), and
        # since the 2026-11-12 type correction some of them are stocks / ADRs here.
        name_by_symbol = {s: n for s, n in zip(names["symbol"], names["name"])
                          if isinstance(n, str) and n.strip()}

        # Layer 2: bulk name-keyed registry — every SEC filer ever, ~1M entries,
        # one request. SEC_TICKERS_URL only covers a curated ~10k active-ticker
        # subset; this is the broader, name-only fallback.
        resp = requests.get(
            CIK_LOOKUP_URL, headers={"User-Agent": secrets.SEC_USER_AGENT}, timeout=60
        )
        resp.raise_for_status()
        registry: dict[str, set[int]] = {}
        for line in resp.text.splitlines():
            parts = line.split(":")
            if len(parts) < 3 or not parts[1].isdigit():
                continue
            registry.setdefault(_norm_name(parts[0]), set()).add(int(parts[1]))

        still_missing = []
        for sym in symbols:
            nm = name_by_symbol.get(sym)
            ciks = None
            if nm:
                ciks = registry.get(_norm_name(nm)) or registry.get(
                    _norm_name(_clean_security_suffix(nm))
                )
            if ciks and len(ciks) == 1:
                self._cik[sym.upper()] = next(iter(ciks))
            else:
                still_missing.append(sym)

        resolved_l2 = len(symbols) - len(still_missing)
        if resolved_l2:
            self.log.info(
                "EDGAR CIK fallback — %d/%d resolved via name registry",
                resolved_l2, len(symbols),
            )

        # Layer 3: browse-edgar per-symbol company search (prefix match against
        # SEC's registered, usually-abbreviated name) — one request each, so
        # only run against whatever Layer 2 couldn't resolve.
        resolved_l3 = 0
        for sym in still_missing:
            nm = name_by_symbol.get(sym)
            query = _browse_query_name(nm) if nm else sym
            try:
                cik = self._browse_edgar_lookup(query)
            except Exception as exc:  # transient SEC errors (e.g. 503) skip, not crash
                self.log.debug("‖ browse-edgar lookup failed for %s: %s", sym, exc)
                continue
            if cik is not None:
                self._cik[sym.upper()] = cik
                resolved_l3 += 1
        if resolved_l3:
            self.log.info(
                "EDGAR CIK fallback — %d/%d resolved via browse-edgar",
                resolved_l3, len(still_missing),
            )

    @sleep_and_retry
    @limits(calls=settings.RATE_LIMITS["edgar"][0], period=settings.RATE_LIMITS["edgar"][1])
    def _browse_edgar_lookup(self, query_name: str) -> int | None:
        """One browse-edgar company-name search; a CIK only for a single,
        unambiguous match — never guesses among multiple hits.
        """
        import requests

        resp = requests.get(
            BROWSE_EDGAR_URL,
            params={
                "action": "getcompany", "company": query_name, "type": "10-K",
                "dateb": "", "owner": "include", "count": "10", "output": "atom",
            },
            headers={"User-Agent": secrets.SEC_USER_AGENT},
            timeout=45,
        )
        resp.raise_for_status()
        ciks = set(re.findall(r"<cik>(\d+)</cik>", resp.text))
        return int(next(iter(ciks))) if len(ciks) == 1 else None

    def fetch_one(self, symbol: str) -> pd.DataFrame | None:
        import requests

        cik = self._cik_map().get(symbol.upper())
        if cik is None:  # not an SEC domestic filer (e.g. many ADRs) -> nothing to add
            return None

        resp = requests.get(
            COMPANYFACTS_URL.format(cik=cik),
            headers={"User-Agent": secrets.SEC_USER_AGENT},
            timeout=60,
        )
        if resp.status_code == 404:  # filer exists but has no XBRL facts
            return None
        resp.raise_for_status()
        all_facts = resp.json().get("facts", {})
        # Cover-page share counts ride the same response (fix list §36).
        self._cover.append(sec_cover_shares.from_facts(symbol, all_facts))
        facts = all_facts.get("us-gaap", {})
        if not facts:
            return None
        rows = extract_financials(symbol, facts, self._yahoo_revenue(symbol))
        if rows.empty:
            return None
        # Rate-regulated (ASC 980) detection — a per-COMPANY fact, not a
        # per-period one, so it rides along just long enough for _write() to
        # split it off into symbols.db; it never reaches financials.db itself.
        rows["regulatory"] = int(_has_regulatory_data(facts))
        return rows

    def _yahoo_revenue(self, symbol: str) -> dict[str, float]:
        """{month-end period_end: revenue} of the symbol's stored Yahoo annual rows —
        the reference for the same-year revenue test (`_off_reference`)."""
        from core.database import Database

        with Database(settings.FINANCIALS_DB) as db:
            if not db.table_exists(self.table) or "source" not in db.columns(self.table):
                return {}
            y = db.query(
                f'SELECT period_end, total_revenue FROM "{self.table}" WHERE symbol = ? '
                "AND freq = 'annual' AND (source IS NULL OR source != 'edgar') "
                "AND total_revenue > 0",
                [symbol],
            )
        return {(_month_end_str(pe) or pe): float(v)
                for pe, v in zip(y["period_end"], y["total_revenue"])}

    # -- additive-only write ------------------------------------------------ #
    def _write(self, db: "Database", rows: pd.DataFrame) -> None:
        """Write a batch: replace each company's own EDGAR rows, fill only periods
        yfinance doesn't already own, and put the EDGAR-only columns on the ones it does.

        EDGAR is a fallback and must never overwrite — or duplicate — a period
        yfinance already covers. Both sources sit on a month-end grid (EDGAR is
        normalized at extraction; yfinance already month-ends), so a plain
        (symbol, period_end, freq) match cleanly identifies the shared fiscal
        period: any incoming EDGAR period already present from a non-edgar source
        is dropped, leaving EDGAR to fill only the genuinely older years.

        Each fetched company's previous `source='edgar'` rows are deleted first, so
        a period the current rules no longer produce (a quarter-end "year", a future
        date) disappears instead of lingering — the same reasoning as OHLCV's
        replace_by. Columns Yahoo never supplies (`_EDGAR_ONLY_COLS`) are also
        written onto the Yahoo-owned periods; Yahoo's upsert only touches the
        columns it sends, so nothing overwrites them.
        """
        cover, self._cover = self._cover, []
        sec_cover_shares.write(db, cover)
        if rows.empty:
            return
        self._write_regulatory_flag(rows)
        fin_rows, other_ccy = self._drop_other_currency(rows.drop(columns=["regulatory"]))
        self._delete_edgar_rows(db, other_ccy)
        fin_rows = self._keep_unreproduced_history(db, fin_rows)
        if fin_rows.empty:
            return
        syms = fin_rows["symbol"].unique().tolist()
        yf_rows = self._yf_rows(db, syms)
        fin_rows = self._seam_check(fin_rows, yf_rows)
        fin_rows, owned = self._split_yf_owned(fin_rows, yf_rows)
        fin_rows = self._drop_near_yahoo_years(fin_rows, yf_rows)
        fin_rows = fin_rows.drop(columns=["_rev_tag", "_rev_first", "_currency"], errors="ignore")
        self._log_lost_revenue_years(db, fin_rows, yf_rows)
        self._delete_edgar_rows(db, syms)
        if not fin_rows.empty:
            super()._write(db, fin_rows)
        self._write_edgar_only(db, owned)
        self._fill_yahoo_per_share(db, owned)

    def _delete_edgar_rows(self, db: "Database", syms: list[str]) -> None:
        """Delete these companies' stored `source='edgar'` rows."""
        if not syms or not db.table_exists(self.table) or "source" not in db.columns(self.table):
            return
        placeholders = ", ".join("?" for _ in syms)
        db.execute(
            f'DELETE FROM "{self.table}" WHERE source = \'edgar\' '
            f"AND symbol IN ({placeholders})",
            syms,
        )

    def _drop_other_currency(self, rows: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
        """(rows without the companies whose SEC currency differs from Yahoo's
        `financialCurrency`, those companies).

        Their SEC history is in another currency than the Yahoo years it would
        join (Petrobras and Vale filed in USD, Yahoo reports BRL; 2026-11-22), so
        growth across the hand-over would mix currencies. Their EDGAR rows are
        dropped and the stored ones deleted; the analysis keeps Yahoo's years only.
        A company with no Yahoo currency keeps its SEC rows.
        """
        from core.database import Database

        if "_currency" not in rows.columns:
            return rows, []
        syms = rows["symbol"].unique().tolist()
        with Database(settings.QUOTES_DB) as qdb:
            if not qdb.table_exists("quotes") or "financialCurrency" not in qdb.columns("quotes"):
                return rows, []
            yahoo = qdb.query(
                "SELECT symbol, financialCurrency FROM quotes "
                f"WHERE symbol IN ({', '.join('?' for _ in syms)})",
                syms,
            )
        yahoo_ccy = {s: c for s, c in zip(yahoo["symbol"], yahoo["financialCurrency"])
                     if isinstance(c, str) and c}
        ours = rows.groupby("symbol")["_currency"].first()
        other = [s for s, c in ours.items() if s in yahoo_ccy and yahoo_ccy[s] != c]
        if not other:
            return rows, []
        self.log.info(
            "EDGAR — dropped SEC history in another currency than Yahoo's for %d companies: %s",
            len(other), ", ".join(f"{s} ({ours[s]} vs {yahoo_ccy[s]})" for s in other),
        )
        return rows[~rows["symbol"].isin(other)], other

    # Safety net for the replace-on-fetch: a new fetch may not wipe out stored
    # fiscal years it can't reproduce. Seen 2026-11-11: the SEC re-pointed NAVI and
    # XPRO at new holding-company records with almost no history, and SUPN at
    # another company. More than this many lost calendar years -> keep the old rows.
    _GUARD_MAX_LOST_YEARS = 1
    guard_history = True

    def _keep_unreproduced_history(self, db: "Database", rows: pd.DataFrame) -> pd.DataFrame:
        """Drop the companies whose fetch would lose stored fiscal years (with
        revenue or net income), so their existing EDGAR rows stay untouched."""
        if not self.guard_history or not db.table_exists(self.table):
            return rows
        syms = rows["symbol"].unique().tolist()
        stored = db.query(
            f'SELECT symbol, substr(period_end, 1, 4) AS y FROM "{self.table}" '
            "WHERE source = 'edgar' AND freq = 'annual' "
            "AND (total_revenue IS NOT NULL OR net_income IS NOT NULL) "
            f"AND symbol IN ({', '.join('?' for _ in syms)})",
            syms,
        )
        if stored.empty:
            return rows
        real_cols = [c for c in ("total_revenue", "net_income") if c in rows.columns]
        new = rows[(rows["freq"] == "annual") & rows[real_cols].notna().any(axis=1)] if real_cols else rows.iloc[0:0]
        new_years = set(zip(new["symbol"], new["period_end"].str[:4]))
        lost = (
            stored[[(s, y) not in new_years for s, y in zip(stored["symbol"], stored["y"])]]
            .groupby("symbol").size()
        )
        guarded = lost[lost > self._GUARD_MAX_LOST_YEARS]
        if guarded.empty:
            return rows
        self.log.warning(
            "EDGAR — kept stored history for %d companies whose new fetch would lose "
            "fiscal years (company record changed?): %s",
            len(guarded), ", ".join(f"{s} ({n})" for s, n in guarded.items()),
        )
        return rows[~rows["symbol"].isin(guarded.index)]

    # Revenue seam test (fix list §13, step 3): the oldest-to-newest hand-over from
    # EDGAR to Yahoo. Revenue that far off while assets barely moved is a sub-line tag.
    _SEAM_REVENUE_RATIO = 3.0
    _SEAM_ASSETS_RATIO = 1.5

    def _yf_rows(self, db: "Database", syms: list[str]) -> pd.DataFrame:
        """Stored non-EDGAR rows for `syms`: keys, the two seam-test columns, and net
        income (`_drop_near_yahoo_years` needs a Yahoo year with real figures)."""
        cols = ["symbol", "period_end", "freq", "total_revenue", "total_assets", "net_income"]
        if not db.table_exists(self.table):
            return pd.DataFrame(columns=cols)
        existing = set(db.columns(self.table))
        sel = ", ".join(c if c in existing else f"NULL AS {c}" for c in cols)
        where = "source IS NULL OR source != 'edgar'" if "source" in existing else "1=1"
        placeholders = ", ".join("?" for _ in syms)
        return db.query(
            f'SELECT {sel} FROM "{self.table}" WHERE symbol IN ({placeholders}) AND ({where})',
            syms,
        )

    @staticmethod
    def _tag_matches_yahoo(rows: pd.DataFrame, sym: str, tag, first_yf: pd.Series) -> bool:
        """True when the tag's annual value AS FIRST FILED agrees with Yahoo's (within
        `_REFERENCE_MAX_OFF`) in Yahoo's FIRST year — then it is the same line at the
        seam, and the jump is a real change (fix list §26: Carnival FY2021 1.9B vs
        FY2022 12.2B, the tag's first-filed 12.168 vs Yahoo's 12.169 for FY2022).

        First filed, at the seam: a later restatement can make an older tag agree
        with Yahoo after a separation (WDC's FY2023 restated to 6.3B, hard drives
        only, after the SanDisk spin-off; as filed 12.3B), while its earlier years
        still hold the whole old company (17-20B)."""
        if "_rev_first" not in rows.columns:
            return False
        mine = rows[(rows["symbol"] == sym) & (rows["freq"] == "annual")
                    & (rows["_rev_tag"] == tag) & (rows["period_end"] == first_yf["period_end"])]
        v = pd.to_numeric(mine["_rev_first"], errors="coerce").dropna()
        return bool(len(v)) and bool(
            1 / _REFERENCE_MAX_OFF <= v.iloc[0] / first_yf["total_revenue"] <= _REFERENCE_MAX_OFF)

    def _seam_check(self, rows: pd.DataFrame, yf_rows: pd.DataFrame) -> pd.DataFrame:
        """NULL a company's EDGAR revenue from one tag when its last EDGAR year before
        Yahoo's first year is > 3x off Yahoo's revenue while assets moved < 1.5x —
        unless the same tag, as first filed, agrees with Yahoo in Yahoo's first year (§26)."""
        if "total_revenue" not in rows.columns or "_rev_tag" not in rows.columns or yf_rows.empty:
            return rows
        yf_ann = yf_rows[(yf_rows["freq"] == "annual")
                         & yf_rows["total_revenue"].gt(0) & yf_rows["total_assets"].gt(0)]
        first_yf = yf_ann.sort_values("period_end").groupby("symbol").first()
        nulled = 0
        for sym, yf in first_yf.iterrows():
            ed = rows[(rows["symbol"] == sym) & (rows["freq"] == "annual")
                      & (rows["period_end"] < yf["period_end"])
                      & rows["total_revenue"].gt(0)]
            if "total_assets" in rows.columns:
                ed = ed[ed["total_assets"].gt(0)]
            else:
                continue
            if ed.empty:
                continue
            last = ed.sort_values("period_end").iloc[-1]
            rev_ratio = last["total_revenue"] / yf["total_revenue"]
            assets_ratio = last["total_assets"] / yf["total_assets"]
            rev_off = rev_ratio > self._SEAM_REVENUE_RATIO or rev_ratio < 1 / self._SEAM_REVENUE_RATIO
            assets_close = 1 / self._SEAM_ASSETS_RATIO <= assets_ratio <= self._SEAM_ASSETS_RATIO
            if rev_off and assets_close and not self._tag_matches_yahoo(rows, sym, last["_rev_tag"], yf):
                hit = (rows["symbol"] == sym) & (rows["_rev_tag"] == last["_rev_tag"])
                rows.loc[hit, "total_revenue"] = None
                nulled += 1
        if nulled:
            self.log.info("EDGAR — revenue seam test nulled a sub-line revenue tag for %d companies", nulled)
        return rows

    def _write_regulatory_flag(self, rows: pd.DataFrame) -> None:
        """Set each symbol's rate-regulated status in symbols.db — set once,
        never needs refreshing (it's a structural fact, not a time series), and
        living on the per-company table means a new yfinance financials row
        next year has nothing to do with it.
        """
        from core.database import Database

        flags = rows.groupby("symbol", as_index=False)["regulatory"].max()
        with Database(settings.SYMBOLS_DB) as sdb:
            sdb.upsert("symbols", flags, "symbol")

    def _split_yf_owned(
        self, rows: pd.DataFrame, yf_rows: pd.DataFrame
    ) -> tuple[pd.DataFrame, pd.DataFrame]:
        """(periods yfinance doesn't own, Yahoo-owned matches with the STORED key).

        The second frame carries `_EDGAR_ONLY_COLS` keyed by the stored yfinance
        `period_end`, ready for `_write_edgar_only`.
        """
        if yf_rows.empty:
            return rows, pd.DataFrame()
        # Month-end normalize the stored side too, so a yfinance row that isn't
        # already a clean month-end still lines up with EDGAR's normalized grid.
        owned = {
            (s, _month_end_str(pe), fr): pe
            for s, pe, fr in zip(yf_rows["symbol"], yf_rows["period_end"], yf_rows["freq"])
        }
        stored_pe = [
            owned.get((s, pe, fr))
            for s, pe, fr in zip(rows["symbol"], rows["period_end"], rows["freq"])
        ]
        is_owned = pd.Series([pe is not None for pe in stored_pe], index=rows.index)
        kept = rows[~is_owned]
        matched = rows[is_owned].copy()
        matched["period_end"] = [pe for pe in stored_pe if pe is not None]
        if len(matched):
            self.log.info(
                "EDGAR — kept %d new periods, skipped %d already owned by yfinance",
                len(kept), len(matched),
            )
        return kept, matched

    @staticmethod
    def _annual_dates(df: pd.DataFrame, cols: tuple[str, ...]) -> dict[str, pd.DatetimeIndex]:
        """{symbol: period_end dates of its annual rows with any of `cols` filled}."""
        present = [c for c in cols if c in df.columns]
        if df.empty or not present:
            return {}
        a = df[(df["freq"] == "annual") & df[present].notna().any(axis=1)]
        return {s: pd.DatetimeIndex(pd.to_datetime(g["period_end"]))
                for s, g in a.groupby("symbol")}

    def _drop_near_yahoo_years(self, rows: pd.DataFrame, yf_rows: pd.DataFrame) -> pd.DataFrame:
        """Drop SEC annual rows < `_MIN_YEAR_GAP_DAYS` from a Yahoo annual row with
        revenue or net income (fix list §34): the same 12 months under another date
        (a fiscal-year change), or a merger partner's year (Republic Airways' SEC
        FY Sep-2023 is Mesa's, beside Yahoo's calendar 2023). Yahoo stays primary."""
        ydates = self._annual_dates(yf_rows, ("total_revenue", "net_income"))
        if rows.empty or not ydates:
            return rows
        ann = rows[rows["freq"] == "annual"]
        drop = []
        for idx, sym, pe in zip(ann.index, ann["symbol"], ann["period_end"]):
            yd = ydates.get(sym)
            if yd is not None and ((yd - pd.Timestamp(pe)).days.to_series().abs()
                                   < _MIN_YEAR_GAP_DAYS).any():
                drop.append(idx)
        if drop:
            self.log.info("EDGAR — dropped %d SEC years overlapping a Yahoo year (%d companies)",
                          len(drop), rows.loc[drop, "symbol"].nunique())
        return rows.drop(index=drop)

    def _log_lost_revenue_years(self, db: "Database", rows: pd.DataFrame,
                                yf_rows: pd.DataFrame) -> None:
        """Log the companies whose stored SEC revenue years the new fetch leaves
        without revenue, with no new or Yahoo revenue year within
        `_MIN_YEAR_GAP_DAYS` (fix list §33: Herc's FY2018-20 went silently). Log
        only — a stored value is not kept: earlier fixes blank bad revenue on purpose."""
        if rows.empty or not db.table_exists(self.table) or "source" not in db.columns(self.table):
            return
        syms = rows["symbol"].unique().tolist()
        stored = db.query(
            f'SELECT symbol, period_end FROM "{self.table}" WHERE source = \'edgar\' '
            "AND freq = 'annual' AND total_revenue IS NOT NULL "
            f"AND symbol IN ({', '.join('?' for _ in syms)})", syms)
        new = self._annual_dates(rows, ("total_revenue",))
        for s, d in self._annual_dates(yf_rows, ("total_revenue",)).items():
            new[s] = new[s].append(d) if s in new else d
        lost: dict[str, int] = {}
        for sym, pe in zip(stored["symbol"], stored["period_end"]):
            have = new.get(sym)
            if have is None or not ((have - pd.Timestamp(pe)).days.to_series().abs()
                                    < _MIN_YEAR_GAP_DAYS).any():
                lost[sym] = lost.get(sym, 0) + 1
        if lost:
            top = sorted(lost.items(), key=lambda kv: -kv[1])[:20]
            self.log.warning(
                "EDGAR — %d companies lose stored SEC revenue years with no replacement: %s%s",
                len(lost), ", ".join(f"{s} ({n})" for s, n in top), " …" if len(lost) > 20 else "")

    def _fill_yahoo_per_share(self, db: "Database", owned: pd.DataFrame) -> int:
        """Fill EMPTY EPS / average-share cells of Yahoo-owned periods from the SEC
        figures for the same period (Yahoo stopped sending these lines on 2026-12-06).

        Only where the stored Yahoo cell is NULL — Yahoo stays the primary source —
        and only when the SEC net income agrees with Yahoo's within
        `_PER_SHARE_FILL_NI_MAX_OFF` (same period, same company basis). Filled rows
        get `per_share_source = 'edgar'`. SEC share figures are first-filed (their
        filing's split basis), so the Yahoo split restatement runs afterwards.
        Yahoo's next fetch keeps them (`YFinanceFinancials._keep_stored_values`).
        Returns the cells filled."""
        cols = [c for c in _PER_SHARE_FILL_COLS if c in owned.columns]
        if owned.empty or not cols or "net_income" not in owned.columns:
            return 0
        existing = set(db.columns(self.table))
        if not set(cols) <= existing:
            return 0
        key = list(self.upsert_key)
        syms = owned["symbol"].unique().tolist()
        stored = db.query(
            f'SELECT {", ".join(key + cols + ["net_income"])} FROM "{self.table}" '
            f"WHERE source = 'yfinance' AND symbol IN ({', '.join('?' for _ in syms)})", syms)
        if stored.empty:
            return 0
        m = owned[key + cols + ["net_income"]].merge(stored, on=key, suffixes=("_sec", ""))
        ni_s, ni_y = (pd.to_numeric(m[c], errors="coerce") for c in ("net_income_sec", "net_income"))
        same = (ni_s.notna() & ni_y.notna() & (ni_y != 0)
                & ((ni_s - ni_y).abs() <= _PER_SHARE_FILL_NI_MAX_OFF * ni_y.abs()))
        same &= self._per_share_plausible(m, stored, ni_y)
        filled, touched = 0, pd.Series(False, index=m.index)
        for col in cols:
            take = same & m[col].isna() & pd.to_numeric(m[f"{col}_sec"], errors="coerce").notna()
            if take.any():
                part = m.loc[take, key + [f"{col}_sec"]].rename(columns={f"{col}_sec": col})
                db.upsert(self.table, part, key=key)
                filled += int(take.sum())
                touched |= take
        if touched.any():
            db.upsert(self.table, m.loc[touched, key].assign(per_share_source="edgar"), key=key)
            changed = m.loc[touched, "symbol"].unique().tolist()
            split_events.restate_financials(db, symbols=changed)
            self.log.info("EDGAR — filled %d empty Yahoo EPS / share cells for %d companies",
                          filled, len(changed))
        return filled

    @staticmethod
    def _per_share_plausible(m: pd.DataFrame, stored: pd.DataFrame, ni_y: pd.Series) -> pd.Series:
        """Row checks before the SEC per-share fill (trial 2026-12-13: CLDWW, a
        warrant line, had SEC counts at the wrong scale — 4,302 shares — and EPS
        signs opposite to its net income):
          * Yahoo's net income / SEC diluted shares within 0.8-1.25x of SEC diluted
            EPS (when |EPS| >= 0.05; a wrong sign fails);
          * SEC diluted shares within 0.5-2x of the company's nearest stored Yahoo
            diluted count, when it has one (a wrong scale fails)."""
        eps = pd.to_numeric(m["diluted_eps_sec"], errors="coerce")
        sh = pd.to_numeric(m["diluted_average_shares_sec"], errors="coerce")
        ok = pd.Series(True, index=m.index)
        test = eps.abs().ge(0.05) & sh.gt(0)
        ratio = ni_y / sh / eps
        ok &= ~test | ratio.between(0.8, 1.25)
        ok &= sh.isna() | sh.gt(0)
        ref = stored.dropna(subset=["diluted_average_shares"])
        ref = ref[pd.to_numeric(ref["diluted_average_shares"], errors="coerce") > 0]
        by_sym = {s: g.sort_values("period_end") for s, g in ref.groupby("symbol")}
        for i in m.index[sh.gt(0)]:
            g = by_sym.get(m.at[i, "symbol"])
            if g is None:
                continue
            d = (pd.to_datetime(g["period_end"]) - pd.Timestamp(m.at[i, "period_end"])).abs()
            near = float(g.loc[d.idxmin(), "diluted_average_shares"])
            if not 0.5 <= sh[i] / near <= 2.0:
                ok[i] = False
        return ok

    def _write_edgar_only(self, db: "Database", owned: pd.DataFrame) -> None:
        """Fill `_EDGAR_ONLY_COLS` on Yahoo-owned periods (only non-NULL values)."""
        cols = [c for c in _EDGAR_ONLY_COLS if c in owned.columns]
        if owned.empty or not cols:
            return
        key = list(self.upsert_key)
        for col in cols:
            part = owned.loc[owned[col].notna(), key + [col]]
            if not part.empty:
                db.upsert(self.table, part, key=key)
