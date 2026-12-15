# Fix list for the data system — part 3

New items found after the second fix batch (rounds 21-30, report `docs/fix_list_for_data_system_done_2.md`), on the data of the 2026-12-13 run (prices 2026-12-11). Items §1-§32 are in `docs/fix_list_for_data_system.md`; numbering continues from there.

Each item is self-contained:
- **Made today** — how the data is built now, quoting the database's own reference file (`databases/<name>.md`, section named), so each fix reads as "change this step";
- what is wrong, with examples;
- **how to fix** it;
- a **check** — SQL to run directly against the named database file, run read-only before it was written in. Queries that span two files use `ATTACH`. Counts drift with every refresh; the examples are the stable test cases.

**Items:**
- **§33** — good early revenue years lost when a tag later turns into a sub-line (Herc 2018-20) — `financials.db`
- **§34** — a fiscal-year change leaves overlapping or doubled annual rows (Royal Gold, L3Harris, RBC Bearings, Mirion) — `financials.db`

## 33. Good early revenue years lost when a tag later turns into a sub-line — `financials.db`

Found 2026-12-14 (prices 2026-12-11). Also named in the data system's own report (round 29) as a known limit.

- **Made today** (`financials.md` → "Same-year revenue test"): "a revenue tag whose annual values differ from the company's stored Yahoo revenue by > 25% (median, over the years both have) is not used, for annual and quarterly rows; a later tag can fill its periods, else revenue stays NULL." And → "Revenue bridge fill": another tag fills a gap "only when the tag agrees within 25% with the kept revenue (or Yahoo's, for years) in the nearest period on **both** sides of the gap".
- **What:** the test judges a tag as a whole. When a company's later filings use the same tag for a sub-line, its early years — where the tag *was* the total — are dropped too, and nothing refills them.
  - **Herc Holdings (HRI, $5.1B):** FY2018-2020 revenue is now NULL, between FY2017 1.75B and FY2021 2.07B, with net income present (0.069 / 0.048 / 0.074B).
  - The same years were stored before (data of 2026-11-06): **1.977B, 1.999B, 1.781B**.
  - They were lost with the 2026-12-13 SEC re-read: the contract-revenue tag is a sub-line in recent filings, so the test drops it for every year, and the bridge can't refill (the tag no longer agrees with FY2021).
