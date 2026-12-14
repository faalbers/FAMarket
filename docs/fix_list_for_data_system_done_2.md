# Fix list — what was done, part 2

Response to the items found after the first fix rounds: `docs/fix_list_for_data_system.md` §26-§32 (found 2026-11-22 while verifying those fixes). Part 1 — §1-§25, rounds 1-20 — is `docs/fix_list_for_data_system_done.md`.

It records what was fixed and how, the review's own check results before and after, what was skipped or deferred and why, and where the data showed something different from the review. It is updated after each fix is done, working and tested.

**Status words:**
- **Fixed** — the item is done in full.
- **Partly fixed** — some bullets of the item are done; the rest are listed as open.
- **Fixed differently** — the problem is solved, by another method than the review proposed.
- **Deferred** — accepted or under study, to be done later.
- **Skipped** — not done, with the reason.

**Order of work** (dependencies first, smallest first): §28 index → §29 rights typed as stock → §32 spin-off factors → §30 Yahoo share counts after a split (uses §32) → §26 lost revenue years → §27 growth-trend window → §31 industry benchmark ETFs.

**Data used:** the databases after the 2026-11-29 full fetch and analysis run (prices as of 2026-11-27), unless an entry says otherwise.

## Round 21 — §28 `price_flags` index (2026-12-05)

**Status: Fixed.**

### The cause

- `price_flags` is written with `append`, which creates the table but no index. Every per-symbol lookup scanned all ~72k rows.

### Fixed

- **`price_checks.ensure_index(db)`:** `CREATE INDEX IF NOT EXISTS idx_price_flags_symbol ON price_flags(symbol, start_date)`.
- **Called by both writers:** the OHLCV fetch (`YFinanceOHLCV._write_price_flags`) and the one-time `scripts/fix_stored_prices.py`. Writers only delete rows, never drop the table, so the index stays.
- **Stored `ohlcv.db`:** the index was created once on the live file (non-destructive, no backup needed).
- `databases/ohlcv.md` now names the index.

### Checked

- **The review's check:** no index → `idx_price_flags_symbol (symbol, start_date)`.
- **Query plan:** `SCAN price_flags` → `SEARCH price_flags USING INDEX idx_price_flags_symbol (symbol=?)`.
- **Speed:** 3,000 per-symbol lookups 12.35 s → 0.06 s (72,395 rows).
- **Fetch path on a fresh database:** the writer creates the index; a second write of the same symbol replaces its rows (1 row, not 2) and keeps the index.
- **Idempotent:** a second call is a no-op.

## Round 22 — §29 rights lines typed `stock` (2026-12-05)

**Status: Fixed**, with one change to the review's guard.

### The cause

- **All 24 `-RI` lines typed `stock` came from the SEC ticker list** (`source = 'edgar'`), which has no type. Such lines enter untyped and take Yahoo's quote type — and Yahoo calls every one of them `EQUITY`.
- Polygon's own rights and warrants (662 lines) were already `warrant`. No line of any type with these suffixes has a Yahoo market cap.
- 18 of them also carried their parent company's SEC statements in `financials.db` (182 rows; CELG-RI 88 rows of Bristol-Myers' history), and OTAI-RI was in the peer universe.

### Fixed

- **`symbols.suffix_type(symbol)`:** `warrant` for a ticker ending `-RI`, `-WT`, `.WS` or `-WS`.
- **At discovery:** SEC-list lines with such a suffix enter as `warrant`, not untyped.
- **Every fetch** (`symbols._correct_types`, after the quote fetch): a `stock` / `adr` with such a suffix and no Yahoo market cap → `warrant`. The existing purge then deletes its `financials` rows, as for other non-company types.
- **Stored data:** the same two functions ran once on the live files (backup `2026-12-05_10-22-30_fix_rights_type`: `symbols.db`, `financials.db`).
- `databases/symbols.md` describes the rule.

### Where we differ from the review

- **Guard is "no Yahoo market cap", not "Yahoo's quote type".** Yahoo's quote type is `EQUITY` for every one of these lines, so it can't tell a right from a share. A market cap would mean a real share line, so that keeps its type.

### Checked

- **The review's check:** 17 live lines (24 counting not yet validated / delisted) → **0**.
- **Dry run on a copy first:** exactly the 24 suffix lines changed, no other symbol. A second run changes 0.
- **Financials:** 182 rows of the 18 retyped lines removed (330,809 → 330,627); no other symbol's rows touched. A second purge removes 0.
- **Suffix rule:** GLED-RI, ABC-WT → `warrant`; BRK-B, CRI, WS, XWS → no change.
- **Analysis:** `warrant` is never in the peer universe, so the next analysis run drops them from stock statistics (today 17 sit there as `stock`, OTAI-RI with `peer_universe = 1`).

## Round 23 — §32 spin-off price factors stored as splits (2026-12-05)

**Status: Fixed** — with `kind` in a companion table rather than a new `ohlcv` column; the test differs from the review's (see below).

### The cause

- Yahoo books every price-adjustment factor as a "split", spin-offs included (BDX 1.272, Corteva 6.665, GE 1.281 for GE HealthCare).
- Six readers restate share counts or per-share values by `splits`: EPS on today's basis (`metrics.eps_current_basis`), per-share growth (`strength`), growth labels, the mREIT check (`health`), the sector-index share counts, and the fundamentals chart. Each multiplied by spin-off factors too.
- **Side finding:** the analysis read its split rows by scanning all ~70M `ohlcv` rows (no index on `splits`) — 253 s on a cold read.

### Fixed

- **New table `split_events`** in `ohlcv.db` (`data_layer/split_events.py`): `symbol, date, ratio, kind, basis, shares_move`. The raw `splits` column is left as Yahoo sent it — Yahoo's `close` is already adjusted by it.
- **The rule:**
  1. **Standard ratio → split:** whole number or 1/n; 3:2, 5:4, 4:3, 5:2, 5:3, 6:5, 7:4 or an inverse. Also **any ratio below 0.8**: a spin-off lowers the earlier price, so its factor is above 1.
  2. **Otherwise SEC share counts decide**, when clear: average count first filed within 200 days before vs after the event. Moved by about the ratio → split; about flat → spin-off.
  3. **No clear evidence:** stock-dividend-shaped ratio → split (1.01-1.25 in steps of 0.01; above that in steps of 0.1, e.g. 1.3 bonus issues); anything else → spin-off.
