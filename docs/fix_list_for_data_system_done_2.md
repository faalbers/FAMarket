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
  - **The analysis run of 2026-12-06 used the blanked data.** A new analysis run is needed after the re-fetch.
