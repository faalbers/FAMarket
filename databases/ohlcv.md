# ohlcv.db — daily price history, dividends and splits

Daily price bars for every traded symbol, up to 30 years back, with dividend and split events on the same rows.
This is the price source for every calculation in the other databases. Very large (~13 GB); always filter by `symbol` and/or `date` in queries.

Join key: `symbol` (see `symbols.md` for shared conventions).

## How it is retrieved

- Source: Yahoo Finance daily price history, requested with both unadjusted and adjusted closes plus dividend and split events.
- Window: a fixed 30 years back from the last completed trading session (e.g. AAPL: 1996-11-06 → 2026-11-06).
- Covered types: stock, etf, adr, preferred, closed_end_fund, mutual_fund, plus a short benchmark index list: `^GSPC` (S&P 500), `^IXIC`, `^DJI`, `^NDX`, `^RUT`, `^VIX`, `^TNX`, `^IRX`.
  - All other index symbols, warrants, units and SPACs have no price history here.
- **Each fetch fully replaces a symbol's rows** with what Yahoo returned. Yahoo re-adjusts its whole history after every split or dividend, so the stored series is always on one consistent adjustment basis.
  - Exception: if Yahoo returned less than half the bars already stored, the old rows are kept and the new ones merged in (see `fetch_status` coverage flags in `symbols.md`).
- **Repair only when broken** (since 2026-11-12): if a symbol's `adj_close` comes back impossible (≤ 0, or above `close`), it is downloaded again with yfinance's price repair. The repaired series is kept only if it is clean, pays dividends on the same dates (amounts may be corrected: 100x unit mix-ups, a dividend on a split day) and has no fewer bars. Typical cause: a foreign-currency dividend applied to a USD price on OTC lines of Japanese companies. Repair is not run on healthy symbols — there it deleted real dividends (CRH, QQQ, DNP).
- **Only completed sessions are stored.** A bar is written only once that day's close has settled (close + 15 min, NYSE calendar). There are never intraday or partial bars.
- Only real trading days appear — no weekend/holiday rows, no gap filling.

## Table `ohlcv` — one row per (symbol, date)

- **`symbol`**, **`date`** (unique key).
- **`open`**, **`high`**, **`low`**, **`close`** — Yahoo's prices, **adjusted for splits but not for dividends**. Example: AAPL's close on 2020-08-28 is stored as 124.81, not the pre-4:1-split 499.
- **`adj_close`** — close adjusted for splits **and** dividends (total-return series). All return and indicator calculations in `analysis.db` use this.
- **`volume`** — shares traded, split-adjusted (scaled up for later splits). `close × volume` is the real dollar volume that day.
- **`dividends`** — cash dividend per share with its ex-date on this row; `0` on days without one. Split-adjusted like the prices.
- **`splits`** — split ratio on the ex-date (`4.0` = 4-for-1, `0.1` = 1-for-10 reverse); `0` on days without one. **Yahoo books spin-off price factors here too** (Becton Dickinson 1.272 on 2026-02-10, Corteva 6.665): the share count did not change. To restate share counts or per-share values, use `split_events.split_ratio` (kinds `split` and `split+spinoff`), not this column.

## Table `split_events` — every split row, marked real split or spin-off factor

Since 2026-12-05 (fix list §32). Written for each symbol on every fetch beside `price_flags` (`data_layer/split_events.py`); built once for the stored history by `scripts/build_split_events.py`.

- **`symbol`**, **`date`**, **`ratio`** (= the `splits` value).
- **`kind`** — `split` (the share count moved: splits, reverse splits, stock dividends, bonus issues), `spinoff` (a price factor only) or `split+spinoff` (since 2026-12-15, fix list §36: a reverse split and a spin-off on one day, booked by Yahoo as one factor).
- **`split_ratio`** (since 2026-12-15) — the part of `ratio` that moved the share count: `ratio` for a split, 1 for a spin-off, 1/n for a split + spin-off (Honeywell 2026-06-29: `ratio` 0.9535 = 0.5 × 1.907). **Restate share counts and per-share values with `split_ratio`**; `ratio` stays as Yahoo sent it.
- **`basis`** — what decided it:
  - **`ratio`** — a standard ratio (whole number, 1/n, 3:2, 5:4, 4:3, 5:2, 5:3, 6:5, 7:4 or an inverse), or any ratio below 0.8 (a spin-off lowers the earlier price, so its factor is above 1);
  - **`sec_shares`** — SEC statement share counts filed within 200 days before and after the event: moved by about the ratio → `split`, about flat → `spinoff`;
  - **`sec_cover`** — SEC cover-page counts (`financials.db` `sec_cover_shares`) dated within 200 days either side; used only for `split+spinoff`, and only when the statement counts are missing or undecided;
  - **`override`** — set by hand (`settings.SPLIT_EVENT_OVERRIDES`, `"SYMBOL YYYY-MM-DD": split_ratio`; a fallback for non-SEC filers, empty 2026-12-15);
  - **`default`** — neither: a stock-dividend-shaped ratio (1.01-1.25 in steps of 0.01, above that in steps of 0.1) → `split`, else `spinoff`.
