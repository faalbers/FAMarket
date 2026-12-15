# Fix list — what was done, part 3

Response to `docs/fix_list_for_data_system_3.md` §33-§34 (found 2026-12-14 on the data of the 2026-12-13 run, prices 2026-12-11). Part 1 — §1-§25, rounds 1-20 — is `docs/fix_list_for_data_system_done.md`; part 2 — §26-§32, rounds 21-30 — is `docs/fix_list_for_data_system_done_2.md`.

It records what was fixed and how, the test results, what was skipped or deferred and why, and where the data showed something different from the review.

**Status words:**
- **Fixed** — the item is done in full.
- **Partly fixed** — some bullets of the item are done; the rest are listed as open.
- **Fixed differently** — the problem is solved, by another method than the review proposed.
- **Deferred** — accepted or under study, to be done later.
- **Skipped** — not done, with the reason.

**State (2026-12-14):** done — code changed and tested read-only (Rounds 31-32), re-fetched (Round 33), analysis re-run and checked (Round 34). Open items at the end.

**Test used for both rounds** (read-only; every database connection opened `mode=ro`):
- Fresh SEC company facts for 750 companies: 332 with annual rows < 300 days apart (§34), 289 with an SEC year that has net income but no revenue between revenue years (§33; 71 in both), and 200 random other SEC companies as a control.
- Each company run through the old code (a copy of `edgar_fetcher.py` before the change) and the new code: extraction plus the write's own steps (currency, history guard, seam test, Yahoo split, and the new Yahoo-overlap drop), stopping before the write.
- 655 companies had SEC data; 92 had no CIK / facts.
- Three runs: the first two found two problems in the first version (see "Found while checking" in each round), fixed before the third. The numbers below are from the third run.

## Round 31 — §33 good early revenue years lost when a tag turns into a sub-line (2026-12-14)

**Status: Fixed differently** — the review's bullet 2 (older-side bridge), with an extra guard; bullets 1 and 3 skipped.

### The cause

- Herc's `RevenueFromContractWithCustomerIncludingAssessedTax` is the total in FY2016-20 (1.555 → 1.781B) and a sub-line from FY2021 (0.273B of 2.073B).
- The same-year test judges a tag as a whole against Yahoo, and Yahoo has only FY2022 on — the sub-line years — so the whole tag is dropped.
- The bridge needs agreement on both sides of the gap: FY2017 agrees exactly (1.754 vs 1.754), FY2021 doesn't (0.273 vs 2.073), so FY2018-20 stay NULL.

### Fixed

- **Older-side bridge** (`edgar_fetcher._bridge_revenue`, `_unbroken_run`): when the both-sides check fails, a tag may still fill a gap when:
  - it agrees within 25% with the kept revenue on the **older** side;
  - on the **newer** side it is **> 25% below** the kept revenue — it has become a sub-line;
  - its own values run from the older side into the gap with no year-to-year step > 1.5x — the fill stops at the year the tag changed meaning;
  - the filled value is within 3x of the older side.
- **Lost-revenue log** (`_log_lost_revenue_years`): a re-fetch that leaves a stored SEC revenue year without revenue — and no new or Yahoo revenue year within 300 days — logs a warning naming the companies. Herc's loss on 2026-12-13 was silent.
- Docs: `databases/financials.md` (bridge fill, lost-revenue log).

### Where we differ from the review

- **Bullet 1 (judge the tag per year): skipped.** Where Yahoo has no year, "per year against the company's own neighbours" is the bridge, so it adds nothing to bullet 2.
- **Bullet 3 (never drop a stored value without a replacement): skipped.** Earlier rounds blank bad revenue on purpose (sub-lines, the seam test, WDC). Keeping every stored value would bring those back. A warning in the log instead makes the next case visible (see the log results below).
- **Extra guard: the tag must sit BELOW the kept revenue on the newer side.** Without it the first version filled Crane NXT's FY2018-20 with pre-separation Crane (3.35 / 3.07 / 2.94B beside CXT's 1.35B in FY2021) — the case Round 25 kept out on purpose. A sub-line is smaller than the total; a pre-separation company is bigger.

