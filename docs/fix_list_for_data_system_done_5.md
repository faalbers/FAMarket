# Fix list — what was done, part 5

Response to `docs/fix_list_for_data_system_5.md` §36 (found 2026-12-15, prices 2026-12-11), including its **Amendment 2026-12-15** (answers to three design questions sent back before the build). Part 1 — §1-§25 — is `docs/fix_list_for_data_system_done.md`; part 2 — §26-§32 — `_done_2.md`; part 3 — §33-§34 — `_done_3.md`; part 4 — §35, rounds 35-36 — `_done_4.md`.

It records what was fixed and how, the test results, what was skipped or deferred and why, and where the data showed something different from the review.

**Status words:**
- **Fixed** — the item is done in full.
- **Partly fixed** — some bullets of the item are done; the rest are listed as open.
- **Fixed differently** — the problem is solved, by another method than the review proposed.
- **Deferred** — accepted or under study, to be done later.
- **Skipped** — not done, with the reason.

**State (2026-12-16): closed.** Code changed; SEC cover counts filled once; `split_events` rebuilt and the Yahoo restatement rerun (2 rows); checked read-only. Analysis re-run and checked (2026-12-16, see "After the analysis run"). No open items; the reviewer declined the cover-count proposal for now.

## Round 37 — §36 a reverse split and a spin-off on one day (2026-12-15)

**Status: Fixed differently** — steps 1, 2 and 4 as asked, with the amendment's tighter rule; step 3 with SEC cover-page counts instead of Yahoo's counts (amendment point 2).

### Before building: three questions sent back

- **The review's rule was too loose.** A standard share move > 20% from the factor matched 27 stored events, mostly micro-cap noise (CETXP leftover 35.7, ILLR a merger, LBUY / BOTX share issues).
- **Yahoo's counts can't date an event.** Honeywell's only Yahoo signal is a seam where Yahoo restated some rows and not others (640.9M in 2025-06, 319M from 2025-09). It sits before both its 2025-10 and 2026-06 events, and our own restatement removes it, so the mark would have to be kept alive across fetches.
- **SEC rows are never restated in the database**, by design; the review's check expected Honeywell's SEC years at ~350M.
- **Amendment:** tighter rule agreed; use `dei:EntityCommonStockSharesOutstanding` (SEC cover page) instead of Yahoo counts, with a hand override only as a fallback for non-SEC filers; SEC rows stay as first filed (the check corrected).

### What changed

- **`split_events` columns** (`data_layer/split_events.py`):
  - **`split_ratio`** — the part of the factor that moved the share count: `ratio` for a split, 1 for a spin-off, 1/n for a split + spin-off. `ratio` stays as Yahoo sent it.
  - **`kind = 'split+spinoff'`**, new.
  - **`cover_move`** — cover-page count after ÷ before, beside the existing `shares_move` (statement counts).
  - **`basis`** gains `sec_cover` and `override`.
- **The combined rule** (non-standard factors only): the share count moved by **1-for-n** (within 5%) and the factor × n — what is left for the spin-off — is **1.1 to 10**.
  - Evidence: statement counts first; **cover counts only when the statement counts are missing or undecided** (neither about the ratio nor about flat).
  - Leftovers of 1.02-1.1 are **listed, not stored** (`near_combined`, printed by the build script) — amendment point 1.
- **Cover counts:** new `financials.db` table `sec_cover_shares` (`data_layer/sec_cover_shares.py`). The EDGAR fetch now keeps `facts.dei` from the response it already reads and writes it with each batch — no extra request.
  - One-time fill: `scripts/fetch_sec_cover_shares.py` (SEC company-concept API, this one field) for the 589 companies (779 symbols) with a non-standard factor: 22,763 counts for 502 symbols; 104 companies publish none; 0 failures; ~7 minutes.