- **Kept current:** every OHLCV fetch rewrites the fetched symbols' events beside `price_flags`, so a filing after an event is used at the symbol's next fetch.
- **Built once for the stored history:** `scripts/build_split_events.py --write` (new derived table; nothing existing changed, so no backup).
- **Readers switched to real splits only** (`split_events.load_real`): the analysis load (`pipeline._load`), `sector_index._split_events`, `services/fundamentals_data.load_splits`. Each falls back to the raw column on a database that has no `split_events` table yet.
- `databases/ohlcv.md` documents the table; `databases/financials.md`'s restating advice now points to it.

### Where we differ from the review

- **A table, not a column.** `ohlcv` rows are fully replaced on each fetch, and the evidence (SEC filings) arrives after the event — so the kind is kept in a small table rewritten per fetch, not on a 70M-row table.
- **The review's test** ("a split when the ratio is standard **and** the share count moves by it") was refined on the data:
  - **Whole-number ratios ignore the share-count test.** Of 7,671 whole-number events, SEC counts "disagreed" with 333 — all micro-cap noise (dilution, counts at the wrong scale).
  - **Odd ratios need it, and get it from SEC average counts.** Period-end counts were tried first and failed: a row's `filed_date` is its earliest fact, and its period-end count can come from a later filing (DuPont's 2018 year-end count is on its June 2019 basis).
  - **Stock dividends and bonus issues are real splits** although their ratios aren't standard (Astronics 1.15, Cass 1.10, Cemig 1.3).

### Checked

- **The review's examples:** CMCSA 1.067, BDX 1.272, REZI 1.437, CTVA 6.665 → all `spinoff`.
- **Known spin-offs** (SEC evidence): GE (Wabtec 2019, GE HealthCare 2023, Vernova 2024), Danaher (Fortive, Veralto), 3M (Solventum), Pfizer (Viatris), Merck (Organon), IBM (Kyndryl), Honeywell, RTX, AT&T, Baxter, Abbott, Fortive → `spinoff`. Without SEC evidence: DuPont 2025 (Qnity), Liberty Global, Stellantis (Ferrari) → `spinoff`.
- **Real splits kept:** NVDA, MNST, GE 1-for-8, APH; stock dividends of Astronics, Cass, Brown-Forman (SEC moves 1.150 vs ratio 1.15; 1.0999 vs 1.10); reverse splits Workhorse 0.08, Aviva 0.76; Cemig, TSMC, Gerdau bonus issues.
- **The review's count:** its 276 non-standard events since 2020 → 184 `spinoff`, 92 `split` (fractions such as 5:3, stock dividends, SEC-confirmed). All 10,051 events: 9,429 split, 622 spin-off.
- **Fetch path** (fresh database): events written per symbol; a second write replaces them; a re-fetch without the event removes it; `load_real` returns real splits only.
- **Speed:** the analysis's split read 253 s (scan) → 0.01 s.
- **Read-only subset test build** (575 symbols with a spin-off event, old reader vs new on identical data; writes captured):
  - **Direct changes:** `eps_growth_vol` 46 companies, `revenue_ps_growth_long` 23, `revenue_ps_growth` 13, `eps_cagr_5y` 9, `eps_growth_trend` 7.
  - GE `eps_cagr_5y` 23.0% → 11.9%; IBM 13.4% → 12.4%; S&P Global 9.9% → 8.7% (`peg` 3.43 → 4.23); RTX `revenue_ps_growth_long` 4.6% → −0.6% (its 1.589 Carrier/Otis factor had inflated older revenue per share); BDX 6.7% → 3.8%.
  - Cemig unchanged (its 1.3 bonus issues stay splits).
  - **Scores:** `overall_score` median change 0.001, largest 3.4 (LSBK); no listed company ≥ $2B moves > 2 points.
- **Type check:** 0 new errors.

### Left open

- **Bank second-step conversions** without SEC evidence read as spin-offs: Lake Shore 1.354 (`eps_cagr_3y` 10.6% → 0.0%; $0.1B). Their exchange ratio is restated like a split by the company.
- **Combined events** keep one kind for the whole factor: DuPont 2019-06-03 0.4725 = 1-for-3 reverse split + Corteva spin-off → `split` at 0.4725, not 1/3.
- **Prices:** Yahoo's `close` before a spin-off stays divided by the factor (a price-continuity adjustment). Raw-close uses, such as historical dividend yield, are slightly off before the event. Not changed.
- **Sector index** effect is measured in the final full test build (index builds run only on full runs).

## Round 24 — §30 Yahoo share counts not restated after a split (2026-12-05)

**Status: Fixed differently** — a re-fetch alone does not fix it (Yahoo keeps serving the old basis), so stored and new Yahoo rows are restated by our own rule; the fetch gate is fixed as well.

### The cause

Two causes, the second one found while testing the review's fix:

- **The Yahoo financials fetch had stopped.** The due-date gate (`staleness.financials_not_due`) took the newest stored quarter from **any** source. Since 2026-11 the EDGAR refresh stores each new SEC quarter as soon as it is filed, before Yahoo has it, so Yahoo looked current. 3,543 companies' Yahoo statements were not fetched from June to December (Monster: SEC quarters to 2026-09-30, Yahoo's stuck at 2026-03-31).
- **Yahoo restates for a split only sometimes.** MNST, APH, MLI and SFBS were re-fetched live (backup `2026-12-05_10-46-05_refetch_split_examples`): Yahoo still sends FY2025 and Q2 2026 on the pre-split basis, beside a post-split Q3 2026. Booking, CrowdStrike and Piper Sandler were restated by Yahoo.
- **Yahoo restates parts of a row separately.** The average counts, the balance-sheet counts and each EPS line can each be on a different basis in one row:
  - Monster FY2024: 1,013M diluted shares (old basis) beside 1,946M ordinary shares (new);
  - Sensei FY2024: 630M diluted shares (old) beside EPS −2.50 (new: net income / EPS = 31M shares).

