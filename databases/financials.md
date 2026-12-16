# financials.db — income statement, balance sheet and cash flow history

Reported financial statements for operating companies, annual and quarterly, merged into one wide table.
Recent periods come from Yahoo Finance; older history (often back to ~2008, sometimes much earlier) is filled in from SEC EDGAR XBRL filings.

Join key: `symbol` (see `symbols.md` for shared conventions). Snapshot (2026-11-22): ~331k rows, ~8.3k symbols, 360 columns.

## Table `financials` — one row per (symbol, period_end, freq)

- **`symbol`**, **`period_end`**, **`freq`** (unique key).
  - **`period_end`** — fiscal period end, snapped to a calendar month-end (e.g. Apple's 52/53-week years all land on `YYYY-09-30`).
  - **`freq`** — `annual` (fiscal year) or `quarterly` (one fiscal quarter).
- **`source`** — `yfinance` or `edgar` (which source wrote this row).
- **`is_complete`** — 1 when both `total_revenue` and `net_income` are present.
- Every other column is one statement line item, named after Yahoo's line-item label in lower case with underscores (e.g. "Total Revenue" → `total_revenue`). Most columns are sparse.

Only `stock`, `adr` and REIT-type stocks have rows. No funds, ETFs or preferreds — rows of a symbol typed anything else are deleted after every type correction (since 2026-11-12; ~340 preferreds and SPACs had carried their issuer's statements).

## Source 1 — Yahoo Finance (recent window)

- Yahoo Finance's income statement, balance sheet and cash-flow statement, annual and quarterly.
- Yahoo's free data covers only ~4-5 fiscal years and ~5-7 quarters, so this source only reaches a few years back.
- All ~350 Yahoo line items are kept. Key ones: `total_revenue`, `cost_of_revenue`, `gross_profit`, `operating_income`, `ebit`, `ebitda`, `pretax_income`, `tax_provision`, `net_income`, `basic_eps`, `diluted_eps`, `diluted_average_shares`, `total_assets`, `current_assets`, `total_liabilities_net_minority_interest`, `current_liabilities`, `stockholders_equity`, `total_debt`, `net_debt`, `cash_and_cash_equivalents`, `invested_capital`, `working_capital`, `retained_earnings`, `ordinary_shares_number`, `share_issued`, `operating_cash_flow`, `capital_expenditure`, `free_cash_flow`, `cash_dividends_paid`, `repurchase_of_capital_stock`, `stock_based_compensation`.
- New fetches update existing periods and add new ones, so periods that age out of Yahoo's window stay stored.
- **When a company is fetched:** due once its next statement can exist (last quarter-end + 91 + `FINANCIALS_REPORT_LAG_DAYS` days) **or** — since 2026-11-12 — as soon as its earnings history (`signals.earnings_surprise`) shows a reported quarter newer than the newest stored one. 462 of 4,657 companies were a quarter behind that day.
  - Since 2026-12-05 only Yahoo's own rows count for the Yahoo fetch: EDGAR's newer quarters had made 3,543 companies look current, so their Yahoo statements went unfetched from June to December.
  - Also due: a real split after the last fetch, including the split part of a split + spin-off (`staleness.split_since_fetch`).
- **A line Yahoo leaves out keeps its stored value** (since 2026-12-06, `YFinanceFinancials._keep_stored_values`): a NULL in a Yahoo response never replaces a stored value of a row that is already Yahoo's. Before, the batch upsert wrote it over: Yahoo's share/EPS outage on 2026-12-06 blanked 5,624 diluted counts (refilled from backup). A row the SEC data filled first is still taken over whole by Yahoo.
- **Leftover periods are skipped** (since 2026-11-11): Yahoo lists its oldest year (and some odd quarters) with no revenue, net income or total assets — only a few minor lines. Those periods are not stored, so the EDGAR backfill can fill them (AAPL FY2021, MSFT FY2021-22 used to be empty).

## Source 2 — SEC EDGAR (deep history backfill)

- From the SEC "company facts" XBRL API (`data.sec.gov/api/xbrl/companyfacts`), keyed by the company's CIK.
- **Additive only**: an EDGAR period is written only if Yahoo doesn't already own that (period_end, freq). EDGAR never overwrites a Yahoo value.
  - **Exception — EDGAR-only columns** (`filed_date`, `non_interest_expense`) are also written onto Yahoo-owned periods, since Yahoo never supplies them.
  - **Exception — empty Yahoo EPS / shares** (since 2026-12-13, `_fill_yahoo_per_share`): Yahoo has sent no `diluted_eps`, `basic_eps`, `diluted_average_shares`, `basic_average_shares` since 2026-12-06. An empty cell of a Yahoo-owned period is filled from the SEC figure for that period, only when:
    - the SEC net income agrees with Yahoo's within 10% (same period, same company basis);
    - Yahoo's net income / SEC diluted shares is within 0.8-1.25x of SEC diluted EPS (when |EPS| ≥ 0.05);
    - SEC diluted shares are within 0.5-2x of the company's nearest stored Yahoo count, when it has one (CLDWW: SEC counts at the wrong scale).
    - Filled rows get **`per_share_source = 'edgar'`**; the Yahoo split restatement runs afterwards (SEC counts are first-filed). Yahoo's later fetches keep them (empty cells never overwrite), and when Yahoo sends its own EPS / shares again they replace the SEC values and the marker is cleared.
    - **Known limits:** fiscal Q4 quarters stay empty (the SEC has Q4 only inside the annual report); foreign 20-F filers get annual rows only; non-SEC filers stay empty.
- **Refresh:** re-fetched only to pick up a new filing — when a company's newest period has no `filed_date` yet, from `FINANCIALS_REPORT_LAG_DAYS` after the period end, at most every `EDGAR_REFRESH_LOCK_DAYS` (30), until `EDGAR_REFRESH_WINDOW_DAYS` (120) after it (since 2026-11-11; before, fetched once per company). Each fetch **replaces** that company's previous EDGAR rows. Last full fetch: 2026-11-11 (one-time re-fetch for the fix list); partial re-fetches 2026-11-22 for the currency and revenue-tag rules below (`scripts/refetch_edgar_currency.py`, `scripts/refetch_edgar_revenue.py`); 2026-12-06 for the revenue bridge fill and seam exception (`scripts/refetch_edgar_revenue_gaps.py`, 3,304 companies, then twice for 302 of them after two fixes); 2026-12-13 for the empty Yahoo EPS / share fill (`scripts/fill_yahoo_per_share_from_sec.py`, 4,613 companies); 2026-12-14 for the fiscal-year-change and older-side bridge rules (`scripts/refetch_edgar_year_overlaps.py`, 550 companies).
- Only a curated subset of columns is filled, mapped from US-GAAP tags (several tags tried in order, to survive tag changes over the years):
  - Flows: `total_revenue` (broad `Revenues` tried first, then `RevenuesNetOfInterestExpense` — banks' / brokers' / card issuers' total, since 2026-11-22), `cost_of_revenue`, `gross_profit`, `operating_income`, `pretax_income`, `tax_provision`, `net_income`, `research_and_development`, `interest_expense`, `basic_eps`, `diluted_eps`, `diluted_average_shares`, `basic_average_shares`, `non_interest_expense` (banks), `operating_cash_flow`, `capital_expenditure`, `investing_cash_flow`, `financing_cash_flow`, `cash_dividends_paid`.
  - Balance sheet: `total_assets`, `current_assets`, `total_liabilities_net_minority_interest`, `current_liabilities`, `stockholders_equity`, `cash_and_cash_equivalents`, `retained_earnings`, `inventory`, `long_term_debt`, `ordinary_shares_number`, `share_issued`.
- **`freq`:** ~1 quarter = quarterly. Year-to-date (6/9-month) figures are dropped. ~1 year = annual in two tiers:
  - **Regular:** from an annual report (10-K / 20-F / 40-F), ending in the company's fiscal-year-end month.
  - **Fill-in:** from another non-quarterly filing in that month (6-K results, 8-K recast, proxy), or from an annual report at another month-end (a year-end change, e.g. Goldman Sachs Nov → Dec 2008). Kept only when ≥ 300 days from every accepted year.
  - Quarterly reports never supply a year — that keeps out trailing-12-month figures (Amazon) and misdated spans (JBTM).
  - **Fiscal-year change** (since 2026-12-14, fix list §34, `_resolve_regular_years`): one year per ~12 months. Two regular years < 300 days apart conflict; the kept one is, in order:
    - the one with a ~1-year revenue fact (Mirion's December rows were the pre-merger SPAC shell);
    - a filing's **own** fiscal year, not only a comparative in a later report (drops Royal Gold calendar 2021 beside FY June-2021, L3Harris calendar 2019 beside FY June-2019);
    - the one more annual reports carry (drops RBC Bearings' 10-K/A re-dating of each year to 04-30);
    - then more facts, then the newer end.
  - The short transition period itself (a 10-KT's 6 months / 27 weeks / 9 months) was never stored: it is not ~1 year.
  - **Near a Yahoo year** (`_drop_near_yahoo_years`): an SEC annual row < 300 days from a Yahoo annual row with revenue or net income is dropped (Yahoo stays primary).
  - A balance-sheet date is annual when it is a fiscal-year end. An annual-report balance sheet in a fiscal-year-end month but < 300 days from an accepted year in another month is dropped — not made quarterly: as the later filing it would overwrite the 10-Q's value for that date.
- **One currency per company** (since 2026-11-22, `_reporting_currency`): the currency with the most data points across the mapped money tags (USD for domestic filers). Every money column and EPS (`<currency>/shares`) is read in it; other-currency copies are ignored. Before, USD was taken whenever a tag had any USD figures, so foreign filers' history mixed a 20-F's USD convenience translation with home-currency years (Toyota, Alibaba, Nomura), and home-currency EPS was dropped (ASML, Sony, Enbridge).
  - **Currency switch:** when that currency differs from Yahoo's `financialCurrency` (Petrobras and Vale filed in USD, Yahoo reports BRL), the company's SEC history is dropped and its stored EDGAR rows deleted; only Yahoo's years remain. A company with no Yahoo currency keeps its SEC rows.
- **Same-year revenue test** (since 2026-11-22, `_off_reference`): a revenue tag whose annual values differ from the company's stored Yahoo revenue by > 25% (median, over the years both have) is not used, for annual and quarterly rows; a later tag can fill its periods, else revenue stays NULL. Catches banks' fee-only contract revenue (Western Alliance 3% of Yahoo's, Huntington 19%) and sub-lines (General Mills `Revenues` 2019-24, 10%). A tag with no shared year can't be tested.
- **Revenue bridge fill** (since 2026-12-06, fix list §26, `_bridge_revenue`): a revenue period left empty may be filled by another tag — a listed one the same-year test dropped, or `SalesRevenueGoodsNet`, `SalesRevenueServicesNet`, `RegulatedAndUnregulatedOperatingRevenue`, `RevenueMineralSales`, `RealEstateRevenueNet`, `ElectricUtilityRevenue`.
  - Only when the tag agrees within 25% with the kept revenue (or Yahoo's, for years) in the nearest period on **both** sides of the gap, and the filled value is within 3x of those two.
  - **Or older side only** (since 2026-12-14, fix list §33): the tag agrees on the older side, a kept revenue exists after the gap, and the tag's own values run from the older side into the gap with no step > 1.5x; the filled value is within 3x of the older side. For a tag that was the total early and a sub-line later — it disagrees on the newer side by construction (Herc's contract revenue: FY2018-20 1.98 / 2.00 / 1.78B recovered; by FY2021 it is 0.27B of 2.07B).
  - A gap is a month with no revenue (rows are merged by month-end).
  - Recovered: Merck, Pfizer, Zimmer 2011-15 (`SalesRevenueGoodsNet`), DTE, Xcel, NextEra (regulated revenue), ArcBest, MercadoLibre.
  - **Known limits:** a fill can be a sub-line within 25% of the total (Harley-Davidson's Q4 2012-15: motorcycles only, ~15% under total revenue); banks with no revenue line stay NULL.
- **History guard:** a re-fetch that would lose 2+ stored fiscal years keeps the company's old EDGAR rows and logs a warning.
- **Lost-revenue log** (since 2026-12-14, `_log_lost_revenue_years`): a re-fetch that leaves a stored SEC revenue year with no revenue — and no new or Yahoo revenue year within 300 days — logs a warning naming the companies. Log only: the stored value is not kept, since earlier rules blank bad revenue on purpose.
- **Restatements:** money columns keep the latest filing's value. **Per-share and share-count columns keep the first-filed value**, so every value sits on the split basis of its own `filed_date` — multiply by the real splits after `filed_date` to reach today's basis (see below).
- **`filed_date`** — the earliest filing date of the facts in that row (when the numbers became public). Also on Yahoo rows for SEC filers.
- **`quarter_sum_flag`** (annual EDGAR rows) — 1 when the four quarters' revenue or net income differ from the annual figure by > 2%, 0 when they agree, NULL when four quarters aren't available.
- **Cleaning:** capex is always negative; facts dated after their own filing (debt maturities) are dropped; isolated one-off share-count spikes (far from both neighbours) are dropped as tagging noise; share counts tagged at the wrong scale (an exact 1,000x or 1,000,000x: Kohl's FY2021 diluted shares filed as 148) are rescaled — see Share-count scale below; a revenue tag whose last year is > 3x off Yahoo's first year while assets moved < 1.5x is treated as a sub-line and left NULL (**seam test**) — unless the tag's value **as first filed** for Yahoo's first year agrees with Yahoo within 25% (since 2026-12-06, fix list §26): then the jump is real (Carnival FY2021 1.9B → FY2022 12.2B; TAL's 2021 tutoring ban). First filed, at the seam: WDC's FY2023 was restated to hard drives only after the SanDisk spin-off, while its 2017-22 SEC years still hold the whole company, so WDC stays NULL.
- No `free_cash_flow`, `ebitda`, `total_debt` or `invested_capital` from EDGAR — derive FCF as `operating_cash_flow + capital_expenditure`.

- **Share-count scale** (since 2026-11-22, `cleaning_rules.repair_share_scale`; stored rows once via `scripts/fix_share_scale.py`):
  - **Anchors:** EDGAR rows whose average share count agrees with the row's own net income / EPS.
  - **Rescaled:** an EDGAR count off from the nearest anchor (same company, within 3 years) by close to 1,000^k, unless the row's own EPS says it is right. Period-end counts are checked against the same row's average count first.
  - Repeats until nothing changes. Yahoo rows are never changed or used as anchors (they are restated for later splits).
  - 2026-11-22: 8,186 cells in 4,210 rows (~870 companies), mostly quarters. EPS values tagged at the wrong scale are not repaired.

## Table `sec_cover_shares` — SEC cover-page share counts (since 2026-12-15)

- One row per (`symbol`, `end`): **`end`** (the date the count is given for, usually weeks after the period end), **`shares`** (common shares outstanding, `dei:EntityCommonStockSharesOutstanding` from the 10-Q / 10-K cover), **`filed`**, **`form`**, **`accn`**. An amendment repeating a count is dropped (first filed kept).
- Source: the SEC company-facts response the EDGAR fetch already reads (`facts.dei`), so no extra request. Each EDGAR fetch replaces a company's rows (`data_layer/sec_cover_shares.py`).
- First filled by `scripts/fetch_sec_cover_shares.py` (SEC company-concept API, this field only) for the companies with a non-standard split factor: 22,763 counts for 502 symbols; 104 companies have none.
- **Used by:** `data_layer/split_events.py` — evidence for a split + spin-off on one day when the statement counts around the event are missing or undecided (Honeywell 2026: 633,653,119 on the Q1 cover, 316,940,010 on Q2). See `ohlcv.md`, table `split_events`.
- **Known limits:** only non-dimensional facts are in company facts, so a company that tags each share class separately has no rows; the count can be one class only.

## Conventions

- **Units**: money in the company's **reporting currency** (`quotes.financialCurrency`; usually USD, but not for many foreign filers). EPS in currency per share. Share counts in shares.
- **Signs follow Yahoo**: cash outflows are **negative** (`capital_expenditure`, `cash_dividends_paid`, `repurchase_of_capital_stock`). EDGAR values were flipped to match.
- **Quarterly flows are single quarters** (not year-to-date). TTM = sum of the last four consecutive quarters. Balance-sheet items are point-in-time.
- **Annual and quarterly can share a `period_end`** (the fiscal-year-end quarter). Always filter by `freq` before summing.
- **`stockholders_equity` is never 0** (since 2026-11-11, both sources): a 0 is a placeholder (partnerships report "partners' capital"; some new listings), so `common_stock_equity` is stored instead when it is non-zero (negative included), else NULL.
- **Per-share values and share counts: split basis differs by source.**
  - **EDGAR rows:** first-filed, so each sits on the basis of its own `filed_date`. Multiply by the real splits after `filed_date` for today's basis (NVDA FY2019 0.625B × 4 × 10 = 25.0B) — take them from `ohlcv.db`'s `split_events.split_ratio` (kinds `split` and `split+spinoff`): the raw `ohlcv.splits` column also holds spin-off price factors (BDX 1.272), which never changed the share count, and a split + spin-off on one day as one factor (since 2026-12-15, fix list §36: Honeywell 2026 0.9535 = 1-for-2 × 1.907; the SEC years 2019-21, 700-730M diluted shares, are ~350-365M on today's basis).
  - **Yahoo rows:** on today's basis (NVDA FY2023 ~25.1B) — do not adjust again. Yahoo restates for a split only sometimes (Monster, Amphenol, Mueller still served pre-split rows months later), so since 2026-12-05 our rule does it where Yahoo hasn't (`cleaning_rules.restate_yahoo_splits`, after every Yahoo financials write; stored rows once via `scripts/restate_yahoo_splits.py`, 178 rows in 65 companies):
    - Average counts, balance-sheet counts and each EPS line are placed separately — Yahoo restates them separately.
    - A row's basis is read from its nearest neighbour on a known basis (a row dated after the last split is one); EPS from the count it implies (net income to common / EPS), checked against its own row's count first.
    - Left as stored when the fit is not clear (within 25% and half-way to the next candidate), and for companies with no Yahoo row after their last split yet (8 on 2026-12-05; the split makes them due for a fetch, `staleness.split_since_fetch`).
  - A series crossing the EDGAR → Yahoo seam therefore jumps by the later splits until it is adjusted.

## Known limitations

- **Filing date only for SEC filers.** `filed_date` is NULL for companies with no SEC XBRL filings (many ADRs). For those, assume a figure became public ~45 days after `period_end`.
- Quarterly coverage can have gaps (a missing quarter breaks a TTM sum). Companies rarely tag a separate Q4 figure in the 10-K, so EDGAR's fiscal-Q4 quarter is often missing.
- **Company record changes.** The SEC can re-point a ticker at a new record (holding-company reorganisation) with little history. SUPN, NAVI, JSM, XPRO and CLBK keep their pre-2026-11-11 EDGAR rows (restored from backup: no `filed_date`, latest-filed share counts) and have no 2021 year.
- Very old years that a small company tagged only inside a 10-Q are not stored (~110 years across ~60 micro-caps).
- Older EDGAR years can lack revenue where a company used a tag outside the list (e.g. `SalesRevenueGoodsNet` before 2018, bank-specific revenue tags).
- Revenue definitions differ slightly between the sources (excise taxes, bank netting), so a 2-20% step can appear at the EDGAR → Yahoo seam (Altria, Molson Coors ~18%).
- **Some financials have no SEC revenue** (2026-11-22): every revenue tag they use is > 25% off Yahoo's definition — fee-only (Western Alliance, Huntington) or another definition (MUFG, Mizuho, ORIX, Carlyle, Starwood). Their revenue history is Yahoo's ~4-5 years.
- **Currency-switch companies have no SEC history** (Petrobras, Vale, Fresenius Medical Care and ~15 small ones, 2026-11-22): their old filings are in another currency than Yahoo's. Converting with FRED exchange rates is possible later.
- **IFRS filers' recent years are not read** (`ifrs-full` facts: Toyota since FY2021, Sony, Petrobras): only `us-gaap` facts are mapped.
- Share counts are per company, not per share class: GOOG/GOOGL, BRK-A/BRK-B etc. carry the same count. ADRs may report home-market shares, not ADR units.
- Yahoo can shift a `period_end` by a few days between fetches, which can leave two near-duplicate periods.
- **Annual rows < 300 days apart remain** (314 pairs after the 2026-12-14 re-fetch, was 1,082): 59 Yahoo-Yahoo (outside the SEC rules); 202 in 51 companies the SEC no longer returns data for, so their stored rows were not re-read; 41 in reverse mergers kept by the history guard; ~12 in micro-caps with balance-sheet-only years.
- **Reverse mergers** (two companies' histories under one SEC record: Tilray / Aphria, Riley Permian / Tengasco, Republic / Mesa): the SEC years can mix both companies. The history guard keeps the stored rows of TLRY, REPX, CHRN, BTCY, MODD; Skyline Champion lost its FY Mar-2017 revenue to the Skyline shell year.
- **A dropped year at a fiscal-year change leaves an 18-21-month step** (Royal Gold Jun-2021 → Dec-2022): year-over-year changes across it span more than a year.
