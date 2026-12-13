# Fix list triage

Internal tracker for working through `docs/fix_list_for_data_system.md` on branch `feature/data-system-fixes`. Results for the reviewer go in `docs/fix_list_for_data_system_done.md`.

## Part 2 hand-over (§26-§32, started 2026-12-05) — READ FIRST after a compact

- **Task:** fix §26-§32; report in `docs/fix_list_for_data_system_done_2.md` (update after EACH fix is done + tested; style = part 1 report). Work on master, no branch; commit only when asked (§28-§32 except §26/§27/§31 + the outage fix committed 2026-12-06). User runs full analysis; I do read-only test builds only.
- **Order:** §28 → §29 → §32 → §30 → §26 → §27 → §31.
- **Done + reported:** §28 (round 21), §29 (round 22), §32 (round 23), §30 (round 24 — stored rows restated, backup `2026-12-05_11-18-32_restate_yahoo_splits`; scratch tools `s30_dry2.py` dry run on a backup copy, `s30_consist.py` NI = EPS x shares check, `s30_build.py old|new` subset build with old = backup financials).
- **PENDING — Yahoo outage re-fetch (2026-12-06):** Yahoo serves income statements without share/EPS lines (since 00:38). Stored blanks refilled; code guard shipped (committed 122b73b). 686 companies' NEW periods still lack shares/EPS.
  - Check: `python -m scripts.refetch_yahoo_outage --dry-run` (probe MSFT/AAPL; prints "share lines are back" or "still serves … without share lines"). When back: run it without `--dry-run` (backup + re-fetch ~20 min, gates off in-process), confirm "Still without shares/EPS afterwards" ~0, add the outcome to report Round 24 "After the 2026-12-06 fetch". Then the user runs a full analysis.
  - Check ONLY when the user asks (no automatic or start-of-session checks, user 2026-12-06). User OK'd me running it once the probe passes.
  - **2026-12-07: still empty, and it is Yahoo's side.** A direct timeseries request for MSFT returns net income but NO data for annual Diluted/Basic EPS and Diluted/Basic Average Shares; yfinance 1.8.0 (latest, no upgrade available) still requests them; annual, quarterly and TTM all lack them; balance-sheet share counts are fine.
  - **Plan (agreed 2026-12-07):** the user asks again in a few days. If still empty then: build an SEC fallback — fill a Yahoo row's empty diluted/basic EPS and average shares from the SEC figures for the same period (most of the 686 are SEC filers); test on the 686. Not started.
  - **2026-12-13: still empty → SEC fallback BUILT (uncommitted).** `EDGARFinancials._fill_yahoo_per_share` + `_per_share_plausible` (NI within 10%, EPS×shares vs NI 0.8-1.25, shares within 0.5-2x of nearest Yahoo count), marker `per_share_source='edgar'`, cleared by Yahoo's `_write` when Yahoo sends its own lines. Trial on db copies (scratch `sec_fill_trial.py`, `sec_fill_check.py`, `trial/`): 66 rows / 26 of 43 companies filled, 0 Yahoo values changed or lost, 48/48 consistent. One-time `scripts/fill_yahoo_per_share_from_sec.py` running 2026-12-13 ~08:10 on 4,613 companies (baseline 8,993 empty Yahoo rows with NI). DONE + reported (Round 29): 2,443 Yahoo rows filled (1,153 co), 0 Yahoo values changed/lost, 1,793/1,812 consistent within 10%; empty rows 8,993 → 6,643 (2026: 2,686 → 1,342). Backup `2026-12-13_08-03-44_fill_yahoo_per_share_from_sec`. Scratch `sec_fill_live.py`. The outage re-fetch is NOT needed anymore. NEXT: commit (when asked) → ONE full read-only test build → user's full analysis run → compare + checks (see recap list).
