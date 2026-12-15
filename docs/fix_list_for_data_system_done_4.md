# Fix list — what was done, part 4

Response to `docs/fix_list_for_data_system_4.md` §35 (found 2026-12-14 on the data of the 2026-12-14 run, prices 2026-12-11), including its **Amendment 2026-12-14** (answers to the questions after the first test build). Part 1 — §1-§25, rounds 1-20 — is `docs/fix_list_for_data_system_done.md`; part 2 — §26-§32, rounds 21-30 — is `docs/fix_list_for_data_system_done_2.md`; part 3 — §33-§34, rounds 31-34 — is `docs/fix_list_for_data_system_done_3.md`.

It records what was fixed and how, the test results, what was skipped or deferred and why, and where the data showed something different from the review.

**Status words:**
- **Fixed** — the item is done in full.
- **Partly fixed** — some bullets of the item are done; the rest are listed as open.
- **Fixed differently** — the problem is solved, by another method than the review proposed.
- **Deferred** — accepted or under study, to be done later.
- **Skipped** — not done, with the reason.

**State (2026-12-14):** done — code changed and tested read-only (Round 35), analysis re-run and checked (20:22, see "After the analysis run"). Round 36 (Leisure / IBUY exclusion) tested read-only, analysis re-run and checked (21:02). No open items.

**Test used** (read-only; nothing written):
- `industry_rs.build_map` run in memory on the stored data (`analysis.db` analysis table, `quotes.db` ETF quotes and `fund_holdings`, `ohlcv.db` prices to 2026-12-11).
- The new map compared row by row with the stored `industry_benchmark` table.
- Two runs: the rule as first written, then with the amendment's name guard. The numbers below are from the second run unless marked.

## Round 35 — §35 theme funds that span neighbouring industries (2026-12-14)

**Status: Fixed** — the review's three steps plus the amendment's name guard. One new pick (Leisure → IBUY) was rejected afterwards: see Round 36.

### What changed

- **Theme tier** (`analysis_layer/industry_rs.build_map`), used only when the holdings test gives no pick (`fit` still `sector`):
  - ≥ 60% of the classified top-10 weight in the industry's **sector** (`THEME_MIN_SECTOR_SHARE`) and ≥ 10% in the **industry** (`THEME_MIN_INDUSTRY_SHARE`);
  - correlation 0.70+ with the yardstick **and** 0.05+ above the sector SPDR (`THEME_SPDR_MARGIN`);
  - name without "Equal Weight", "AlphaDEX", "Dividend" or "Yield" (`THEME_EXCLUDE_NAME`, quotes `longName`) — amendment point 1;
  - highest correlation wins, near-ties to the longest history (the same helper as the first tier); `fit = 'theme'`.
- **Sector shares:** `_holdings_shares` now also returns each ETF's share per **sector**, from the same classified holdings (industry → sector by the industry's most common sector).
- **Stored columns:** `benchmark_holdings_share` holds the industry share for theme picks too. `n_qualified` still counts only holdings-test ETFs.
- **Hand override:** still beats a theme pick; the theme pick moves to `runner_up`, as an `industry` pick does.
- **`industry_etf_fit`** in the `analysis` table gets the new value `theme`. The Filter page's multi-pick shows it without code changes.
- **Docs:** module docstring, `databases/analysis.md` ("Table `industry_benchmark`"), the `industry_etf_fit` hint (`config/param_hints.py`), `.claude/docs/screening_system.md`.

### Results

