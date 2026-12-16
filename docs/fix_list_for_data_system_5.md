# Fix list for the data system — part 5

New items found after the fourth fix batch (report `docs/fix_list_for_data_system_done_4.md`), on the data of the 2026-12-14 run (prices 2026-12-11). Items §1-§32 are in `docs/fix_list_for_data_system.md`, §33-§34 in `_3.md`, §35 in `_4.md`; numbering continues from there.

Each item is self-contained:
- **Made today** — how the data is built now, quoting the database's own reference file (`databases/<name>.md`, section named), so each fix reads as "change this step";
- what is wrong, with examples;
- **how to fix** it;
- a **check** — SQL to run directly against the named database file, run read-only before it was written in. Counts drift with every refresh; the examples are the stable test cases.

**Items:**
- **§36** — a reverse split and a spin-off on the same day are stored as one factor of one kind, so the real split is lost (Honeywell 2026, ITT 2011, DuPont 2019) — `ohlcv.db`, `financials.db`

## 36. A reverse split and a spin-off on one day are stored as one factor of one kind — `ohlcv.db`, `financials.db`

Found 2026-12-15 (prices 2026-12-11).

- **Made today** (`ohlcv.md` → "Table `split_events`"): "**`kind`** — `split` (the share count moved …) or `spinoff` (a price factor only)"; "**`sec_shares`** — SEC share counts filed within 200 days before and after the event: moved by about the ratio → `split`, about flat → `spinoff`; **`default`** — neither: a stock-dividend-shaped ratio … → `split`, else `spinoff`." And under "Known misses": "an event that is a reverse split and a spin-off on one day keeps one kind for the combined factor (DuPont 2019-06-03 0.4725 = 1-for-3 + Corteva)."
- **What:** Yahoo books the two steps as one price factor. One kind for the whole factor is wrong either way: as `spinoff` the reverse split is lost; as `split` the share count is restated by the wrong amount.
  - **Honeywell (HON, 2026-06-29), factor 0.9535 → `spinoff` (`default`, no SEC evidence).**
    - Honeywell spun off Honeywell Aerospace (1 HONA per 2 HON, record date 2026-06-15) and did a **1-for-2 reverse split** right after. Its 10-Q: 633,653,119 shares at 2026-03-31; 316,940,010 at 2026-06-30. The factor is 0.5 × 1.907 (the spin-off's price factor).
    - **No SEC evidence was found** because Honeywell's recent quarters are Yahoo rows (no SEC rows to compare), although Yahoo's own counts show the move: quarterly diluted shares 640.9M (2025-06, not restated) → 319.4M (2025-09 on, restated).
    - **Result in the data:** annual diluted shares 730 / 711 / 700M (SEC, 2019-21) beside 342 / 334 / 328 / 321M (Yahoo, 2022-25). Any share-count series built from `split_events` (`kind = 'split'`) reads a 50% buyback, about −14% a year; the real change is about −2% a year.
  - **ITT (2011-11-01), factor 3.016 → `spinoff` (`default`)**, with `shares_move` = **0.500**: ITT split off Exelis and Xylem and did a 1-for-2 reverse split the same day. The SEC counts show it, but the rule only tests "about the ratio or about flat".
  - **DuPont (2019-06-03), factor 0.4725 → `split` (`ratio`)**, with `shares_move` = **0.333**: a 1-for-3 reverse split plus the Corteva spin-off. Restating by 0.4725 instead of 1/3 leaves older counts ~42% off.
- **Impact:** share counts and per-share values across these dates are on two bases: false buybacks (Honeywell), wrong per-share growth, wrong EPS on today's basis. The Yahoo split restatement (it uses real splits only) also misses Honeywell's 2025-06 quarter, still on the old basis.
- **How to fix:**
  1. **Store the share-count part separately:** a new column, e.g. `split_ratio` — the part of the factor that moved the share count. Pure split: = `ratio`. Pure spin-off: 1. Combined: the split part (Honeywell 0.5, ITT 0.5, DuPont 1/3). Readers restate share counts with `split_ratio`; `ratio` stays as Yahoo sent it.
  2. **Detect a combined event:** when the share count moves by a **standard** ratio (1/n, n, 3:2 …, within ~5%) that is far from the factor (> 20% off), store that standard ratio as `split_ratio` and mark the row (e.g. `kind = 'split+spinoff'`).
  3. **Use Yahoo's own counts as evidence** when there are no SEC rows around the date (Honeywell): the company's Yahoo quarterly diluted or ordinary counts before vs after, or the quote's `sharesOutstanding` before vs after.
  4. **Then** let the Yahoo split restatement treat `split_ratio` as a real split, so Honeywell's 2025-06 quarter (640.9M) and its SEC years (700-730M) are put on today's basis.
  - **This is a rule change for every symbol, not a fix for three stocks:** steps 1-4 belong in the step that writes `split_events` on every fetch, so future combined events are caught as they happen. Honeywell, ITT and DuPont are the test cases.
  - For the stored history no re-fetch is needed: the evidence is in the stored rows; rebuild `split_events` once and rerun the restatement.
- **Amendment 2026-12-15 — answers to the data system's three design points** (its plan: a `split_ratio` column, kind `split+spinoff`, every reader through `load_real()`, one rebuild, no re-fetch — agreed):
  1. **The tighter SEC rule: agreed.** The split part must be a reverse split (1-for-n), and the leftover spin-off factor must be between 1.1 and 10.
     - Expected leftovers: Honeywell 1.91, ITT 6.03, DuPont 1.42, Leidos 1.62, Motorola 1.73, Hilton 1.46 — all inside.
     - **Please also list the events whose leftover is between 1.02 and 1.1** (not stored as combined, just listed): a reverse split with a *small* spin-off would fall under the floor. Honeywell's own Solstice spin-off factor was 1.061. We judge those by eye and decide whether to lower the floor.
  2. **Honeywell's evidence: neither the sticky Yahoo-jump rule nor a hand override as the main route.** Use the **SEC cover-page share count** instead — `dei:EntityCommonStockSharesOutstanding`, given in the SEC company facts for every 10-Q / 10-K.
     - Honeywell: 633,653,119 on the Q1 2026 10-Q cover, 316,940,010 on the Q2 2026 10-Q cover — a clean 0.5 across the 2026-06-29 event.
     - It is SEC evidence, present for every SEC filer even where the statement rows are Yahoo's. It doesn't disappear once the restatement has run, so no marking has to be kept across fetches. And it catches future cases.
     - Please confirm the field is in what the SEC fetch reads. If it isn't, fetching it is preferred over the Yahoo-jump rule.
     - **Keep a hand override only as a fallback** for non-SEC filers, documented like the KRE override.
     - The Yahoo-jump rule: drop it. Keeping a result alive across fetches because its own evidence was removed is state that can go stale.
  3. **SEC rows stay as first filed: agreed — our check was wrong.** Stored SEC rows keep their first-filed basis by design, and the readers restate them. The corrected expectations are in the check below.
- **Check:**
  ```sql
  -- in ohlcv.db: the three examples (expect a split part of 0.5 / 0.5 / 0.333 once fixed)
  SELECT symbol, date, round(ratio, 4) AS ratio, kind, basis, round(shares_move, 3) AS shares_move
  FROM split_events
  WHERE (symbol = 'HON' AND date = '2026-06-29') OR (symbol = 'ITT' AND date = '2011-11-01')
     OR (symbol = 'DD' AND date = '2019-06-03')
  ORDER BY date;
  -- in financials.db: Honeywell's diluted shares. Corrected per amendment point 3: once fixed,
  -- expect the 2025-06 quarter (Yahoo) at ~320M; the SEC years 2019-21 stay as filed (~700M) -
  -- the readers put them on today's basis with split_ratio
  SELECT freq, substr(period_end, 1, 7) AS period, source, round(diluted_average_shares / 1e6, 1) AS diluted_m
  FROM financials WHERE symbol = 'HON' AND period_end >= '2019'
    AND ((freq = 'annual') OR (freq = 'quarterly' AND period_end >= '2025-06'))
  ORDER BY freq, period_end;
  ```
  Run read-only 2026-12-15: ITT 3.0157 `spinoff` (`default`, shares_move 0.5); DD 0.4725 `split` (`ratio`, 0.333); HON 0.9535 `spinoff` (`default`, NULL). Honeywell annual 730.3 / 711.2 / 700.4 (SEC 2019-21) then 341.6 → 321.4 (Yahoo 2022-25); quarterly 640.9 (2025-06) then 319.2-319.4.

## Known gaps / limitations

- Honeywell's share counts were checked against its 10-Q cover pages (2026-03-31 and 2026-06-30) and its spin-off announcement; ITT and DuPont rest on the stored `shares_move` and the companies' well-known 2011 / 2019 transactions, not re-read in filings.
- Only spin-offs with SEC `shares_move` far from 1 were scanned (11 events; the rest micro-caps); combined events with no evidence at all can't be found this way.