- **`split+spinoff`** rule: for a non-standard factor, the share count moved by 1-for-n (within 5%) and `ratio` × n — the factor left for the spin-off — is 1.1 to 10. Statement counts first, cover counts when those are missing or undecided. 8 events (2026-12-15): Motorola 2011 (1/7), ITT 2011 (1/2), Leidos 2013 (1/4), Hilton 2017 (1/3), Two Harbors 2017 (1/2), DuPont 2019 (1/3), Enovis 2022 (1/3), Honeywell 2026 (1/2).
- **`shares_move`** — SEC statement count after ÷ before, when found; **`cover_move`** — the same from cover-page counts.
- **Index:** `idx_split_events_symbol` on (`symbol`, `date`).
- **Known misses:** a bank's second-step conversion exchange ratio with no SEC evidence reads as `spinoff` (Lake Shore 1.354); a split + spin-off with no SEC share counts at all (a non-SEC filer) stays `spinoff` or `split` unless set by hand; one whose split part isn't 1-for-n (a forward split with a spin-off) or whose spin-off factor is under 1.1 is not caught (none seen, 2026-12-15).

## Table `price_flags` — known defects, one row per flagged date or range

Written on every fetch from the stored rows (`data_layer/price_checks.py`); a clean re-fetch clears a symbol's old flags.

- **`symbol`**, **`check`**, **`start_date`**, **`end_date`**, **`detail`** (e.g. `x0.0002395, 1 bar(s)`, `12 bars`).
- **`check`** values:
  - **`bad_adj`** — `adj_close` ≤ 0 or above `close`; what repair could not fix (PTPIF).
  - **`bad_print`** — a ≥ 10x one-day move whose price comes back within 2x inside 5 bars; the range covers the bad bars (BHPLF 2026-10-15).
  - **`level_shift`** — a ≥ 10x move that stays: an unrecorded reverse split (QH 2026-04-27), an old and a new company stitched together (CHRD 2020-11-20), or a real collapse. Not corrected anywhere.
  - **`stale`** — 10+ bars in a row with an unchanged close and zero volume (no trade). Not checked for series with zero volume on ≥ 95% of bars (mutual funds).
  - **`gap`** — more than 31 days between two bars.
  - **`double_event`** — dividend + split on one day whose adjustment jumps > 2x (TDS 2005-05-16, 40x).
- Thresholds: `OHLCV_PRICE_BREAK_RATIO` (10), `OHLCV_STALE_RUN_DAYS` (10).
- **Index:** `idx_price_flags_symbol` on (`symbol`, `start_date`), created by every writer — per-symbol lookups don't scan the table.
- **How it is used:** the analysis drops `bad_print` and `stale` bars and uses `close` for `adj_close` on `bad_adj` symbols in its 2-year window; every flag in the window is listed in `analysis.price_issues` (see `analysis.md`).

## Things to know before analysing

- **Mutual funds are flat NAV series**: `open = high = low = close`, `volume = 0`. Range- and volume-based indicators mean nothing for them.
- **Price return vs total return**: use `close` for price return and `adj_close` for total return (dividends reinvested).
- **Historic valuation ratios**: because `close` is split-adjusted, multiplying an old `close` by a share count *as filed back then* gives a wrong market cap. Split-adjust old share counts first (multiply by every later `split_events.split_ratio`).
- **Dividend yield from history**: divide the trailing dividends by `close`, not `adj_close`.
- Delisted symbols keep whatever history Yahoo still serves; their last bar is old. `symbols.last_active_date` holds each symbol's newest bar date.
- Some Yahoo histories have gaps or bad prints; check `price_flags` before trusting a stretch of history. A one-day move of 10x or more is almost always a data break — but on penny stocks it can be a real collapse.