- **Fits:** stored 57 `industry` / 89 `sector` → **57 `industry` / 12 `theme` / 77 `sector`**. Only theme picks changed; no `industry` row moved.
- **Scale:** the 12 industries hold 460 companies (136 of $2B+); 403 have a stored `rs_vs_industry_1y` that will be measured against the theme fund.
- **The review's 8 industries:**

  | Industry | Pick | corr | SPDR corr | industry / sector share |
  |---|---|---|---|---|
  | Specialty Retail | XRT | 0.839 | 0.612 | 20% / 70% |
  | Apparel Retail | XRT | 0.849 | 0.653 | 20% / 70% |
  | Department Stores | **XLY (no change)** | — | 0.455 | XRT 12% / 70%, corr 0.684 |
  | Integrated Freight & Logistics | IYT | 0.810 | 0.622 | 18% / 81% |
  | Trucking | XTN | 0.861 | 0.629 | 13% / 90% |
  | Furnishings, Fixtures & Appliances | XHB | 0.843 | 0.671 | 11% / 60% |
  | Lodging | PEJ | 0.721 | 0.637 | 14% / 66% |
  | REIT - Residential | REZ | 0.901 | 0.825 | 28% / 100% |

  - **Department Stores:** XRT passes the shares but correlates 0.684 with today's yardstick (DDS, M, PLBL, KSS), not the review's 0.73 (another member basket). Left on XLY with the 0.70 floor, as the amendment says.
  - **Lodging:** before the name guard RSPD won (0.743); with it, PEJ (0.721), as the amendment expected.