- **Hand override (fallback):** `settings.SPLIT_EVENT_OVERRIDES`, `{"SYMBOL YYYY-MM-DD": split_ratio}`, documented beside the KRE override. Empty.
- **Readers:** `load_real` now returns `split_ratio` for kinds `split` and `split+spinoff` (`COALESCE(split_ratio, ratio)`, so rows written before the column existed still read as real splits). Every reader goes through it: the analysis EPS basis (`metrics.eps_current_basis`), sector-index share counts, the fundamentals chart, `staleness.split_since_fetch` and the Yahoo restatement — no reader code changed.
- **Rebuild:** `scripts/build_split_events.py --write` (it now loads cover counts and prints the combined and near lists); then `scripts/restate_yahoo_splits.py --write` (backup `backups/data_system_fixes/2026-12-15_21-59-31_restate_yahoo_splits`).
- **Docs:** `databases/ohlcv.md` (table `split_events`), `databases/financials.md` (new table `sec_cover_shares`, the EDGAR split-basis note), the module docstrings.

### Results

- **`split_events`:** 10,180 events. Exactly **8 change kind**, all to `split+spinoff`; no other event changes kind or basis (the one new row, CIGL 2026-12-07, is a fresh event):

  | Symbol | Date | Factor | Was | Split part | Leftover | Evidence (statement / cover) |
  |---|---|---|---|---|---|---|
  | MSI | 2011-01-04 | 0.2474 | split (ratio) | 1/7 | 1.73 | 0.142 / 0.143 |
  | ITT | 2011-11-01 | 3.0157 | spinoff (default) | 1/2 | 6.03 | 0.500 / 0.512 |
  | LDOS | 2013-09-30 | 0.4050 | split (ratio) | 1/4 | 1.62 | 0.249 / 0.250 |
  | HLT | 2017-01-04 | 0.4873 | split (ratio) | 1/3 | 1.46 | 0.333 / 0.333 |
  | TWO | 2017-11-02 | 0.6105 | split (ratio) | 1/2 | 1.22 | 0.504 / — |
  | DD | 2019-06-03 | 0.4725 | split (ratio) | 1/3 | 1.42 | 0.333 / 0.332 |
  | ENOV | 2022-04-05 | 0.5810 | split (ratio) | 1/3 | 1.74 | 0.351 / **0.335** |
  | HON | 2026-06-29 | 0.9535 | spinoff (default) | 1/2 | 1.91 | — / **0.500** |

  - All 8 are known split + spin-off cases: Motorola Mobility, Exelis / Xylem, the new SAIC, Park Hotels / Hilton Grand Vacations, Granite Point, Corteva, ESAB, Honeywell Aerospace.
  - Where both are present, statement and cover counts agree independently (5 of 5).
  - **Two found by the cover counts:** Honeywell (no SEC statement rows near the date) and Enovis (statement move 0.351 is 5.3% off 1/3, just outside the 5%; its cover move 0.335 is clean).
  - **Near list (leftover 1.02-1.1): empty.** Honeywell's Solstice spin-off (2025-10-30, 1.061) has no share move, so it is a plain spin-off, not a near case.
- **The review's check, `ohlcv.db`:** HON 0.9535 `split+spinoff` (`sec_cover`, split part 0.5); ITT 3.0157 (`sec_shares`, 0.5); DD 0.4725 (`sec_shares`, 0.3333). As expected.
- **The review's check, `financials.db`** (corrected by the amendment):
  - Honeywell's Yahoo quarters **2025-03 651.7 → 325.9M** and **2025-06 640.9 → 320.4M** (EPS 2.22 → 4.44, 2.45 → 4.90). The review named only 2025-06; 2025-03 was on the old basis too.
  - SEC years 2019-21 stay 730.3 / 711.2 / 700.4M as filed. Yahoo years 2022-25 341.6 → 321.4M unchanged.
  - The restatement over all symbols changed only these 2 rows (14 cells); a second run changes nothing.