- **§26, §27, §31 DONE + reported (rounds 25, 26, 27; 2026-12-06).** §26: two bugs found after the re-fetch and fixed (bridge gap by month + 3x check; seam exception = first-filed value in Yahoo's first year), 302 companies re-fetched twice; final backups `…_09-25-02_…` (before all), `…_10-29-49_…` (after run 1), `…_10-42-32_…` (after run 2). Scratch: `s26_diffdb.py` (diff vs 09-25 backup; writes `s26_gained_latest.txt`), `s26_oldnew.py SYM…` (HEAD vs new code on cached facts), `s26_series.py SYM…`, `s26_build.py old|new` (subset `s26_gained_302.txt`), `s27_build.py old|new`, `s27_syms.json`. Committed 5b833ad.
- **Round 28 follow-ups DONE + reported (committed b46b36e, 2026-12-06):** pre-launch years (`PRE_REVENUE_SHARE` 2%, `metrics.revenue_started`, `health._margins`; scratch `pre_build.py old|new`), Regional Banks override (`INDUSTRY_BENCHMARK_OVERRIDES`, map column `override`), Exelon looked at (Constellation restatement; possible new rule 'restated years inside SEC history' — offered, not started).
- **Finally:** ONE full read-only test build (pickle to scratchpad) — AFTER the outage re-fetch and the user's analysis run — for the user to diff against their run; tell the user a full analysis run is needed. Offer a commit (only on request).
- **Lesson (§30):** `import testbuild` stubs EVERY Database write process-wide — never import it before a step that must write (a copy); an empty subset = a FULL build, assert non-empty.
- **Scratchpad tools** (`C:\Users\chalb\AppData\Local\Temp\claude\s\429054493001\scratchpad`): `testbuild.py` (read-only run_analysis, all Database writes captured, push disabled; run with cwd = project), `s32_diff.py old.parquet new.parquet` (column diff), `staleness_old.py` (HEAD copy), `s30_dry.py` (restate dry run on a copy), `s26_diag.py` (cause per lost revenue year; SEC facts cached in `s26_facts/`), `s26_values.py tests|fallback SYM…` (tag values vs Yahoo by year), `s26_sample.py N` (random-N validation of the new rules), `postfetch.py` (post-fetch §28-§32 checks), `lost_cells.py` (Yahoo cells blanked vs the pre-fetch backup).
- **Rules learned:** never `git stash` (the user edits `docs/fix_list_for_data_system.md` — their uncommitted §26-§32 text); save scratch files with absolute paths; pre-existing pyright errors: pipeline.py ~390, yfinance_fetcher.py ~925, symbols.py ~298/300.

## Waiting for your input

- **Group H part 4 (relative strength vs the industry) done 2026-11-22:** the analysis run checked. One fix after it (3-year values missed price flags older than 2 years), applied by the next runs.
- **Possible follow-ups from H part 4** (not started, your call): residual (beta-adjusted) momentum; a stickiness rule for near-equal ETFs; RS vs industry in the momentum score.
- **Group H part 3c (REIT payout on FFO) done 2026-11-21:** the analysis run checked (stored = test build).
- **Possible follow-ups from H part 3c** (not started, your call): score REITs on `ffo_payout` instead of the net-income payout (REIT band 80-95%); P/FFO for REITs; `div_outgrowing_earnings` still uses net-income growth for REITs.
- **Group H part 3b (growth phase) done 2026-11-21:** the analysis run checked (stored = test build).
- **Group I (indices) done 2026-11-22, checked after the analysis run** — review log round 20 (industry back-fill; coverage recorded; 60% start rule dropped; Yahoo historical shares parked). Research:
  - **Check still fails:** Internet Content 2013 +256% (Google / Meta / Baidu unweighted). GOOGL has no SEC rows before 2015 (old Google Inc. CIK); Baidu none.
  - **Main cause is missing share counts for big members, not only early years:** Uranium 2016 +114% vs URA −1% — Cameco ($25B of ~$37B) has counts only from Yahoo's window (~2022; IFRS filer), so four micro-caps carry the index (Centrus +284%).
  - **Coverage** (members with a count / priced members, by today's market cap): all industries 51% in 2009, 61% 2012, 69-71% 2015-2021, 100% 2024; 45-50 of 145 industries below 60% in 2012-2021.
  - **Vs best-fit industry ETFs** (95 industries, 1,460 industry-years): 25% of first years > 25pp off, ~10% of later years (ETF composition differs, so 10% is the floor).
  - Shares and `close` are both on today's split basis, so a back-filled count needs no split arithmetic. A coverage table can go in a NEW `indices.db` table: the FAPortfolio push copies only its two tables.
 (all four parts checked after their analysis runs; review log rounds 16-19): share counts at the wrong scale, one currency per company, share-basis breaks, the wrong revenue line. **Next: Group I.**
- **Parked follow-ups from the seams** (your call, 2026-11-22: low value, skipped for now):
  - **EPS tagged at the wrong scale** (~1,100 rows, ~220 companies, mostly quarters; ICE). EPS trends already drop such rows — implied shares (net income / EPS) are > 2.5x off (`metrics.eps_current_basis`); only loss quarters, where that test can't run, get through. A fix = an import rule + a stored repair.
  - **Toyota's share basis:** SEC ordinary (pre-2021 split) vs Yahoo ADS is 2.15x, under the 2.5x break test; lowering the test would catch real share issues elsewhere. One company.
  - **Yahoo share counts 4x too high** (FirstEnergy, Digital Realty): kept out of per-share trends, not corrected.
  - **Japanese banks' and Carlyle's SEC revenue** dropped (another definition than Yahoo's), not converted.
- **Revenue-per-share seams in `financials.db` (found in 3b, pre-existing; resolved 2026-11-22, see above):** 295 of 1,956 listed ≥ $2B companies have a > 2.5x one-year jump in revenue per diluted share (both years > $100M revenue). Causes seen:
  - **share counts in thousands vs units** (×1,000-1,000,000 jumps: Kohl's 2022, Teva 2019, PACCAR 2018, Bruker 2021, Nomura 2023);
  - **currency / ADS basis switch** between sources (Alibaba: USD per ordinary share → CNY per ADS, 2023);
  - **pre-split ordinary counts next to ADS counts** (Toyota);
  - **a narrower revenue line on old rows** (American Express 2019-21: ~$28B vs ~$53B).
  - They also reach `revenue_growth_trend`, EPS fills and the Peer Strength per-share measures. The robust trend absorbs one odd year, so labels mostly hold. Fix belongs at import (Group A style), not as an analysis mask.
- **Group H part 3a (stock category) done 2026-11-21:** the analysis run checked (stored = test build). Next: 3b growth phase labels (track record from SEC years, not Yahoo's first-trade date — Yahoo resets it), 3c REIT FFO payout, part 4 relative strength vs the industry; then Group I.
- **Small existing issue found (H part 2):** `ps` is stored as infinity for 2 symbols (BTQ, APMCF: revenue near zero) — not valid JSON for the UI; a ratio guard like the peer-median one would fix it.
- **Possible follow-ups from H part 1** (not started, your call): Yahoo's EBITDA below operating income (210 listed companies) also affects `debt_to_ebitda`, `ev_ebitda` and `ebitda_negative` — the health check's operating-EBITDA fix could be used there too; share the one-row-per-year table between Piotroski and the health check (~3 s a run).
- **Score validation (§18 step 5)** waits for data: `score_history.db` started 2026-11-15; test later returns per score decile once a few months of runs exist.
- **Possible follow-ups from G part 1** (not started, your call): variable-dividend payers (Cal-Maine, Argentine banks) can read as cuts; specials of semi-annual payers are not detected; more `fair_value_tail` causes could be handled per model (Graham for distressed companies).
- **Possible follow-ups from F** (not started, your call): a change-of-basis rule for loss years (Talen's pre-bankruptcy EPS rows are kept); a two-year-trough rule for growth trends (UAL / DAL COVID recovery).
- **Possible follow-ups from E** (not started, your call): cap per-quarter earnings surprise at ±100%; a target-upside metric (would need the §20 target clean-up first); watch Yahoo's silent throttling at the end of long runs.
- **Possible follow-ups from D** (not started, your call): delisted-company history (§22, deferred); a liveness signal for warrants / units / SPACs (no price history); more industry overrides as misfits turn up.
- **Possible follow-ups from C** (not started, your call): split CHRD-style stitched histories (old + new company); correct reverse splits Yahoo never recorded (QH) instead of only flagging them; show `price_flags` on the price chart.
- **SEC refresh waves** (decided 2026-11-11, open to change): ~45 days after each calendar quarter-end the weekly run gets ~1 hour longer. Can be spread over several weeks if it bothers you.
- **Possible follow-ups from B** (not started, your call): fallback tags for 104 banks with no `NoninterestExpense`; `SalesRevenueGoodsNet` / bank revenue tags for older KO, JNJ, WFC years; a derived fiscal-Q4 quarter (Agilent and others have no 3-month Q4 in SEC data).

## Groups

| # | Group | Items | Status |
|---|---|---|---|
| A | Import cleaning rules | §5, §7 (ranges), §24, §25.5 | ✅ done 2026-11-11 · §20 EBITDA moved to F/G |
| B | EDGAR backfill rework | §1, §4, §12, §13, §14, §22 filed date, §23 | ✅ done 2026-11-11 · re-fetched + analysis run · §14 steps 2-4 → F |
| C | Price-history validation | §3, §20 (stale runs, gaps) | ✅ done 2026-11-12 · repair-when-broken + `price_flags` + analysis window cleanup + `price_issues` |
| D | Symbol state & identity | §15, §6, §25, §22 delisted history · + preferred tickers carrying old EDGAR rows (found in B) | ✅ done 2026-11-12 · delisted mark + monthly re-checks + recovery pass, type corrections, CIK / company_id, industry overrides · §22 deferred |
| E | Signals consistency | §11, §7 (dates, TTM lag, currency), §20 (surprise, currency, insiders, targets) | ✅ done 2026-11-14 · past dates NULL, earnings-driven financials refresh, surprise near zero, revenue chain check · currency / insiders / targets recorded (don't reach the screens) |
| F | Analysis foundations | §2, §10, §16, §20 (EV, EBITDA definition), §14 steps 2-4 (split basis via `filed_date`, Talen) | ✅ done 2026-11-14 · all-class market cap, EPS on one split basis, robust growth (Theil-Sen, `_growth_tau` replaces `_growth_r2`/`_cv`), EV + minority / preferred, normalized EBITDA · Talen loss rows open |
| G | Analysis built on F | §9, §17, §19, §18 | part 1 ✅ done 2026-11-15 (§9 regular dividends, §17 fair values, second lines) — analysis run checked · part 2 ✅ done 2026-11-15 (§19: Piotroski, peer universe, negative-denominator ratios) — analysis run checked · part 3 ✅ done 2026-11-15 (§18: input counts, fixed ranking universe, trend + forecast-checked growth, score history) — analysis run checked · score validation waits for history |
| H | New calculations | §21 · + §19 relative strength vs the industry | part 1 ✅ done 2026-11-16 (health check, peak check, dividend warning) — analysis run checked · part 2 ✅ done 2026-11-16 (Peer Strength) — analysis run checked · part 3a ✅ done 2026-11-21 (stock category) — analysis run checked · part 3b ✅ done 2026-11-21 (growth phase) — analysis run checked · part 3c ✅ done 2026-11-21 (REIT payout on FFO) — analysis run checked · part 4 ✅ done 2026-11-22 (relative strength vs the industry) — analysis run checked |
| I | Indices | §8 — touches FAPortfolio's `indices.db` contract | ✅ done 2026-11-22 · industry back-fill, `index_coverage` table (not pushed); checked after the run |

**Order:** B before F (share counts, EPS); F before G; §15 before §18.

## Notes carried forward

- **§4 / §12 resolved:** `form` is used for flows only (never quarterly reports); balance-sheet dates follow the accepted year-ends. See the done file.
- **Group B lessons:** the SEC can re-point a ticker at a new company record (history guard added); preferred-share tickers sit outside the EDGAR scope but carry old EDGAR rows (→ D).
- **Backups for this project:** `backups/data_system_fixes/` — `2026-11-11_18-09-23_refetch_edgar` (before the full re-fetch), `2026-11-11_20-34-23_refetch_edgar` (before the repair pass).