### Found while checking

- **First version too broad (Crane).** See the guard above. Run 1: 38 annual fills in 15 companies, incl. CXT 2018-20 and AVNT 2015 (2.93B where 3.84 / 2.35 sit either side). With the guard: 12 annual fills in 5 companies; CXT and AVNT unchanged.

### Checked

- **The review's check (HRI FY2018-20):** NULL → **1.977 / 1.999 / 1.781B** — the values stored on 2026-11-06. Herc's quarters 2018-Q2 → 2022-Q3 fill too (0.37-0.75B; 2022's three quarters + Q4 ≈ the FY2022 2.74B).
- **New vs the old code**, 655 companies: 68 revenue values filled (12 annual) in 9 companies; 0 lost, 0 changed.
- **New vs the stored rows** (what the re-fetch would write): 38 filled (6 annual: HRI ×3, NPHC, NVEC, VISK — all but HRI micro-caps); 0 lost; 5 changed (BBY FY2011, TMUS FY2014, WES 2011/13/16) — **not this change**: the old code gives the same values on today's SEC facts, from recasts filed since the last fetch.
- **RJET:** fills Mesa's 2016-21 revenue against the old code, but the database already holds those values. Since the last fetch, Yahoo's Republic years make the same-year test drop Mesa's tag. No change against the stored rows.
- **Control sample** (187 companies with data): one change — GNK Q4 2017 revenue filled (75M; FY 0.21B).
- **Lost-revenue log** fired for 3 companies in the test: SKY (1 year, see Round 32), MAMA (2 years of 0 revenue, a shell), VGTK (1).
- **`revenue_growth_trend`**: HRI 18.7% → 19.4% (method checked: the "old" trend recomputed with `metrics.robust_trend` matches `analysis.db` exactly for every company compared).
- **Type check:** 0 errors in `edgar_fetcher.py`.

### Left open

- **Sub-line fills within 25%** are still possible, as in Round 25 (a sub-line that is only 10-20% under the total passes both the older side and the step test).
- **Pre-separation history kept when the tag is bigger** (Crane): unchanged and blank by design — the restated-after-separation case parked in Round 28.
- **The review's side note on HRI FY2008-15** (the whole former Hertz Global Holdings before the 2016 separation): unchanged — the same parked case.

## Round 32 — §34 a fiscal-year change leaves overlapping or doubled annual rows (2026-12-14)

**Status: Fixed differently** — one year per ~12 months by a ranking, rather than "old calendar up to the change, then the new"; plus SEC years near a Yahoo year.

### The cause

- **The short transition periods were already dropped.** Royal Gold's 10-KT 6 months (183 days), L3Harris's 27 weeks (188 days) and Rexnord's 9 months (274 days) all fail the ~1-year duration test (330-400 days) — review bullet 1 was already true.
- **The overlapping rows are real 12-month figures at the new year-end**, from the next annual report's comparative columns:
  - Royal Gold 2021-12-31 0.654B: calendar 2021, a comparative in the FY2022 10-K.
  - L3Harris 2019-12-31 12.856B: calendar 2019 (to 2020-01-03, 370 days), a comparative in the 2020 10-K.
  - Zurn Dec-2019 / Dec-2020: comparatives recast for water only in the 2021 10-K.
- At a change both months are fiscal-year-end months, so both calendars' years are "regular", and the ≥ 300-day rule only protected fill-in years.
- **RBC Bearings:** its FY2022 10-K/A tags each year a second time as 05-01 → 04-30 (same figures), so April became a fiscal-year-end month.
- **Mirion is not a fiscal-year change:** its December rows are the pre-merger SPAC shell (GS Acquisition Holdings II; net income −341 dollars, assets $5,000 in 2019) filed under the same CIK.
- **The pairs split by source** (whole database, 1,082 pairs): SEC-SEC 823, SEC-Yahoo 200, Yahoo-Yahoo 59. A rule in the SEC fetcher can reach the first two only.

### Fixed

- **One year per ~12 months** (`edgar_fetcher._resolve_regular_years`): regular year ends are grouped by month-end; two groups < 300 days apart conflict, and the higher-ranked one is kept:
  1. has a ~1-year revenue fact (drops Mirion's SPAC Decembers);
  2. is a filing's **own** fiscal year — the latest ~1-year end of an annual report — rather than only a comparative (drops Royal Gold Dec-2021, L3Harris Dec-2019, Zurn Dec-2019 / Dec-2020);
  3. more annual reports carry it (drops RBC's April rows: one 10-K/A against three reports);
  4. more facts, then the newer end.
- **SEC years near a Yahoo year** (`_drop_near_yahoo_years`, at the write): an SEC annual row < 300 days from a Yahoo annual row with revenue or net income is dropped. Yahoo stays primary. Example: Republic Airways' SEC Sep-2023 / Sep-2024 (Mesa's years) beside Yahoo's calendar 2023 / 2024.
- **Balance-sheet dates:** an annual-report balance sheet in a fiscal-year-end month but < 300 days from an accepted year is not an annual row (review bullet 4). It is dropped, not made quarterly (see "Found while checking").
- Docs: `databases/financials.md` (`freq`), module docstring.

### Where we differ from the review

- **Bullet 2 ("old calendar up to the change, then the new"):** done as a ranking. It gives the same result on the review's examples (Royal Gold keeps FY June-2021 and drops calendar 2021). It also handles cases with no clean "change": RBC's re-dating and Mirion's SPAC shell.
- **Bullet 3 ("filing header date"):** the companyfacts data has no header fiscal-year-end; "more annual reports carry it" gives the same answer for RBC without an extra request per company.
- **Bullet 4:** covered by rank 1 for flows, and by the balance-sheet rule above.
- **Yahoo-Yahoo pairs (59) are not touched** — out of this fetcher's reach.

### Found while checking

- **Balance sheets moved to quarterly overwrote 10-Q values.** The first version turned an annual-report balance sheet at a dropped date into a quarterly one. Being the later filing, it replaced the 10-Q's value for the same date: 58 equity values in 49 companies, e.g. a reverse-merger shell's equity statement (CTOR −358,722%, GNVR +13,918%). Fixed: such dates are dropped. Third run: 1 equity value changed (VXRT 2011, +36%), 0 total-assets values.

### Checked

- **The review's examples** — exactly as the review expects:

  | Company | Old annual rows | New |
  |---|---|---|
  | RGLD | Jun-2020, Jun-2021, **Dec-2021 0.654**, Dec-2022 | Jun-2020, Jun-2021, Dec-2022 |
  | LHX | Jun-2018, Jun-2019, **Dec-2019 12.856**, Dec-2020 | Jun-2018, Jun-2019, Dec-2020 |
  | RBC | Mar + **Apr** 2021, Mar + **Apr** 2022 | Mar-2021, Mar-2022 |
  | MIR | Jun + **Dec** 2018-21 | Jun 2018-21 |
  | ZWS | Mar-2019, **Dec-2019**, Mar-2020, **Dec-2020**, Dec-2021 | Mar-2019, Mar-2020, Dec-2021 |

- **The review's check** (annual pairs < 300 days), on the tested companies (SEC rows as they would be written + stored Yahoo rows): **834 pairs / 279 companies → 32 / 29**. Left: 19 Yahoo-Yahoo; 4 SEC beside a Yahoo row with no revenue or net income; 9 SEC-SEC (micro-caps whose balance-sheet-only years sit in two fiscal-year-end months).
  - The whole database will not reach 0: its 59 Yahoo-Yahoo pairs stay.
- **Rows** (new vs old code): 618 annual rows dropped in 276 companies (154 with revenue, 294 with net income); 0 annual rows added. Listed companies ≥ $2B: 60 rows in 44 companies (ADM, BBY, GPN, LDOS, ALKS, GS, MS, OSK, TTWO, NOW, WDAY …: fiscal-year changes, mostly balance-sheet-only rows). 27 SEC years dropped as near a Yahoo year.
- **Quarterly:** 99 new quarterly rows and ~100 empty balance-sheet cells filled per column (total assets 99, equity 102). These are 10-Q balance sheets that sat in the dropped annual row at that date. 1 value changed (above).
- **Other columns on shared rows:** only balance-sheet NULL → value on quarterly rows (above), `filed_date` and `is_complete` following them.
- **Control sample** (187 companies): no change from this round.
- **`revenue_growth_trend`** (`metrics.robust_trend`, old = matches `analysis.db`), listed ≥ $2B, 14 companies whose annual revenue series change:
  - ZWS 19.8% → 13.6% (the recast Decembers 0.71 / 0.56B gone; the series now runs Mar-2019 2.05B, Mar-2020 2.07B → Dec-2021 0.91B — the separation seam, see Left open).
  - RBC 18.7% → 20.2%, RGLD 9.2% → 10.6%.
  - The other 11 (LHX, ADM, GPN, LDOS, BBY …): no change — the dropped row was outside the 6-row window or had no revenue.
- **Type check:** 0 errors in `edgar_fetcher.py` and `scripts/refetch_edgar_year_overlaps.py`.

### Left open

- **Reverse mergers** (two companies' histories under one CIK): the history guard keeps the stored rows for 5 of the tested companies, because one year per 12 months would lose 2+ calendar years — TLRY (Tilray December years beside Aphria's May years), REPX (Tengasco / Riley Permian), CHRN, BTCY, MODD. Their overlaps stay. SKY (Skyline / Champion) loses its FY Mar-2017 revenue (0.861B) to Skyline's May-2017 shell year — logged by the new lost-revenue warning. A rule for "which company is the accounting acquirer" is a separate piece of work.
- **Gaps instead of overlaps:** a dropped year leaves an 18-21-month step (Royal Gold Jun-2021 → Dec-2022; Zurn Mar-2020 → Dec-2021). The trend fit uses real dates, so the step is weighted correctly. Year-over-year changes across it span more than a year.
- **Zurn's separation seam** (whole Rexnord to Mar-2020, water only from Dec-2021): the restated-after-separation case parked in Round 28.
- **Yahoo-Yahoo pairs** (59, mostly micro-caps with empty rows): untouched.
- **The review's side note** (first-year outlier rule in `*_growth_trend`, Alphabet / Sunoco): **deferred**. The rule already has a floor (3% in log mode, 10% level), and the review itself calls it a tuning note, not a defect.

## Round 33 — the re-fetch (2026-12-14)

**Status: Done.** `scripts/refetch_edgar_year_overlaps.py`, run by the user 17:03-17:12; backup `backups/data_system_fixes/2026-12-14_17-03-11_refetch_edgar_year_overlaps` (`financials.db`, `symbols.db`).

### The run

- **Dry run, then the real run:** 550 targets → SEC data for 470, none for 80, 0 failed; 1 dropped as another currency (RTCJF, CNY vs USD — the existing rule); 6 kept as stored by the history guard (BTCY, CHRN, MODD, REPX, TLRY — the reverse mergers of Round 32; CLBK, kept since 2026-11-11).
- **Log, same as the test:** 27 SEC years dropped next to a Yahoo year; lost-revenue warnings for MAMA (2), SKY (1), VGTK (1).

### Checked (live vs the backup)

- **§33 check:** HRI FY2018-20 revenue **1.977 / 1.999 / 1.781B**.
- **§34 examples:** one row per 12 months — RGLD Jun-2020, Jun-2021, Dec-2022; LHX Jun-2018, Jun-2019, Dec-2020; RBC Mar-2021, Mar-2022; MIR Jun 2019-21.
- **§34 check, whole database:** 1,082 pairs → **314**.

  | Pair | Before | After |
  |---|---|---|
  | SEC-SEC | 823 (294 companies) | 205 (59) |
  | SEC-Yahoo | 200 | 50 |
  | Yahoo-Yahoo | 59 | 59 |

  The 255 left with an SEC row:
  - **202 pairs in 51 companies: the SEC returns no data for them now** (49 not in the SEC's ticker list any more, plus GORO, CBAT). Nothing was re-read, so their stored rows are as before.
  - 41 pairs in the 6 guarded companies.
  - 12 pairs in 12 micro-caps (AENT, AERT, FLUX, HODO, HOST, PULM, RDZN, SVRN, TGLS, TONX, ZCAR, ZCARW) — the residual the test found.
- **Rows (`source = 'edgar'`):** annual 546 removed, 1 added; quarterly 35 removed (32 RTCJF's currency drop), 106 added.
- **Values on shared rows:**
  - revenue: 37 filled, 0 lost, 1 changed;
  - net income: 6 changed;
  - total assets: 99 filled; equity: 102 filled, 1 changed (VXRT 2011, as in the test);
  - operating cash flow, diluted EPS: no change.
- **The changed values:**
  - BBY FY2011 revenue 49.75 → 44.43B: the test showed the old code gives the same on today's facts (a 2013 8-K recast, latest filed wins) — not this change.
  - ALKS, CYRX, KD, LIVN, MYGN net income: < 0.5% (rounded vs unrounded figures of the same year).
  - **SPHR FY June-2021 net income −148.2M → −395.6M:** −395.6M is the value of its FY2021 10-K as filed (2021-08-23); −148.2M looks like a later recast after the MSG Entertainment spin-off. Not traced further.
- **Non-SEC rows:** untouched (78,228 before and after).

### Left open

- **The 51 companies without SEC data now** keep their overlapping stored rows (202 pairs). A one-off cleanup could apply the same rule to the stored rows without a re-fetch. Whether these companies are still in the analysis universe was not checked.

## Round 34 — the analysis run after the re-fetch (2026-12-14)

The user's full analysis run, 17:19-17:37 (35,511 symbols; indices rebuilt, 708,769 rows; peak RAM 8.7 GB).

### Checked

- **`revenue_growth_trend`, stored = the test's prediction, exactly:**

  | Company | Before | Test | Stored now |
  |---|---|---|---|
  | ZWS | 19.8% | 13.6% | 13.6% |
  | RBC | 18.7% | 20.2% | 20.2% |
  | RGLD | 9.2% | 10.6% | 10.6% |
  | HRI | 18.7% | 19.4% | 19.4% |
  | LHX, ADM, GPN, BBY, LDOS, SKY | — | unchanged | unchanged |

  ("Before" = the stored run of 2026-12-14 00:11.)
- **Unchanged as expected:** CXT (5.3%, the Crane guard), MIR (9.6%), TLRY (12.0%, guarded).

### Not done

- **No score diff against the previous run:** there is no copy of `analysis.db` from the 00:11 run (backups are taken before fetch runs only, and the newest is 2026-12-13 09:42, before that run's data). Overall-score changes therefore can't be attributed to this fix alone.

## Still open (all rounds)

- Reverse mergers: two companies under one SEC record (TLRY, REPX, CHRN, BTCY, MODD keep stored rows; SKY lost FY Mar-2017 revenue).
- 51 companies without SEC data now keep their overlapping stored rows (202 pairs) — possible one-off cleanup of stored rows.
- SPHR FY June-2021 net income changed to the as-filed −395.6M (Round 33) — not traced.
- Restated-after-separation years (Zurn's seam, HRI's pre-2016 Hertz years, Crane) — parked since Round 28.
- First-year outlier rule in `*_growth_trend` (Alphabet / Sunoco) — deferred tuning note.