### Fixed

- **Fetch gate:** `financials_not_due` counts only the calling source's own rows (`source = 'yfinance'` for the Yahoo fetch).
- **Split trigger:** a real split after a company's last Yahoo fetch makes it due whatever the filing cycle says (`staleness.split_since_fetch`, used in `YFinanceFinancials.not_due_symbols`). Real splits only, from §32's `split_events`.
- **Restating rule** `cleaning_rules.restate_yahoo_splits`, run by `split_events.restate_financials`:
  - **Groups placed separately:** average counts; balance-sheet counts (+ treasury shares); diluted EPS; basic EPS.
  - **Anchor:** a Yahoo row dated after the company's last split is on today's basis.
  - **Older rows:** may already include the first k of the m later splits (k = 0..m). The candidate that puts the row next to its nearest newer or nearest older row on a known basis is taken, if within 25% **and** within half the distance to the next candidate. Repeated until nothing more resolves.
  - **EPS** is placed by the count it implies (net income to common / EPS), checked against its own row's count first:
    - fits its own count → takes that count's factor;
    - misses its own known count → left alone (BuzzFeed FY2023: another net-income line);
    - EPS under 0.05 is too rounded to imply a count → follows its count only when the two agreed as stored.
  - Counts are multiplied by the remaining factor, EPS divided. EDGAR rows are never changed.
- **Kept current:** runs after every Yahoo financials write (`YFinanceFinancials._write`) for the fetched symbols — 0.07 s per batch.
- **Stored rows once:** `scripts/restate_yahoo_splits.py --write` → **178 rows in 65 companies** (backup `2026-12-05_11-18-32_restate_yahoo_splits`; 16 s). A second run changes nothing.
- `databases/financials.md`: the "Yahoo rows" line and the fetch-timing line say how rows are restated and when a company is due.

### Where we differ from the review

- **Re-fetching is not enough** — the review's first suggestion. Yahoo served the old basis on a live re-fetch months after the split. The gate fix and split trigger still matter: they bring the missing post-split rows that the rule anchors on.
- **Not "restate by the split" blindly.** Some rows Yahoo already restated, some partly. Multiplying every pre-split row would double-adjust Booking and CrowdStrike. Each row's basis is read from the data instead.
- **The rule is more careful than its first version:**
  - The first version followed the counts for EPS, and compared only with the nearest newer row.
  - Applied to the stored data, the test build showed it was wrong for three cases: IFCNF (a mis-scaled count beside a correct EPS), Sensei, and Skyquest (+25% shares to the next quarter).
  - It was rolled back from backup `2026-12-05_11-08-46_restate_yahoo_splits` and replaced by the rule above.

### Checked

- **Fetch gate:** Yahoo financials due on the next fetch 1,299 → 4,574 companies (a one-time catch-up), 122 of them due by the split trigger.
- **The review's check:**

  | Symbol | Split | Yahoo FY count before | after | Shares now |
  |---|---|---|---|---|
  | MNST | 2:1, 2026-08-11 | 984M | 1,969M | 1,958M |
  | APH | 2:1, 2026-09-03 | 1,278M | 2,555M | 2,469M |
  | MLI | 2:1, 2026-07-01 | 111M | 223M | 218M |
  | SFBS | 2:1, 2026-08-21 | 55M | 109M | 109M |
  | BKNG, CRWD, PIPR | (restated by Yahoo) | unchanged | unchanged | ✓ |

  EPS moved with the counts: MNST FY2025 1.94 → 0.97; APH 3.34 → 1.67.