- **Readers on one basis** (fundamentals chart's split-adjusted EPS, the same function the analysis uses): Honeywell SEC 2019-21 **16.82 / 13.44 / 15.82** beside Yahoo 2022-25 14.54 / 16.94 / 17.42 / 15.98 — before, the SEC years read half that (8.41 / 6.72 / 7.91). Its SEC share counts × 0.5 = 365 / 356 / 350M beside Yahoo's 342-321M.
- **Type check:** 0 errors in the changed modules and scripts.

### Found while checking

- **Cover counts used everywhere was too wide.** A first version let cover counts also decide plain split-vs-spin-off events. It flipped ~20 more events and gave a false combined hit: SNFCA 2012 (statement counts 1.049 = its 5% stock dividend; cover counts 0.51). Narrowed to the combined check, and only when statement counts are missing or undecided. The wider use is offered below, not built.
- **ENOV** would have been missed on statement counts alone (5.3% off 1/n).

### Not done

- **Yahoo's own counts as evidence (review step 3 as written): skipped**, per the amendment — replaced by SEC cover counts.
- **The quote's `sharesOutstanding` before vs after: not possible** — `quotes.db` holds one snapshot per symbol, no history.

### After the analysis run (2026-12-16 09:34, prices 2026-12-11)

- **Log:** clean; 11 sector + 142 industry index series; benchmark push OK; peak RAM 8.7 GB.
- **Honeywell EPS growth** (`analysis.db`, vs the 2026-12-13 backup): `eps_cagr_5y` **18.9 → 3.5%**, `eps_growth_trend` **18.9 → 3.5%**, `eps_growth_vol` 19.9 → 9.3, `eps_growth_checked` 18.1 → 3.5. The old figures were the false growth of SEC years read at half their size; ~3%/yr is Honeywell's real EPS growth. `eps_ttm` 22.22 unchanged (recent Yahoo quarters).
- **The EPS series, same data, only the split part swapped** (`metrics.eps_current_basis`, the function the analysis uses):
  - HON: with the old split part the basis test could not place 2012-16 or 2018 (NULL); now every year sits on one basis, 7.38 (2012) → 17.42 (2024).
  - ENOV (Colfax before 2022): years before 2022 ×3 instead of ×1.72 — its 1-for-3 reverse split. Its growth columns differ from the backup mostly through the backup's older data (2025 losses), not this change.
  - ITT: unchanged (all stored years are after 2011).
- **Sector index share counts** (`sector_index._split_adjust_shares`): Honeywell's SEC-era counts enter at **342-392M** (was 685-783M, double — the spin-off part had left the reverse split out). Its weight in Industrials / Conglomerates for 2008-2021 was twice its size; `indices.db` keeps levels only, so the check is on the weights' input.
- The backup is from an older analysis (2026-12-06 data), so differences in other columns (revisions, DD's `eps_yoy_q`) are data refreshes, not this change.

## Open items

None — part 5 closed by the reviewer (2026-12-16). Notes and decisions:

- **Timing of cover evidence:** `split_events` is rewritten on each OHLCV fetch, the cover counts on each EDGAR fetch (30-day lock). A combined event's first cover count after the date is used from the first OHLCV fetch after the EDGAR fetch that brought it — the same lag as the existing SEC statement evidence.
- **Declined for now (reviewer, 2026-12-16; their findings §3.44, part 5 closed) — cover counts for plain split-vs-spin-off events too.** Most flips are tiny stock dividends that move no share count materially, and some flips would be wrong. The proposal as measured: It would give evidence to events now on `default`. Measured on the stored data (first version): ~20 kinds flip — mostly right (Simon 2009, Marriott 2009 and Southern Copper 2025-26 stock dividends → `split`; RBKB 1.397 → `split`), some doubtful (CZFS / FNRN / CETXP 1.01-1.05 stock dividends → `spinoff` on flat cover counts; ILLR 2024 a merger → `split`). Not built.

## Known gaps / limitations

- Only 1-for-n split parts with a 1.1-10 leftover are caught. A forward split with a spin-off, or a reverse split with a spin-off factor under 1.1, is not (none seen; the near list watches 1.02-1.1).
- Companies that tag each share class separately have no cover counts; a non-SEC filer has neither — those need `SPLIT_EVENT_OVERRIDES`.
- ADRs and foreign twins share the company's CIK, so their cover counts are ordinary shares, not ADRs: an ADR ratio change won't show in them.
- ITT and DuPont rest on the stored counts and the companies' well-known 2011 / 2019 transactions, not re-read in filings (as in the review).