- **Impact:** a 3-year hole in the middle of the revenue history. Growth across the gap can't be computed, and per-share and margin history have holes.
- **How to fix:**
  1. **Judge the tag per year, not as a whole.** Apply the > 25% test only in the years where the tag is off against Yahoo (or, where Yahoo has no year, against the company's own neighbouring years). Keep the years where the tag was the total.
  2. **Or in the bridge:** allow the dropped tag to fill its own early years when it agrees within 25% with the kept revenue on the **older** side and runs into the gap without a break (no year-to-year jump > 3x). The newer side may disagree, because that is where the tag changed meaning.
  3. **Never drop a value that was stored before without a replacement:** compare with the previous stored value of the same period, and keep it, marked, when the new read would leave it NULL.
  - **Needs an EDGAR re-run** for companies with an SEC year that has net income but no revenue between revenue years.
- **Side note, a different pattern:** HRI's FY2008-2015 SEC revenue (7.1-11.1B, assets ~16-24B) is the whole of the former Hertz Global Holdings, before the 2016 separation. FY2016 on is equipment rental alone (1.5-2B). It is the restated-after-separation case parked in round 28 (Exelon).
- **Check:**
  ```sql
  -- in financials.db: expect FY2018-2020 revenue ~1.98 / 2.00 / 1.78 (bn) once fixed
  SELECT substr(period_end, 1, 4) AS yr, source, round(total_revenue / 1e9, 2) AS revenue_bn,
         round(net_income / 1e9, 3) AS net_income_bn, round(total_assets / 1e9, 1) AS assets_bn
  FROM financials WHERE symbol = 'HRI' AND freq = 'annual' AND period_end BETWEEN '2016' AND '2023'
  ORDER BY period_end;
  ```
  Run read-only 2026-12-14: FY2018-2020 revenue NULL, net income 0.069 / 0.048 / 0.074.

## 34. A fiscal-year change leaves overlapping or doubled annual rows — `financials.db`

Found 2026-12-14 (prices 2026-12-11).

- **Made today** (`financials.md` → "`freq`"): "~1 year = annual in two tiers: **Regular:** from an annual report (10-K / 20-F / 40-F), ending in the company's fiscal-year-end month. **Fill-in:** from another non-quarterly filing in that month …, or from an annual report at another month-end (a year-end change, e.g. Goldman Sachs Nov → Dec 2008). Kept only when ≥ 300 days from every accepted year." And: "A balance-sheet date is annual when it is a fiscal-year end."
- **What:** the ≥ 300-day rule protects only fill-in years. When a company moves its fiscal-year end, the reports before and after the move are both "regular", so two annual rows sit months apart. Three kinds:
  - **A 12-month figure laid over the old fiscal year.** Royal Gold moved from June to December in 2021. Its 10-KT covers the **6 months** July-December 2021 (revenue **$343.0M**, SEC filing 0001104659-22-024443). The data holds FY June-2021 0.616B **and** a 2021-12-31 row of **0.654B** — a full calendar 2021, overlapping six months of the June year.
  - **A transition row that matches neither.** L3Harris's 10-KT covers the **27 weeks** to 2020-01-03 (revenue **$9,263M**, SEC filing 0000202058-20-000011). The data holds 2019-12-31 at **12.856B**, beside FY June-2019 6.801B and calendar 2020 18.194B.
  - **One year stored twice.** RBC Bearings: 2021-03-31 and 2021-04-30 both 0.609B; 2022-03-31 and 2022-04-30 both 0.943B (the April rows without net income).
  - **Near-empty rows at the old year end.** Mirion: a December row beside each June fiscal year 2019-21, with no revenue and only a net income (−0.0 / −0.045 / −0.158B).
  - Rexnord / Zurn (ZWS, March → December 2020, 9-month 10-KT) has the same pattern, mixed with a later segment recast.
- **Scale:** 361 companies, 1,082 pairs of annual rows less than 300 days apart; listed companies ≥ $2B: 45 companies, 76 pairs (2026-12-14).
- **Impact:** anything that treats each annual row as one fiscal year counts a year twice or counts an overlap: growth trends get an extra point (the data's own `revenue_growth_trend` for RBC, RGLD, MIR and ZWS includes these rows), year counts and year-over-year changes are wrong.
- **How to fix:**
  1. **Read each fact's start and end date and form.** A period from a 10-KT whose duration is not ~1 year (Royal Gold 6 months, L3Harris 27 weeks, Rexnord 9 months) is a transition period: don't store it as `annual`.
  2. **Apply the ≥ 300-day rule to regular years too.** At a fiscal-year change keep one row per 12 months: the fiscal years on the old calendar up to the change, then the new calendar. A 12-month recast that overlaps an accepted year (Royal Gold calendar 2021) is dropped.
  3. **Same figures under two dates** (RBC March and April): keep the row whose date matches the fiscal-year end in the company's own filing header, drop the other.
  4. **A balance-sheet-only or net-income-only date** next to a full fiscal year (Mirion's Decembers): not an annual row.
  - **Needs an EDGAR re-run** for the companies the check lists.
- **Side note — the first-year rule in `*_growth_trend`** (`analysis.md` → "`<x>_growth_trend`": "A first year that is an outlier (> 4 × the robust spread) is dropped once"): the threshold scales with the series' own spread, so on a very smooth series it drops a real year (Alphabet: FY2020 dropped, revenue trend 11.5% where FY2020-25 gives ~13.9%), while a real trough on a noisier series stays (Sunoco FY2020 kept, 11.1% vs ~6.7% without it). Small; a floor on the threshold (e.g. also require the first year to be > 15% off the line) would separate the two. Not a defect, a tuning note.
- **Check:**
  ```sql
  -- in financials.db: annual rows of one company less than 300 days apart (expect 0 once fixed)
  SELECT count(DISTINCT x.symbol) AS companies, count(*) AS pairs
  FROM financials x JOIN financials y
    ON y.symbol = x.symbol AND x.freq = 'annual' AND y.freq = 'annual'
   AND y.period_end > x.period_end AND julianday(y.period_end) - julianday(x.period_end) < 300;
  -- the examples (expect one row per 12 months; no RGLD 2021-12-31 at 0.654, no RBC April rows,
  -- no MIR December rows)
  SELECT symbol, period_end, source, round(total_revenue / 1e9, 3) AS revenue_bn,
         round(net_income / 1e9, 3) AS net_income_bn
  FROM financials WHERE freq = 'annual' AND (
       (symbol = 'RGLD' AND period_end BETWEEN '2020-06' AND '2022-12-31')
    OR (symbol = 'LHX'  AND period_end BETWEEN '2018-06' AND '2020-12-31')
    OR (symbol = 'RBC'  AND period_end BETWEEN '2021-01' AND '2022-12-31')
    OR (symbol = 'MIR'  AND period_end BETWEEN '2019-06' AND '2021-12-31'))
  ORDER BY symbol, period_end;
  ```
  Run read-only 2026-12-14: 361 companies / 1,082 pairs; the examples as listed above.

## Known gaps / limitations

- Counts are from one snapshot; they drift with each refresh.
- SEC transition-period figures (Royal Gold, L3Harris, Rexnord) were checked against the 10-KT filings named; what the 2021-12-31 / 2019-12-31 12-month values are exactly (recast or pro forma) was not traced.
- The Alphabet / Sunoco figures without the first-year rule are this project's own fit, not the data's.