- **Universe-wide** (the review's query for every company, real splits only): 66 latest-year rows after a later split. 42 are on today's basis; 8 companies are still off by the split ratio (BEOB, GRTUF, HBIA, IBIDF, NGKSF, SNEX, WLFC, XZJCF). None of these has a Yahoo row after its split yet, so there is nothing to anchor on. All 8 are due on the next fetch.
- **Consistency** (net income = EPS × diluted shares within 25%, on the 152 testable changed rows): 129 before → 144 after; **no row got worse**. The 8 still off were already inconsistent in Yahoo's data (e.g. positive net income with negative EPS).
- **Examples by eye:** Monster, Amphenol, Mueller, SFBS, Brookfield (3:2 2025-10) on one basis; Skyquest and Sensei (reverse splits) on one basis, EPS restated with them; IFCNF's mis-scaled count fixed, its correct EPS kept; PPBT and BuzzFeed untouched.
- **Read-only subset test build** (the 65 companies; old = pre-fix backup, new = live; writes captured):
  - **Headline metrics of the review's examples unchanged** (MNST, APH, MLI, SFBS: P/E, EPS CAGR, trends). As the review noted, the analysis's per-share series already picks the nearest basis.
  - **Direct changes:**
    - `share_count_chg_1y` changed for 7 companies: IFCNF 902% → 0%, Sensei −93% → +33%, Clean Energy Tech −90% → +52% (old basis read as a buyback), OUT −0.9% → +1.5%.
    - `piotroski_f` changed for 7 (Brookfield 6 → 7: its share-dilution test read the 3:2 split as dilution).
    - `eps_growth_vol` changed for 12. NPEHF gains `revenue_ps_growth_long` (3.3%).
  - **Scores:** `overall_score` median change 0.0002, largest 0.9 (LNZA, $0.04B); ≥ $2B largest 0.14 (ITUB). Only peer medians move outside the 65.
- **Type check:** 0 errors in the changed files.

### Left open

- **Companies with no Yahoo row after their last split** stay on the old basis until a post-split row arrives (8 today; all due on the next fetch, then restated by the write hook).
- **OUT's 0.976 event** is a `split` by SEC evidence (§32), so its FY2024 count moved by 2.4%. Small events like this are mostly real stock dividends (Tootsie Roll, Arrow Financial) or reverse splits (SL Green 2022), so the §32 rule is left as it is.
- **Raw EPS that Yahoo rounds to under 0.05** is not judged on its own; it follows its count only when the two agreed as stored.

### After the 2026-12-06 fetch

- **§30 worked in the fetch:**
  - Yahoo financials due: 4,578, as predicted (4,574), 18 of them by the split trigger.
  - The write step left 0 rows to restate.
  - HBIA and WLFC got post-split rows and are now on one basis.
- **Still off by a split:** GRTUF, IBIDF, NGKSF, SNEX, XZJCF (no Yahoo row after the split yet), and FOTB (split 2026-12-02) and SNDK (2026-11-20), whose splits came after the backup. Same open case as above.
- **§28, §29, §32 held:**
  - both indexes in place;
  - `split_events` 10,111 events (60 new), and every 2026 split row has its event;
  - 0 rights or warrant lines typed as stock.
- **New problem found — a Yahoo outage blanked stored values:**
  - **Cause:** from 00:38 to ~01:25 Yahoo served income statements without the share-count and EPS lines (most companies A-F). A batch is upserted as one frame, so the missing lines were NULL cells, and the upsert wrote them over the stored values. 5,624 diluted counts, about the same number of basic counts and EPS cells, in 1,067 companies (BKNG FY2025, CRWD, Agilent, Abbott, Dell, …). Not caused by §30: Agilent has no split.
  - **Fixed in the write** (`YFinanceFinancials._keep_stored_values`): a NULL never replaces a stored value of a row that is already Yahoo's. A row the SEC data filled first is still taken over whole. Tested on a copy: Agilent's 36 stored values kept, a changed MSFT revenue still written.
  - **Refilled:** `scripts/fix_yahoo_blanked_lines.py --write` → 27,920 cells in 1,550 companies from the pre-fetch backup. Only cells empty now with a value before on the same row; nothing overwritten. Backup `2026-12-06_08-20-47_fix_yahoo_blanked_lines`. After it: 0 cells lost vs the pre-fetch backup, and a second run finds 0.
  - **Still open:** 1,239 periods first fetched in the outage window (686 companies) have net income but no shares or EPS — no earlier value exists. `scripts/refetch_yahoo_outage.py` re-fetches them with the lock and due-date gates off. It first checks Yahoo serves the share lines again; on 2026-12-06 08:30 it still didn't (MSFT, Agilent, Abbott, Dell all without them), so it has not run yet.
    - **Resolved differently (2026-12-13, Round 29):** Yahoo never sent the lines again (still missing on 2026-12-14), so the re-fetch was not run. The empty cells are filled from SEC filings instead (`EDGARFinancials._fill_yahoo_per_share`), on every SEC fetch.
  - **The analysis run of 2026-12-06 used the blanked data.** A new analysis run is needed after the re-fetch. — Done: the 2026-12-13 run (Round 30).

## Round 25 — §26 SEC revenue years lost to the revenue tests (2026-12-06)

**Status: Partly fixed** — 89 of the 216 lost years recovered; the rest are banks without a revenue line, definition differences and a few tags that can't be matched safely.

### The cause

The review's check found 216 SEC years at 73 listed companies ($2B+) with net income but no revenue, between years that have revenue. A diagnosis per year (re-running the extraction on each company's SEC facts):

