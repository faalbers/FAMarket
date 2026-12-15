# Fix list for the data system — part 4

New items found after the third fix batch (report `docs/fix_list_for_data_system_done_3.md`), on the data of the 2026-12-14 run (prices 2026-12-11). Items §1-§32 are in `docs/fix_list_for_data_system.md`, §33-§34 in `docs/fix_list_for_data_system_3.md`; numbering continues from there.

Each item is self-contained:
- **Made today** — how the data is built now, quoting the database's own reference file (`databases/<name>.md`, section named), so each fix reads as "change this step";
- what is wrong, with examples;
- **how to fix** it;
- a **check** — SQL to run directly against the named database file, run read-only before it was written in. Counts drift with every refresh; the examples are the stable test cases.

**Items:**
- **§35** — the holdings test throws out theme funds that span neighbouring industries (XRT for retailers, IYT / XTN for transport, REZ for residential REITs) — `analysis.db`

## 35. The holdings test throws out theme funds that span neighbouring industries — `analysis.db`

Found 2026-12-14 (prices 2026-12-11).

- **Made today** (`analysis.md` → "Table `industry_benchmark`", the rule): "**Holdings test** (since 2026-12-06, fix list §31): an ETF qualifies for an industry only when ≥ 30% of its classified top-10 holdings weight (`quotes.db` `fund_holdings`) is in that industry's companies." And: "**Pick:** highest correlation among qualified ETFs; it needs 0.70+, else the sector SPDR."
- **What:** a fund built for a group of neighbouring industries — retail, transport, leisure, home building — never has 30% of its top 10 in any one of them, so it qualifies nowhere and the industry falls back to the broad sector SPDR, although the fund follows the industry far better:

  | Industry | Theme ETF | its top-10 weight in the sector / in the industry | corr theme vs SPDR (3 years) | now |
  |---|---|---|---|---|
  | Specialty Retail | XRT | 70% / 20% | 0.83 vs 0.61 | XLY |
  | Apparel Retail | XRT | 70% / 20% | 0.85 vs 0.65 | XLY |
  | Department Stores | XRT | 70% / 12% | 0.73 vs 0.46 | XLY |
  | Integrated Freight & Logistics | IYT | 81% / 18% | 0.83 vs 0.62 | XLI |
  | Trucking | XTN | 90% / 13% | 0.86 vs 0.63 | XLI |
  | Furnishings, Fixtures & Appliances | XHB | 60% / 11% | 0.82 vs 0.67 | XLY |
  | Lodging | PEJ | 66% / 14% | 0.71 vs 0.64 | XLY |
  | REIT - Residential | REZ | 100% / 28% | 0.90 vs 0.82 | XLRE |

  (Correlations: daily returns against the same yardstick as the table's own — equal-weighted 10 largest listed members — over the 3 years to 2026-12-11.)
- **Scale:** 8 industries, ~70 listed companies ≥ $2B whose `rs_vs_industry_*` compares them with the whole sector instead of their own kind of company.
- **Not part of this item** (the current behaviour is right for them): funds under the $50M asset floor (an office-REIT fund of $4M), funds whose holdings are mostly foreign and can't be classified, funds below 0.70.
- **How to fix — a second tier, used only when no ETF passes the holdings test:**
  1. An ETF qualifies as a **theme** fund for an industry when ≥ 60% of its classified top-10 weight is in the industry's **sector** and ≥ 10% in the **industry** itself.
  2. It must correlate 0.70+ with the yardstick **and** 0.05+ above the sector SPDR (the old guard, for this tier only).
  3. Pick the highest correlation among them; mark it `fit = 'theme'` so readers can tell it from a holdings-tested industry fund.
  - **Tested on the §31 bad picks — all still rejected:** XSW for Advertising Agencies (0% in the sector), IPAY for Specialty Business Services (9%), IBUY for Real Estate Services (0%), AIRR for Engineering & Construction (0% in the industry), FXD for Apparel Manufacturing (0% in the industry).
  - **What the thresholds leave out, on purpose:** PEJ for Entertainment (11% in the sector) and Resorts & Casinos (0% in the industry), KIE for Specialty Insurance (0%), GRID for Electrical Equipment (9%), XME for Aluminum (8%), MOO for Agricultural Inputs (12% in the sector) — too loose a match to call the industry's own benchmark.
- **Amendment 2026-12-14 — answers to the data system's questions after its read-only test build** (it found 11 extra switches, four of them through broad equal-weight / AlphaDEX sector funds):
  1. **Rule: B — add a guard against style versions of a whole sector.** In the theme tier only, leave out a fund whose name contains **"Equal Weight"**, **"AlphaDEX"**, **"Dividend"** or **"Yield"**.
     - Why a name rule: structure doesn't separate them. RSPD's top 10 (1.1x max/min weight, 7 industries, largest 30%) looks like XRT's (1.3x, 7, 20%).
     - Why these funds pass now: a market-cap sector fund moves like the SPDR, so the 0.05 margin already stops it. An equal-weight or factor-weighted one moves differently from an SPDR dominated by its largest stocks, so it clears the margin without being about the industry.
     - Checked against 8 broad funds (RSPD, RSPC, RSPS, RSPN, RSPM, FXD, FXZ, FXR): all caught. And 11 theme funds (XRT, IYT, XTN, XHB, REZ, PEJ, GRID, SILJ, SNSR; KBWY, RIET): the first 9 kept.
     - KBWY ("Premium Yield Equity REIT") and RIET ("High Dividend Yield") are high-yield REIT baskets: a style, not the industry. Out of the theme tier on purpose.
     - Tier 1 (the holdings test) is untouched: FXG for Packaged Foods and FXO for Insurance - Diversified stay as they are.
  2. **Department Stores:** leave it on XLY; keep the 0.70 floor. Our 0.73 came from a different member basket.
  3. **Lodging:** with the guard RSPD drops out and PEJ (0.721, above XLY 0.637 + 0.05) should be the pick.
  4. **GRID 9% vs 21.5%:** ours was over the classified weight, but we classified only by ticker, with no name matching of foreign listings (ABB, Schneider). Yours is the right figure. Keep GRID for Electrical Equipment & Parts (0.877 vs XLI 0.771).
  5. **The other extras:** keep XHB for Home Improvement Retail, SILJ for Other Precious Metals & Mining, SNSR for Scientific & Technical Instruments, and GRID. Drop the KBWY ×2 and RIET picks (guard in 1). Entertainment, Aluminum, Leisure and Footwear go wherever the guarded rule lands; we expect mostly their sector SPDR.
- **Check:**
  ```sql
  -- in analysis.db: the 8 industries (expect the theme ETF, fit 'theme', once fixed);
  -- the §31 bad picks (expect no change: sector SPDR, or PKB for Engineering & Construction)
  SELECT industry, benchmark, fit, round(benchmark_corr, 2) AS corr, spdr, round(spdr_corr, 2) AS spdr_corr
  FROM industry_benchmark
  WHERE industry IN ('Specialty Retail', 'Apparel Retail', 'Department Stores', 'Lodging',
                     'Furnishings, Fixtures & Appliances', 'Integrated Freight & Logistics', 'Trucking',
                     'REIT - Residential',
                     'Advertising Agencies', 'Specialty Business Services', 'Real Estate Services',
                     'Engineering & Construction', 'Apparel Manufacturing')
  ORDER BY industry;
  ```
  Run read-only 2026-12-14: all 8 on their sector SPDR (`fit = 'sector'`); the bad picks on XLC / XLI / XLRE / XLY, Engineering & Construction on PKB.

## Known gaps / limitations

- Holdings shares were computed from `quotes.db` `fund_holdings` (top 10 only) joined to `analysis.db` sectors and industries; correlations come from this project's own run of the same yardstick method, so they may differ from the table's by a few hundredths.
- The 60% / 10% thresholds were set on these 13 test cases; a wider sweep over all candidate ETFs was not done.