- **Other industries that switch (the amendment's point 5):**

  | Industry | Pick | corr | SPDR corr | industry / sector share |
  |---|---|---|---|---|
  | Electrical Equipment & Parts | GRID | 0.877 | 0.771 | 21% / 75% |
  | Home Improvement Retail | XHB | 0.853 | 0.597 | 19% / 60% |
  | Other Precious Metals & Mining | SILJ | 0.900 | 0.509 | 10% / 100% |
  | Scientific & Technical Instruments | SNSR | 0.863 | 0.798 | 19% / 74% |
  | Leisure | **IBUY** | 0.753 | 0.677 | 10% / 60% — see open items |

- **Dropped by the name guard** (first run's picks): Entertainment (RSPC), Aluminum (FXZ), Footwear & Accessories (FXD), Leisure (RSPD → now IBUY), REIT - Diversified and REIT - Hotel & Motel (KBWY), REIT - Office (RIET). All but Leisure are back on their sector SPDR, as the amendment expected.
- **The §31 bad picks:** all still rejected — Advertising Agencies XLC, Specialty Business Services XLI, Real Estate Services XLRE, Apparel Manufacturing XLY, Engineering & Construction PKB (`industry`).
- **Tier 1 untouched:** FXG for Packaged Foods and FXO for Insurance - Diversified stay as `industry` (the name guard applies to the theme tier only).
- **Type check:** 0 errors in `industry_rs.py` and `param_hints.py`.

### Found while checking

- **First run (rule as written): 18 theme picks**, 11 outside the review's list. Four came through broad equal-weight / AlphaDEX sector funds (RSPD, RSPC, FXD, FXZ), three through high-yield REIT baskets (KBWY ×2, RIET). Sent back as questions; the amendment added the name guard.
- **GRID's share:** 21.5%, not the review's 9%. The amendment confirms ours: the review classified holdings by ticker only, without matching foreign listings by name (ABB, Schneider).

### Not done

- **Structural test for broad funds: skipped**, per the amendment. Structure doesn't separate RSPD from XRT (see its point 1).

### After the analysis run (2026-12-14 20:22, prices 2026-12-11)

- **Log:** "Industry benchmarks — 146 industries: sector 77, industry 57, theme 12; 12 changed since last build". Peak RAM 8.7 GB. Benchmark push to FAPortfolio OK.
  - A first attempt at 19:05 crashed in the per-symbol step (Windows could not read a page of `python314.dll` back from disk, exception 0xc000001d, while a game used much of the RAM). Nothing was written; the rerun was clean. Not related to this change.
- **The review's check SQL:** all 8 industries as in the test build — 7 on their theme ETF with `fit = 'theme'` and `previous_benchmark` the sector SPDR; Department Stores on XLY. The §31 bad picks unchanged: XLC / XLY / XLRE / XLI, Engineering & Construction on PKB.
- **Stored map vs the read-only test build:** 0 of 146 rows differ (benchmark, fit, correlation).
- **`rs_vs_industry_*` outside the 12 industries:** 0 values changed, 0 NULL flips (5,895 1-year, 5,197 3-year values).
- **Inside the 12 industries:** 403 companies with a 1-year value, as before. `industry_etf` / `industry_etf_fit` match the map for all 460 companies. Median change per industry (percentage points, 1y / 3y) — a constant shift by the difference between the two ETFs' returns:

  | Industry | was → now | 1y | 3y |
  |---|---|---|---|
  | Apparel Retail, Specialty Retail | XLY → XRT | −1.2 | +5.2 |
  | Electrical Equipment & Parts | XLI → GRID | +5.9 | −3.1 |
  | Furnishings; Home Improvement Retail | XLY → XHB | +3.4 | +19.8 |
  | Integrated Freight & Logistics | XLI → IYT | −0.6 | +26.1 |
  | Trucking | XLI → XTN | −0.9 | +27.4 |
  | Leisure | XLY → IBUY | +7.8 | +3.4 |
  | Lodging | XLY → PEJ | −17.7 | −36.4 |
  | Other Precious Metals & Mining | XLB → SILJ | +35.0 | −122.9 |
  | REIT - Residential | XLRE → REZ | −6.9 | −20.2 |
  | Scientific & Technical Instruments | XLK → SNSR | −16.3 | +26.8 |

  - The largest, SILJ −123 over 3 years: junior silver miners far outran the materials SPDR, so a silver miner that merely kept pace with its peers no longer reads as a big winner. This is the point of the fix.

## Round 36 — Leisure / IBUY excluded by hand (2026-12-14)

**Status: Fixed** — the reviewer's answer to the open Leisure question: option B, a settings exclusion of the pair.

### The case

- After Round 35, Leisure was benchmarked against **IBUY** (Amplify Online Retail, equal-weight): corr 0.753 vs XLY 0.677, sector share 60.3%, industry share 10.4% from **one** holding — Peloton, ~3% of the fund.
- The reviewer's verdict: an online-retail fund is no yardstick for Hasbro, Mattel or Planet Fitness, and §31 already rejected it for Real Estate Services.
- **Why not a rule:** a "2+ holdings in the industry" rule, or a sector floor above 60.3%, would also drop wanted picks that rest on one holding: XTN (RXO), PEJ (Marriott), SILJ (Buenaventura), XHB (SharkNinja, sector share 60.2%), SNSR (Garmin). Adding "Internet" to the name guard would catch SNSR (an Internet of Things fund). One documented exception is cheaper.

### What changed

- **New setting `INDUSTRY_BENCHMARK_EXCLUDE`** (`config/settings.py`, next to `INDUSTRY_BENCHMARK_OVERRIDES`), `{industry: [ETF, ...]}` = `{"Leisure": ["IBUY"]}`, with the reason in a comment.
- `industry_rs.build_map` drops an excluded ETF for that industry in **both** tiers (holdings test and theme). The pair only: IBUY stays a candidate for other industries, and a real leisure fund could still qualify for Leisure later.
- **Docs:** module docstring, `databases/analysis.md` (the `override` entry and the theme tier's known limit).

### Results (read-only test build, stored data, prices 2026-12-11)

- **Fits:** 57 `industry` / **11** `theme` / **78** `sector`.
- **Against the stored map (Round 35's run):** exactly one row differs — Leisure, IBUY `theme` → **XLY `sector`** (corr 0.677). IBUY is picked for no industry.
- **Type check:** 0 errors in `industry_rs.py` and `settings.py`.
### After the analysis run (2026-12-14 21:02, prices 2026-12-11)

- **Log:** "Industry benchmarks — 146 industries: sector 78, industry 57, theme 11; 1 changed since last build". Peak RAM 8.7 GB.
- **Leisure:** XLY, `fit = 'sector'`, corr 0.677, `previous_benchmark` IBUY. IBUY is picked for no industry.
- **Stored map vs the read-only test build:** 0 of 146 rows differ.
- **Leisure companies:** all 40 have `industry_etf` XLY / `industry_etf_fit` `sector`, and their `rs_vs_industry_1y` / `_3y` equal the values from before Round 35 (40 of 40 each, NULLs included).

## Open items

- None for §35.

## Known gaps / limitations

- Single holdings carry the 10% industry share in equal-weight funds (see IBUY). The name guard catches only funds whose name says what they are; the rest need a hand exclusion (Round 36).
- Thresholds (60% / 10% / 0.05 / the name list) come from the review's 13 test cases plus the 19 funds named in the amendment. No sweep over all candidate ETFs.
- Only Yahoo's top 10 holdings, as for the holdings test.