- **165 years: no listed revenue tag at all.** The company used another tag those years: `SalesRevenueGoodsNet` (Merck, Pfizer, Zimmer 2011-15), `RegulatedAndUnregulatedOperatingRevenue` (DTE, Xcel, NextEra), `SalesRevenueServicesNet` (ArcBest). Mostly banks otherwise.
- **22 years: the seam test** (> 3x off Yahoo's first year, assets within 1.5x) blanked a real collapse: Carnival, Royal Caribbean, Norwegian in COVID; TAL after China's 2021 tutoring ban.
- **17 years: the same-year test** dropped a tag that was the total early and a sub-line later (MercadoLibre's contract revenue: the total in 2019, 72% of it by 2022).
- 2 years both tests; 10 years no SEC facts (TCBI).

### Fixed

- **Bridge fill** (`edgar_fetcher._bridge_revenue`): a revenue period left empty may be filled by another tag — a listed one the same-year test dropped, or one of `SalesRevenueGoodsNet`, `SalesRevenueServicesNet`, `RegulatedAndUnregulatedOperatingRevenue`, `RevenueMineralSales`, `RealEstateRevenueNet`, `ElectricUtilityRevenue`.
  - Only when the tag agrees within 25% with the kept revenue (or Yahoo's, for years) in the nearest period on **both** sides of the gap. Agreement on one side is not enough: Entergy's `ElectricUtilityRevenue` is 0.76 of the total, Crane's pre-separation 3.4B vs Crane NXT's 1.3B.
  - The filled value must be within 3x of those two neighbours, and a gap is a month with no revenue (see the bug below).
- **Seam test exception:** the seam test no longer blanks a tag whose value **as first filed** for Yahoo's first year agrees with Yahoo within 25% — the jump is then real. New internal column `_rev_first` (dropped before the write).
- **Re-fetch:** `scripts/refetch_edgar_revenue_gaps.py` (backup first; `--symbols-file` to redo a list). Targets: every company with an SEC row that has net income but no revenue — 3,304 companies.
- Docs: `databases/financials.md` (bridge fill, seam exception, known limits).

### Found while checking — two bugs in the first version, fixed and re-fetched

1. **Gap by raw end date.** Harley-Davidson's 2011-12 quarters went 1.2B → 1.06M. Its good quarters are dated 03-27; a 10-K table (in thousands, tagged as dollars) dates the same quarters 03-31. The bridge saw 03-31 as a gap, and the month-end merge then overwrote the good value. Fixed: gaps by month, plus the 3x neighbour check. The 302 companies that had fills were re-fetched.
2. **Seam exception too broad.** The first version accepted agreement with Yahoo in **any** shared year. WDC's 2025 report restated FY2023-25 to hard drives only (after the SanDisk spin-off), so the tag agreed with Yahoo — and WDC's 2017-22 SEC years (17-20B, flash included) came back beside Yahoo's 6-13B: trend 31% → −5%. Fixed: first-filed value, in Yahoo's first year (WDC's FY2023 as filed: 12.3B). Re-fetched again; 461 fills in 16 companies went back to blank (WDC; gas producers CNX, EQT; biotechs CRSP, ALLO; micro-caps), as under the old code.

### Where we differ from the review

- **The review:** relax the tests or add tags. Done as a bridge with a two-sided agreement check rather than adding tags to the preference list — added to the list, a sub-line tag would also fill years where it is not the total.
- **The seam test is kept**, with a narrow exception, rather than removed: it still catches real sub-lines and restated separations.

### Checked

- **The review's check:** 73 companies / 216 years → **48 / 127**. Left: banks without a revenue line (TCBI, BPOP, AXP, USB, HWC, FHN …), FLG fee-only, CXT pre-separation (Crane), IBKR / JEF net-of-interest definitions, HSAI currency, AEM / ETR / KHC / TKR (a bridge tag that doesn't agree on both sides), WDC (blank by design).
- **Diff vs the backup**, all 3,304 companies (rows `source = 'edgar'`):
  - 3,921 revenue values filled (683 annual) in 287 companies.
  - 119 revenue values lost and 38 changed, in 26 companies; 13 quarter rows gone. **Not from this change:** the old and new code give the same result on today's SEC facts for every one of them — they come from new or amended filings (SINT, Gaia, LTCH, KSEZ … all < $1.1B; Exelon FY2019 34.4B → 16.7B, which looks wrong and is left for a later look).
  - Other columns: changes only from new filings (e.g. 46 net income values).
- **Random sample** (300 companies, on the first version, before the re-fetch): only fills, no value lost or changed — it missed both bugs above, which only the full diff and the test build showed.
- **Read-only subset test build** (302 companies with fills; old = backup financials, new = live; same code):
  - Listed companies $2B+: 39 of 95 change. Revenue history grows (median `revenue_years` 10 → 12).
  - Cruise lines now include COVID: Carnival `revenue_growth_trend` 22.6% → 45.4% (2020-25: 5.6B, 1.9B, 12.2B … 26.6B), Royal Caribbean 22.5% → 57.2%, Norwegian 18.5% → 65.0%. TAL 44.7% → −7.7% (FY2022 4.4B → FY2023 1.0B).
  - DTE −4.3% → 2.2%, Xcel −3.4% → 2.8%, PFSI 18.8% → 3.6%, Blackstone 22.0% → 13.6%.
  - `overall_score`: median change 0; > 2 points: IONQ −10.5, TAL −3.2 among listed $2B+; 21 of 294 overall (max ZSTK 20, a micro-cap).
  - Rows outside the subset: only rank columns move.
- **Type check:** 0 errors in `edgar_fetcher.py`.

### Left open

- **Pre-revenue years now in the window:** IONQ and RIVN have a ~$0 revenue year (2020) in their last 6 years, so their revenue trend is NULL (the trend needs every point > 0). RIVN's growth score and overall score turn NULL (under half its growth inputs left), and its `op_margin_std` becomes 3,355 (2021: 55M revenue against large losses). Possible follow-up: start trends and margin statistics at the first year with meaningful revenue.
- **Sub-line fills within 25%:** Harley-Davidson's Q4 2012-15 from `SalesRevenueGoodsNet` (motorcycles only, ~15% under total).
- **Exelon FY2019** revenue 16.7B from a new SEC filing: not this change — see Round 28 (restated years after a separation).
- **Takes effect** at the next full analysis run.

## Round 26 — §27 growth trend over the last 6 rows, not the last 6 years (2026-12-06)

**Status: Fixed**

### The cause

- `robust_trend` took the last 6 annual points, whatever their dates. With years missing (old SEC rows, gaps) the 6 points reached back a decade or more: TCBI's 2009-11 SEC revenue (tagged at ~0.0004B) beside 2022-25's ~1.1B gave a "trend" of 77%/yr.
- The review's check: 12 listed companies $2B+ with their last 6 revenue years spanning > 8 years (up to 17: AEM, LPL).

### Fixed

- **`metrics.trend_window(s, points)`:** the last `points` rows (default 6) that fall within `points − 1 + 0.5` years of the newest — ~6 years by date. Used by `robust_trend` (every `*_growth_trend`, and the related `_vol`, `_tau`, intrinsic-value growth inputs) and `strength.py`'s per-share growth (`revenue_ps_growth`, `tbv_ps_growth`, `bvps_growth`, `ocf_ps_growth`; the 12-year `revenue_ps_growth_long` gets an 11.5-year window).
- Fewer than 4 points in the window → NULL, as before.
- Docs: `databases/analysis.md` (growth trend and per-share growth wording).

### Checked

- **The review's 12** (`revenue_growth_trend`, old → new): TCBI 77.1 → 8.4, BPOP 11.5 → 3.5, FLG 2.7 → −5.6, AEM 20.7 → 26.2, LPL 1.9 → 0.2, ALC 3.0 → 5.5, HWC 2.9 → 4.0, HMC 6.2 → 7.5; TAL, DTE, NCLH, RCL unchanged (their 6 years are now consecutive after §26).
- **Read-only subset test build** (the review's 12 + 400 random listed companies; old = last-6-rows window patched in, new = date window; same data):
  - Metric changes in few companies: `revenue_growth_trend` 16, `eps_growth_trend` 9, `fcf_growth_trend` 15, `div_growth_trend` 13, `revenue_ps_growth_long` 23; median change 3-13 points.
  - 5 EPS trends go from NULL to a value: the old window reached a far-back loss year (AEM 2013 −2.35) — the new one uses 2022-25 only (68%/yr).
  - `overall_score`: median change 0; 5 of 411 move > 2 points (max 3.6, CIM).
- **Type check:** 0 new errors (`metrics.py`'s 7 errors are the same at HEAD).

## Round 27 — §31 industry benchmark ETFs picked by correlation alone (2026-12-06)

**Status: Fixed** — by Yahoo's top-10 holdings; the threshold is applied differently from the review's (see below).

### The cause

- The map picked the ETF whose daily returns best followed the industry's yardstick basket, if 0.70+ and 0.05+ above the sector SPDR.
- A fund that only moves like the industry passed: Advertising Agencies → XSW (software), Specialty Business Services → IPAY (payments), Real Estate Services → IBUY (online retail), Engineering & Construction → AIRR, Apparel Manufacturing → FXD.
- Nothing checked what the fund actually holds.

### Fixed

- **New table `fund_holdings`** in `quotes.db` (`data_layer/fund_holdings.py`): `symbol, rank, holding, name, weight, fetched_at`, the top-10 holdings of each ETF.
  - **No extra Yahoo request:** the quotes fetch already makes the fund request for `fund_overview`; `YFinanceQuotes` now also keeps its top holdings and writes them after the batch's quotes.
  - A fund whose holdings come back empty keeps its stored rows.
  - **Filled once now** by `scripts/fetch_fund_holdings.py` for the 431 candidate ETFs (one request each, paced at ~1 a second): 4,201 holdings for 428 ETFs; Yahoo had none for AMJB, ATMP, MLPB. New table, so no backup.
- **Holdings test** in `analysis_layer/industry_rs.build_map`:
  1. Each holding gets an industry: by ticker when it is in our universe, else by company name. Foreign listings: AEM.TO "Agnico Eagle Mines Ltd" → AEM, CCO.TO → Cameco (CCJ), Glencore → GLCNF. Names are compared after dropping legal-form and share-class words, and used only when every company of that name has one industry.
  2. An ETF with under 50% of its top-10 weight classified qualifies nowhere: too little is known.
  3. An ETF qualifies for an industry when ≥ 30% of its classified top-10 weight is in that industry.
  4. **Pick:** highest correlation among qualified ETFs, if 0.70+; else the sector SPDR (`fit = sector`). The "0.05+ above the SPDR" rule is removed; it guarded against unrelated funds, which the holdings test now does.
- **New map columns:** `n_qualified` (ETFs that passed for the industry), `benchmark_holdings_share` (the picked ETF's share).
- `runner_up` is kept, now the next-best qualified ETF.
- Docs: `databases/quotes.md` (new table), `databases/analysis.md` (the rule, columns, known limits).

### Where we differ from the review

- **The review:** "≥ ~30% of its weight in that industry's members". Yahoo gives only the top 10, so the share is of the top-10 weight, not of the fund. An equal-weight fund's top 10 are ~12% of it (KRE: all regional banks).
- **Share of the classified weight**, with foreign listings matched by name. Before that, GDX (gold miners), URA (uranium) and COPX (copper) failed: most of their holdings are listed in Toronto, Sydney or London.
- **30%, not 50%:** tried first at 50%, it threw out theme funds that span neighbouring industries: PSI (36% chip equipment, 64% chips), SLX (47% steel), IYT (45% railroads), SILJ (47% silver), XES (40% drilling).
- **Tried and dropped — preferring "pure" funds** (≥ 80% in the industry) when one reaches 0.70. It fixed Regional Banks (→ IAT) but swapped broad funds for narrow themes: Software - Infrastructure IGV → WCBR (cybersecurity only), Biotechnology IBB → IDNA (genomics).
- **Not used — the fund's name or category** (the review's second route): too loose to tell industries apart within a sector.

### Checked

Read-only `build_map` on the current data (prices as of 2026-12-04), compared with the stored map built the same day.

- **The review's five examples:** Advertising Agencies → XLC, Specialty Business Services → XLI, Real Estate Services → XLRE, Apparel Manufacturing → XLY (all `sector`). Engineering & Construction → PKB (`industry`, 36% in the industry, corr 0.84) instead of AIRR.
- **Fits:** 93 `industry` / 53 `sector` → 57 / 89. 64 of 146 industries changed benchmark.
- **Kept, now confirmed by holdings:** GDX gold (100%), ITA aerospace (100%), JETS airlines, IBB biotech, OIH oil services, MLPX midstream (100%), REM mortgage REITs (100%), ITB home builders, IGV software infrastructure (76%), TAN solar, URA uranium, SLX steel, PSI chip equipment.
- **Newly industry-fitted:** Semiconductors → SMH (87%; was XLK), Oil & Gas E&P → FCG (90%; was XLE), Credit Services → IPAY (63%), REIT - Specialty → SRVR (97%), Software - Application → WCLD (37%), Copper → ICOP (56%; COPX's holdings are too foreign to classify).
- **Dropped to the sector SPDR** (no fund holds the industry): broad style or equal-weight sector funds such as FXD, FXR, RSPD, PSCI, XRT, XHB; also KIE for reinsurance / specialty insurers, IYT for trucking and freight.
- **Relative strength** (`compute` with the old vs new map, same prices; the old map reproduces the stored values exactly):
  - `rs_vs_industry_1y` changed for 2,978 of 6,280 companies, median 9.7 points; `rs_vs_industry_3y` for 2,698 of 5,546, median 12.3. Coverage unchanged.
  - Companies on a sector SPDR: 2,037 → 2,836.
  - OMC (Advertising Agencies) XSW +29.5 → XLC +44.3; CAT XLI −12.6 → VEGI −15.7; PNC IXG −0.4 → DFNL +6.0; NEM, MSFT, XOM unchanged.
- **Type check:** 0 errors in the changed files.

### Left open

- **Regional Banks → DFNL** (an actively run financials fund, 31% regional banks), not KRE / IAT (100%). The yardstick is the 10 largest regional banks, which move with DFNL's big-bank holdings. Yahoo has no active / passive flag to exclude it.
- **A sector SPDR can win as an industry fund** when its holdings qualify: XLU for Utilities - Regulated Electric (84%), XLB for Specialty Chemicals (49%). It is then marked `industry`.
- **Only the top 10 holdings:** an ETF without stored holdings qualifies nowhere. New ETFs get them at their next quotes fetch.
- **Takes effect at the next full analysis run** (the map is rebuilt on full runs only).

## Round 28 — follow-ups to rounds 25-27 (2026-12-06)

Three items left open above; the user asked for them.

### Pre-launch years in revenue trends and margin statistics — Fixed

- **The cause:** §26 brought back early SEC years. For companies that launched recently these are ~$0 years: IonQ 2020 $0, Rivian 2021 $55M beside $5.4B. A trend needs every point > 0, so IonQ's and Rivian's revenue trends turned NULL; Rivian's growth and overall scores went NULL too (under half its growth inputs left), and its `op_margin_std` became 3,355 (a −8,000% margin).
- **Fixed:** leading years with revenue under `settings.PRE_REVENUE_SHARE` (2%) of the newest year's are left out of the revenue growth stats (`metrics.revenue_started`: CAGRs, trend, vol, tau) and the margin statistics (`health._margins`: `op_margin_std`, `margin_peak`, `margin_vs_normal`). Only leading years: a later collapse (Carnival 2021, 7%) stays. On the Settings page under Growth trend.
- **Why 2%, not 5%:** at 5% real fast growers lost their 5-year growth (Credo, $19B: first year ~4.5% of today's).
- **Checked** (read-only subset build, 417 companies, 0% vs 2%; same data):
  - IonQ: revenue trend NULL → 112%, overall 37.1 → 47.6. Rivian: NULL → 28.8%, overall NULL → 49.0. Satellogic: NULL → 43.1%.
  - `op_margin_std` from pre-launch margins: XPeng 6,155 → 53.9, PECO 260 → 15.7, Ultragenyx 58,589 → 224.5, Collegium 1,735 → 93.3.
  - ImmunityBio: trend 159% → NULL, overall → NULL — correct: $0-2M until its 2024 launch, so only 2 real years are left.
  - TCBI `revenue_cagr_5y` 90.7% → NULL (from a mis-tagged ~0.0004B 2011 year).
  - 12 of 417 companies change; overall score > 2 points: 1; to NULL 1, from NULL 2.
- Docs: `databases/analysis.md`.

### Regional Banks benchmark — Fixed by hand

- **The cause:** Round 27, Left open — the pick was DFNL (an active financials fund, 31% regional banks).
- **Fixed:** `settings.INDUSTRY_BENCHMARK_OVERRIDES = {"Banks - Regional": "KRE"}`. `build_map` uses the override when the ETF has 3 years of prices (else logs a warning and keeps the pick); the automatic pick moves to `runner_up`. New map column `override` (0/1). The `industry_etf_fit` hint now describes the holdings test and the override.
- **Checked** (read-only `build_map`): Banks - Regional → KRE (corr 0.69, 100% regional banks, `override` 1, runner-up DFNL 0.819); no other industry changed.

### Exelon FY2019 revenue — looked at, not changed

- **What:** after the §26 re-fetch Exelon's FY2019 revenue reads 16.7B (was 34.4B). Not from this change (old and new code agree on today's SEC facts).
- **The cause:** Exelon spun off Constellation (power generation) in 2022 and restated its earlier years to the utilities alone. Its SEC history is now mixed: 2014-18 whole company (27-36B), 2019-21 utilities (16.7-17.9B), then Yahoo 2022+ (19-24B, utilities). The 2020-21 restatement was already stored before; a newer filing added 2019.
- **Effect:** the 6-year window (2020-25) is all utilities, so the revenue trend is consistent. The 12-year per-share revenue growth (`revenue_ps_growth_long`) crosses the break and is understated.
- **Left open — a possible new rule:** find years an SEC filing restated (latest value far from the first-filed one) and drop the older years still on the old basis. The same pattern as WDC at the seam, but inside the SEC history; it needs SEC re-reads to measure how many companies it touches.

## Round 29 — Yahoo stopped sending EPS and share counts: SEC fallback (2026-12-13)

**Status: Fixed differently** — the planned Yahoo re-fetch can't work while Yahoo sends nothing; the gaps are filled from SEC filings instead.

### The cause

- Since 2026-12-06 Yahoo serves income statements without the share-count and EPS lines (Round 24, "After the 2026-12-06 fetch"). The stored values were refilled then, and a guard keeps stored values when Yahoo leaves cells out; new periods still arrived empty.
- **Yahoo's side, and lasting:** on 2026-12-07 and 2026-12-13 a direct request to Yahoo's statement service for MSFT returned net income (4 years) but **no data** for diluted / basic EPS and average shares — annual, quarterly and trailing alike. yfinance 1.8.0 (the latest) still requests them. Balance-sheet share counts are unaffected.
- 8,993 Yahoo rows with net income had neither EPS nor diluted shares (4,613 companies; 2,686 rows of 2026). Some predate the outage: periods Yahoo never had those lines for.

### Fixed

- **SEC fallback** (`EDGARFinancials._fill_yahoo_per_share`): on every SEC fetch, an **empty** `diluted_eps`, `basic_eps`, `diluted_average_shares` or `basic_average_shares` cell of a Yahoo-owned period is filled from the SEC figure for the same period. Only when (`_per_share_plausible`):
  1. the SEC net income agrees with Yahoo's within 10% (same period, same company basis);
  2. Yahoo's net income / SEC diluted shares is within 0.8-1.25x of SEC diluted EPS (when |EPS| ≥ 0.05) — a wrong sign fails;
  3. SEC diluted shares are within 0.5-2x of the company's nearest stored Yahoo count, when it has one — a wrong scale fails.
- **Marked:** filled rows get the new column `per_share_source = 'edgar'`. The Yahoo split restatement (§30) runs afterwards — SEC counts are first-filed, on their filing's split basis.
- **Yahoo stays primary:** Yahoo's later fetches keep the filled values (an empty cell never overwrites a stored one). When Yahoo sends its own EPS / shares again, they replace the SEC values and `YFinanceFinancials._write` clears the marker.
- **Applied once** by `scripts/fill_yahoo_per_share_from_sec.py` (backup `2026-12-13_08-03-44_fill_yahoo_per_share_from_sec`) to the 4,613 companies: SEC data for 3,205, none for 1,408 (foreign / non-SEC), 0 failed.
- **The outage re-fetch (Round 24) is no longer needed** for shares and EPS.
- Docs: `databases/financials.md`.

### Checked

- **Trial first** on copies of the databases (43 companies): 80 rows filled, 0 Yahoo values changed or lost. CLDWW (a warrant line: SEC counts at the wrong scale, 4,302 shares; EPS signs opposite to net income) got through → checks 2 and 3 added. Re-run: 66 rows, all 48 testable rows consistent.
- **Live, vs the backup** (all 78,220 Yahoo rows):
  - Filled: 2,443 rows (1,840 quarterly, 603 annual) of 1,153 companies; 2,300 diluted EPS, 2,307 diluted share counts. By year: 2026 1,365, 2025 733, older 345.
  - **No stored Yahoo value changed or lost** (0 of each in the four columns).
  - EPS × shares vs net income: 1,793 of 1,812 testable rows within 10%, 1,807 within 25%.
  - Filled annual share counts vs the year before: median 1.003. 44 of 420 more than 2x off — heavy issuers (BCTX 0.4M → 5.0M shares, BIVI 1.5M → 7.2M; each row consistent with its net income) and preferred / warrant lines (CETXP, CTRVP, AREBW, BURUW: the parent's counts without the parent's reverse splits).
  - Yahoo rows with net income but no EPS / shares: **8,993 → 6,643** (4,613 → 3,805 companies); 2026 rows **2,686 → 1,342**.
- **SEC rows** (re-read by the same run): 65 revenue values lost, 32 changed, 16 rows gone — from filings of the past week, not this change (the fill writes only Yahoo rows). HRI (Herc, $5.1B) lost 2018-20: its contract-revenue tag is now a sub-line in recent filings, so the §26 same-year test drops it for every year, and the bridge can't refill (the tag no longer agrees with 2021). QNST ($1.1B) and micro-caps the rest.
- **Type check:** 0 errors in `edgar_fetcher.py`; `yfinance_fetcher.py` only its known error (line ~994).

### Left open

- **Fiscal Q4 quarters stay empty:** the SEC has Q4 only inside the annual report (AAPL Sept 2026 quarter). Trailing EPS and P/E use trailing net income, so they are unaffected; the latest-quarter EPS comparisons are, while Q4 is the newest quarter.
- **Still empty:** 6,643 rows — foreign 20-F filers' quarters, non-SEC companies, fiscal Q4s, rows failing the checks.
- **Preferred / warrant lines** keep share counts on mixed split bases (the parent's reverse splits are not on the line).
- **HRI 2018-20 revenue** (above): a tag that turns into a sub-line in later filings loses its good early years — a limit of the §26 same-year test.
- **Takes effect** at the next full analysis run.

## Round 30 — final checks after the 2026-12-13 fetch and analysis run (2026-12-14)

The user's full fetch (2026-12-13 09:42 → 2026-12-14 00:11) and analysis run (prices as of 2026-12-11), checked against a full read-only test build on the same data.

### The fetch

- Every step completed; no errors. Quotes 38,662 with data; OHLCV 35,095; Yahoo financials 1,292; signals 7,714; SEC importer 472.
- **Yahoo still sends no EPS / share lines.** The guard kept ~43,000 stored values Yahoo left out (about 34 per company: the four share / EPS columns over ~9 periods). No stored EPS or share value was lost or changed.
- **SEC fallback (Round 29):** filled 96 more cells in the run. Yahoo brought only 8 new periods, all still without EPS / shares; 7 of them already have an SEC filing, so the next SEC run can fill them.
- **ETF holdings (Round 27):** stored by the quotes fetch, as tested.
- **Bug found and fixed — `per_share_source` markers wiped.** In a batch where any row carried Yahoo's own EPS / shares, `YFinanceFinancials._write` added the marker column with empty cells AFTER the keep-stored step, so the empty cells overwrote the stored `edgar` markers of the batch's other rows: 147 markers of 82 companies. The values were never touched (the keep-stored step had run). Fixed: the column joins before the keep-stored step, which keeps stored markers like any other value; then only rows with Yahoo's own figures are cleared. Tested on a copy (PLDGP keeps its 8 markers; an MSFT row with Yahoo's own EPS is cleared). The 147 markers were restored from the fetch's own snapshot (backup `2026-12-14_00-31-41_restore_per_share_markers`). The marker doesn't feed the analysis, so no re-run was needed.

### The analysis run

- **Stored = test build, exactly** (full read-only build, same code and data): `analysis` 35,511 symbols × 346 columns, 0 differences; `sector_industry_index` 708,769 rows, 0 differences; `industry_benchmark` 146 industries, identical except `previous_benchmark` (the build compares against the run's own map).
- **The review's checks on the stored run:**
  - §26: 47 companies / 121 lost years (73 / 216 before the fix; 48 / 129 right after it).
  - §27: TCBI revenue trend 8.4% (was 77.1%); BPOP 3.5%; FLG −5.6%.
  - §31: Advertising Agencies → XLC, Apparel Manufacturing → XLY, Real Estate Services → XLRE, Specialty Business Services → XLI (all `sector`); Engineering & Construction → PKB; Banks - Regional → KRE (`override` 1). 57 `industry` / 89 `sector`.
  - Round 28: IonQ revenue trend 112%, overall 48.4; Rivian 28.8%, 49.1; ImmunityBio NULL (as tested).
  - Peak RAM 8.8 GB.

### §32 effect on the sector / industry indices (left open in Round 23)

A second full read-only build with the index builder reading the raw `splits` column (spin-off factors counted as splits, the old behaviour), compared with the real build:

- 61 of 153 series change; median change of the latest level 0.16%; 16 series > 1%, 1 > 5%.
- Largest: Industrials | Aerospace & Defense +8.3%, sector Industrials +4.7%, Healthcare | Biotechnology +4.3%, Real Estate | REIT - Office −4.2%, Basic Materials | Specialty Chemicals +2.5%, Utilities - Regulated Electric +2.4%, Banks - Regional −2.3%.
- Sectors: Industrials +4.7%, Basic Materials +1.9%, Communication Services +1.1%, Utilities +0.9%; the rest within ±0.3%.
- Why: spin-off factors had inflated older share counts — GE (Wabtec, GE HealthCare, Vernova), RTX (Carrier / Otis), 3M (Solventum), Honeywell, Danaher — so those companies weighed too much in older index years.
- These levels went to FAPortfolio with the run's benchmark push.

### Left open

- Yahoo's EPS / share lines: still missing; the SEC fallback covers SEC filers (Round 29, Left open).
- Parked: a rule for SEC years restated after a separation (Exelon, Round 28).
