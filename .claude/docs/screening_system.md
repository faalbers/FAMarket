# FAMarket Screening System — Claude Session Knowledge

Audience: **Claude Code** (not the user). Read when the user explicitly asks, or when a
skill that references this doc runs (e.g. `/make_filters`) — otherwise never auto-load at
session start. Reading it reloads the full working understanding of (a) every parameter the analysis phase creates, (b) the filter
system, and (c) how to author `.filt` files correctly. This doc is a compressed cache of
knowledge derived from the codebase + external research (2026-07-28, **refreshed
2026-08-13** for the bear/base/bull valuation work). The code remains
the source of truth — if this doc and the code disagree, the code wins; flag the drift.

Source files this doc summarizes (re-read them only when detail beyond this doc is needed):

| Topic | File |
|---|---|
| Param hints (name/category/unit/usage — canonical registry) | `config/param_hints.py` |
| Screen types + per-type metric applicability | `services/filter_registry.py` |
| Filter block model, operators, `.filt` persistence | `services/filter_engine.py` |
| Scoring rules → 0-100 goodness (the "Score" variant) | `analysis_layer/scoring_rules.py` |
| Filter build procedure, gotchas, calibration | `.claude/skills/make_filters/SKILL.md` |
| Worked `.filt` examples | `filters/*.filt` |

---

## 1. System context (minimum needed)

- `analysis.db` (table `analysis`) holds one row per symbol with ~291 columns: raw metrics,
  growth windows, peer-relative `_vs_sector`/`_vs_industry` columns, per-metric `_goodness`
  (0-100) columns, category `*_score`s, `rs_rank`, `rs_raw`, and a `screen_type` column.
- Filters run **in pandas over that one table** (`filter_engine.run_filter`): restrict rows
  to the filter's `selected_types` (via `screen_type`), then AND the blocks.
- All derived/filterable values are **precomputed and stored** in analysis.db — the filter
  engine only compares stored columns against literals or other columns; it never computes.

### Screen types (`analysis_layer/screen_type.py` keys, via sector/industry classification)

| Key | Label | Metric philosophy |
|---|---|---|
| `standard` | Common Stock — Standard | Full metric set (incl. ADRs) |
| `bank` | Bank / Financial | Debt is raw material → hide sales/EV/cash-flow multiples & debt/liquidity ratios; lead with ROE/ROA, P/B, book-value growth |
| `insurance` | Insurance | Same treatment as banks |
| `reit` | REIT | GAAP depreciation crushes earnings → hide P/E, margins, DCF; screen on P/B, leverage, revenue growth, dividends. Rides as `security_type='stock'` + Real Estate sector |
| `etf` | ETF | Only price/technicals, yield, RS rank |
| `cef` | Closed-End Fund | Same as ETF for now (premium/discount to NAV is planned) |
| `mutual_fund` | Mutual Fund | Flat daily NAV (O=H=L=C, vol=0) → no volume/ATR technicals; MAs, RSI, MACD, BB, yield still apply |
| `preferred` | Preferred Stock | Yield + div rate + technicals only (payment doesn't grow) |
| `minimal` | SPAC/Warrant/Unit/Index | Price + technicals only |

Registry groupings: `COMPANY` = {standard, bank, insurance, reit}; `FUNDS` = {etf, cef,
mutual_fund}; `ALL_TRADED` = all 9; `TRADED_NO_MF` = all but mutual_fund;
`DIVIDEND_PAYERS` = all but minimal; `FUND_DIV` = DIVIDEND_PAYERS minus preferred.

---

## 2. Unit conventions — CHECK BEFORE WRITING ANY THRESHOLD

The filter engine compares literals against **raw stored column values, no conversion**.
A wrong-scale threshold silently matches nothing (the historical `emerging_dominators`
zero-result bug). Look up `unit` in `config/param_hints.py` for every numeric block.

| `unit` | Meaning | Threshold form |
|---|---|---|
| `$` | raw dollars (market cap, price, statement items) | full magnitude: `1_000_000_000` for $1B — NEVER `1000` meaning millions |
| `%` | percent-number | `12.5` means 12.5% — NEVER `0.125` |
| `x` | ratio/multiple | `1.5`, `2.0` |
| `days` | day count | `90` |
| `yr` | year count | `5` |
| `""` | dimensionless: 0-100 scores/goodness, 1-99 rank (`rs_rank`), RSI 0-100, raw counts (`analyst_count`, `vol_20d_avg`), z-scores (`altman_z`, `beneish_m_score`), or text categories | column's natural scale |

---

## 3. Parameter reference (by category)

Format: `key` — essentials. Applicability = which screen types the Filter page offers it
for (from `filter_registry.BASES`); the stored column is simply NULL where not applicable.
Rule = default scoring-rule shape/anchor from `scoring_rules.DEFAULT_RULES` (drives the
`_goodness` "Score" variant and heatmap coloring).

### Price / Size
- `price` ($, ALL_TRADED) — adj close of last **completed** session, never intraday. Floor filter (`> 5`) drops penny stocks.
- `market_cap` ($, COMPANY) — price × shares. Band filters: micro <300M, small/mid 300M–10B, large >10B.

### Valuation (all: lower = cheaper; rule lower_better/peer unless noted)
- `pe` (x; standard/bank/insurance) — trailing P/E. **NULL on a loss** (since 2026-11-15; it used to be stored negative), so `pe < 25` no longer lets loss-makers in. Same for `forward_pe` (negative estimate), `pb` (negative equity), `p_fcf` (negative FCF), `ev_ebitda` (negative EBITDA).
- `forward_pe` (x; same types) — price / analyst next-12m EPS; below trailing P/E ⇒ expected growth.
- `peg` (x; same) — trailing P/E ÷ 3y EPS CAGR%. Rule: absolute anchor at **1.0** (Lynch: ≈1 fair, <1 growth at a discount). NULL when growth ≤ 0.
- `pb` (x; + REIT) — the core multiple for banks/insurers/REITs; <1 = below book, check why.
- `ps`, `p_fcf`, `ev_ebitda`, `ev_revenue` (x; **standard only**) — sales/cash/EV multiples; hidden for financials & REITs by design. EV/EBITDA rough bands: <8 cheap, >15 expensive (sector-dependent). P/FCF NULL when FCF < 0.
- **Peer medians (2026-11-15):** taken over listed stocks / ADRs with their own market cap only (`peer_universe` = 1; OTC rows are still compared against them), NULL below 5 members (no sector fallback). `debt_to_ebitda` and `interest_coverage` now have peer columns too.
- **Peer columns (2026-08-13):** `ps`, `pb`, `p_fcf` and `ev_revenue` now have `_vs_sector`/`_vs_industry` alongside the original 11 — P/S because it is the most sector-dependent multiple there is, P/B because it is the core multiple for banks/insurers/REITs. Non-positive values are masked before the peer median for every `positive_only` metric, so a negative P/E or negative-book-value P/B no longer reports as a deep discount (it reads NULL instead). `ev_revenue` keeps its negatives on purpose — those are negative ENTERPRISE VALUE (net cash above market cap), which is genuinely cheap rather than an artifact.
- `eps_ttm` ($; standard/bank/insurance) — raw earnings input; negative disables P/E, PEG, Graham, Lynch.

### Profitability (rule higher_better/peer; margins standard-only, returns incl. financials)
- `roe`, `roa` (%; standard/bank/insurance) — 15%+ sustained ROE = quality; banks: ROA ~1%+ solid. High ROE + high D/E = leverage not skill.
- `roic` (%; standard) — NOPAT / invested capital; >~10% (cost of capital) creates value. The cleanest quality metric.
- `wacc` (%; standard) — real weighted cost of capital: CAPM cost of equity blended with after-tax cost of debt. NULL unless beta AND debt/interest data are present and plausible (never guessed). **Also the DCF/DDM discount rate** since 2026-08-13 — a NULL here means those models fell back to plain CAPM cost of equity.
- `roic_vs_wacc` (pp; standard; absolute pivot 0) — the moat proxy: value created above the cost of capital. `roic_vs_wacc_5y` (pp) — same gap using the 5y median ROIC, so a one-good-year spread doesn't read as durable. `roic_trend_3y` (pp; standard) — 3y level change in ROIC itself (widening or narrowing capital efficiency; NOT a trend of the gap — historical WACC isn't stored).
- `gross_margin`, `operating_margin`, `fcf_margin` (%; standard), `net_margin` (%; + financials).
- `ocf_to_ni_3y`, `ocf_to_ni_5y` (%; standard; absolute pivot 100) — cash conversion: operating cash flow as a % of net income, averaged over profitable years only. Below 100 = earnings not backed by cash, the classic earnings-quality warning. Loss years and near-breakeven outliers are excluded from the average rather than allowed to distort it.
- `gross_margin_trend_3y`, `operating_margin_trend_3y` (pp change; standard; universe-ranked) — direction signals: widening = pricing power / efficiency; **N/A for pre-revenue or short-history names** (gotcha §7).
- DuPont trio (standard/bank/insurance): `asset_turnover` (x, revenue/assets — efficiency), `equity_multiplier` (x, assets/equity — 1.0 = no debt, high = leverage-inflated ROE), `roe_roa_gap` (pp — how much ROE is debt-driven; small positive = real ROE, large = leverage, negative = losses amplified).

### Balance Sheet (mostly standard-only; leverage also REIT)
- `debt_to_equity` (x; standard/reit) — <0.5 conservative, 1-2 typical, >2 leveraged; REITs high by design. NULL when equity ≤ 0 (so are `roe`, `equity_multiplier`).
- `debt_to_ebitda` (x; standard/reit) — lender yardstick: <2 comfortable, 2-4 manageable, >4-5 strained. NULL when EBITDA ≤ 0.
- `ebitda_negative` (0/1; standard/reit) — 1 = EBITDA ≤ 0. **A `debt_to_ebitda … OR is null` block must be paired with `ebitda_negative = 0 OR is null`**, or loss-makers pass as debt-free.
- `piotroski_f` (0-9; standard) — the real Piotroski F-score (2000): profitability, cash flow, leverage, liquidity, dilution, margin, turnover, this year vs last. 8-9 strong, 0-2 weak; pair with a cheapness filter (that's how Piotroski used it). NULL for most banks / insurers.
- `health_check` (text ok/warn/fail; companies) + `health_reason` — danger gate by `company_type` (ordinary / utility / telecom / bank / insurer / reit / mortgage_reit / broker / shell). Ordinary: fail = operating loss or interest cover < 1.5x; warn = debt/EBITDA or cover outside its industry's line (steady / normal / swinging by margin steadiness). **Use `health_check is none of fail` in long-term screens** (a NULL = can't judge, so pick "is none of" semantics with care: NULL fails `is none of` — add an `is null` OR child to keep unjudged names). ~22% of ordinary companies ≥ $2B fail, mostly operating losses.
- `op_margin_std` (pp; companies) — operating-margin steadiness over 5-10 years, lower = steadier. `margin_peak` (0/1; standard) — margin far above its own positive normal (cyclical peak; profits that may not last — few names, e.g. MU, NEM). `margin_vs_normal` (pp).
- `economic_return_3y` (%; mortgage REITs) — book value per share change + dividends over ~3 years: the real return of an mREIT; < 0 = the dividend ate book value.
- `interest_coverage` (x; standard/reit) — EBIT/interest: >5 comfortable, <2 danger (absolute zone matters more than peers).
- `current_ratio` (x; standard) — sweet spot 1.5-3; **calibrated floor for broad screens: 1.1** (retail/e-commerce run structurally below textbook 1.2 — that's model strength, not risk).
- `quick_ratio` (x; standard) — sweet spot 1.0-2.0. `cash_ratio` (x; standard) — sweet spot 0.2-0.75; 0.2-0.5 is normal, use to find fortress balance sheets.
- `altman_z` (unitless; standard) — bankruptcy risk: >3 safe, 1.8-3 grey, <1.8 distress (absolute). Designed for manufacturers; **N/A for asset-light tech/software** (gotcha §7).
- `beneish_m_score` (unitless; standard) — earnings-manipulation likelihood; **lower/more negative = cleaner** (opposite direction to Altman). Healthy ≈ -2 to -3; > **-1.78** flags likely manipulator. Treat a flag as "look closer" — fast legit growers drift upward. Research: unreliable for financial & healthcare sectors (registry already limits to standard).
- `quick_health_score` (0-7 count; standard, Common-Stock-Standard/ADR only, NaN otherwise) — 7 YoY pass/fail checks (revenue up, COGS not outgrowing revenue, gross profit up, assets > liabilities, liabilities not outgrowing assets, cash ratio ≥ 0.2, OCF trending up). Filter `>= 5` or `>= 6`, not `= 7`. Missing input = fail for that check; banks/BDCs with no COGS/gross-profit concept get whole-score NaN.

### Growth
Four growth **bases** — `revenue` (types: +REIT), `eps`, `book_value` (standard/bank/insurance), `fcf` (standard) — each expand to windows (column = `{base}_{window}`):
`cagr_1y`, `cagr_3y`, `cagr_5y` (endpoint growth), `growth_trend` (%/yr, robust Theil-Sen trend over ~6 years), `yoy_q` (latest quarter YoY), `growth_vol` (steadiness spread %, lower better), `growth_tau` (direction −1..1, +1 = up every year, higher better). `growth_r2` / `growth_cv` no longer exist (2026-11-14).
- `growth_trend` is a **log-linear fit across the whole window**, not an endpoint-to-endpoint CAGR — steadier, because one freak first or last year can't swing it. It is what Lynch/DCF/DDM actually consume, and its paired `growth_vol` is what sets the bear/bull scenario spread. NULL when any value in the window is ≤ 0 (a compound rate across a loss year is undefined).
Not every base has every window (dividends have no `yoy_q`); `filter_registry.growth_windows()` is data-driven.
- `book_value` growth is THE growth metric for banks/insurers (earnings compound into book; ~10%+ + reasonable P/B = classic financial screen).
- `fcf` growth from deep annual history; feeds DCF (5y CAGR capped at 15%).
- `revenue_accel`, `eps_accel` (pp; self-relative) — latest quarter YoY minus 3y CAGR; positive = accelerating (rule: pivot at 0). Acceleration often precedes price runs (CANSLIM logic).
- `share_count_chg_1y` (%; lower better) — negative = net buybacks (per-share tailwind); filter `< 0` for shrinkers.
- `revenue_ps_growth` (%/yr; COMPANY) — robust growth of revenue per diluted share (~6y). Issuance-funded growth doesn't count. `category_growth` (%/yr) = mean of it and `forward_rev_growth` (a forecast above the track record capped at last year's actual `revenue_cagr_1y`) — the number `stock_category` tests.

### Estimates (forward analyst data; COMPANY types; from signals.db `estimates` table)
- `forward_eps_growth`, `forward_rev_growth` (%) — consensus next-FY vs current-FY. Forecasts, not facts.
- `forward_peg` (x) — forward P/E ÷ next-year EPS growth; absolute anchor 1.0; NULL when growth ≤ 0. (No usable per-stock long-term growth rate from yfinance, so 1y-forward is used.)
- `eps_revision_1m`, `eps_revision_3m` (%; pivot 0) — consensus EPS estimate change over 30/90 days. **One of the strongest documented forward-return signals** (Zacks-rank family; revisions momentum). Both positive = sustained upgrade cycle.
- `eps_revision_breadth` (count; pivot 0) — analysts raising minus cutting over 30 days; filter `> 0`.
- `analyst_count` (count) — coverage depth; floor `>= 3` to trust estimate-based blocks; also the under-coverage input to `orphan_score`.

### Earnings (surprise history; COMPANY types)
- `earnings_surprise_avg`, `earnings_surprise_last` (%; pivot 0) — actual vs estimate EPS, last 4 quarters avg / most recent. Positive surprises drive **post-earnings-announcement drift** (price keeps moving in surprise direction for weeks/months — the anomaly this category exploits).
- `earnings_beat_rate` (%; universe-ranked) — share of last 4 quarters beaten; 100 = beat all 4. Consistency > single lucky beat.
- `days_to_next_earnings` (days) — **risk gate, not quality**: avoid initiating right before a report, or target post-report windows. No scoring rule (filter-only).

### Ownership (COMPANY types)
- `insider_net_buy_pct` (%; pivot 0) — net insider buying last ~6 months as % of insider-held shares. Buys are the informative side (sells have many motives). Research: abnormal returns follow net buying, strongest in small caps and banks, weaker in tech. Filter `> 0`.
- `institutions_count` (count; filter-only) — liquidity/attention context, not a buy signal; low = under-the-radar.

### Income (types vary — see registry; yield/rate all payers, payout/coverage company-only)
- `div_yield` (%) — current REGULAR rate / price, specials left out (like Yahoo's forward yield). Sweet spot 2-6 (REIT override 4-10). Unusually high often = falling price (yield trap). **Use this one for income screens.**
- `div_rate` ($) — current regular annual rate; 0 for non-payers AND for a suspended payer (next payment overdue). `> 0` = "pays a dividend now".
- `div_yield_ttm` / `div_rate_ttm` — everything paid in the last 12 months, **specials included** (Dillard's 5.0% vs 0.19% regular). Not for income screens.
- `div_years_paid` (yr) — unbroken calendar years with any dividend; cuts don't end it. The "reliable payer" question.
- `div_recent_cut` (0/1) — a regular-dividend cut in the last ~2 years; `= 0` drops recent cutters (NULL = too few payments to judge — add an `is null` OR child to keep those).
- `div_outgrowing_earnings` (0/1) — rising dividend growing 5+ pts/yr faster than net income with payout ≥ 50% or a loss (AbbVie, Pfizer, UPS). `= 0` (plus an `is null` OR child for payers without enough history) in dividend-growth screens.
- `div` growth base (%; FUND_DIV) — windows like revenue minus `yoy_q`. 5-10%+ CAGR with safe payout = dividend-growth sweet spot.
- `div_consecutive_years` (yr) — years WITHOUT A CUT in the regular rate (a flat year keeps it; not years-paid); 0 after a recent cut; foreign companies tolerate a 10% currency dip. 10/25+ = achiever/aristocrat territory; capped by our ~30-year price history ("at least this many").
- `div_consistency` (%) — share of YoY steps held-or-grew; softer than streak (one old cut doesn't zero it).
- `div_payout_ratio` (%) — sweet spot 30-60 (REIT override 80-95, they're legally high payers); >80 thin safety, >100 paid from reserves/debt. **Explodes for low-NI payers — prefer coverage.**
- `ffo_payout` (%; equity REITs only) — common dividends / FFO, newest fiscal year. **The payout to screen REITs on** (median 65% for listed $2B+ REITs, against 105% on net income): 60-80 typical, >90 thin. `ffo` ($) is the rough FFO behind it. NULL for mortgage REITs (use `economic_return_3y`) and when FFO ≤ 0. Can be a year old; joint-venture-heavy REITs (SL Green) read high.
- `div_coverage` (x; anchor 1.0) — FCF / dividends paid; >2 comfortable, <1 = not cash-funded. Cash-based mirror of payout; trust it more (earnings payout can hide a 290%-payout Walgreens-style trap that FCF coverage exposes).

### Technical (ALL_TRADED; volume/ATR exclude mutual_fund)
- `ma_50/150/200` ($) — price levels; mainly used via P-mode comparisons (MA50 > MA150 > MA200 stacks a trend template).
- `price_vs_ma_50/150/200` (%; pivot 0) — distance above/below each MA. `> 0` on MA200 = the classic long-term-uptrend health gate; >15-20% above MA50 = extended.
- `pct_from_52w_high` (%; 0 = at high; pivot 0) — momentum screens want `> -15`…`> -25`; deep value hunts `< -50`.
- `pct_from_52w_low` (%; universe-ranked) — strong stocks sit `> 30` above their low.
- `rsi_14` (0-100; sweet spot 40-70) — >70 overbought, <30 oversold; confirmation not trigger for long-term screens.
- `macd_line`, `macd_signal`, `macd_hist` ($) — price-scaled, don't compare across symbols; `macd_hist` rule pivot 0.
- `macd_crossover` (text: `bullish`/`bearish`/`none` — histogram zero-cross within 5 sessions); `macd_hist_trend` (text: `growing`/`shrinking`/`flat`).
- `bb_pct` (%B; sweet spot 0.3-0.7; can exceed 0/1), `bb_position` (text: `above_upper`/`near_upper`/`middle`/`near_lower`/`below_lower`), `bb_width` ($; scales with price — use squeeze instead), `bb_squeeze` (bool-ish: tightest 20% of ~6 months = breakout setup, direction unknown; pair with trend/MACD).
- `trend` (text: `strong_uptrend`/`weak_uptrend`/`sideways`/`weak_downtrend`/`strong_downtrend`) — swing-point (peak-detection) classification over the last year.
- `vol_20d_avg` (share count) — liquidity gate, e.g. `> 100000`. `vol_ratio` (x; >2 = unusual attention). `vol_trend` (text: `increasing`/`decreasing`/`flat`).
- `atr_pct` (%; TRADED_NO_MF) — daily movement size: 1-2% calm large cap, 5%+ very volatile. **Calibrated ceiling for broad screens: 5.5** (5.0 clips solid industrials).
- `history_years` (yr, fractional) — data-quality gate: require `> 5` for 5y CAGRs to be meaningful; low = recent IPO/thin backfill.

### Intrinsic Value (types vary — DCF standard-only, DDM also REIT)

**Four models, one type-gated blend, plus a bear/bull range** (rewritten 2026-08-13).

- `intrinsic_value_graham` ($; standard/bank/insurance) — √(22.5 × EPS × BVPS); conservative floor, ignores growth entirely, structurally harsh on asset-light businesses. NULL if EPS or BV negative.
- `intrinsic_value_lynch` ($; same) — EPS × EPS **trend** growth% (cap 25) as fair P/E. Saturates for hypergrowth names by design — the cap is the standard published implementation, not our invention.
- `intrinsic_value_dcf` ($; standard) — 10y FCF projection where growth **FADES linearly** from its trend rate (start bounded by `DCF_FADE_START_CAP`, 0.35) down to terminal growth by the final year, discounted at the real `wacc` where available else CAPM, + Gordon terminal, − net debt. NULL when FCF ≤ 0. (Replaced a flat 15% cap held for the whole decade — that clipped 57% of FCF growers and collapsed the scenario range.)
- `intrinsic_value_ddm` ($; standard/bank/insurance/REIT) — the same fading path applied to the per-share dividend. **The model financials and REITs actually get valued on**, since deposits/underwriting and GAAP depreciation break FCF- and EPS-based models for them.
- `fair_value` ($) — **MEDIAN** (not mean) of whichever models are conceptually sound for the symbol's type: all four for standard, Graham+Lynch+DDM for banks/insurers/regulated utilities, DDM only for REITs. Median so one blown-up DCF or near-zero Lynch can't dominate.
- `fair_value_tail` (0/1) — fair_value > 3x price: a model tail, not a bargain (distressed price, book far above market value, a one-off cash flow). **Add `fair_value_tail = 0` to any screen that ranks on margin of safety.**
- `margin_of_safety` (%; pivot 0) — (fair_value − price) / fair_value × 100. **Universe median is ≈ −26% and only ~38% of valued names clear 0**, so "negative" is the norm with these deliberately conservative models — read it relatively, not as an absolute verdict.
- `fair_value_bear` / `fair_value_bull` ($), `margin_of_safety_bear` / `margin_of_safety_bull` (%) — the same blend re-run with each model's growth at the low/high end of its trend growth's 80% confidence range (few or scattered years = wide range). **Graham is base-only** (nothing forward to flex), so `fair_value` can legitimately sit OUTSIDE the bear→bull range — 35% of the time. Never treat that as an error.
- `valuation_guardrail_flag` (0/1; COMPANY) — the discount rate needed its minimum-spread floor, or the ROIC−WACC spread implies an implausibly persistent excess return. A warning, not a blocker.
- `bear_flag_cash_conversion` / `bear_flag_moat_narrowing` / `bear_flag_interest_coverage` / `bear_flag_earnings_quality` (0/1) and `bear_flag_count` (0-4) — red flags derived from `ocf_to_ni`, `roic_vs_wacc`, `interest_coverage` and `beneish_m_score`. **Visible only — never auto-applied to any valuation number**, because no professional framework exists for converting red flags into numeric assumption deltas. `bear_flag_count <= 1` is a cheap, effective value-trap gate.

### Relative Strength
- `rs_rank` (0-99; used as-is by the rule) — IBD-style weighted trailing return (four ~3-month windows, 40/20/20/20 recent-heavy), **ranked within its ranking pool** (companies vs listed companies, funds vs one class per fund; since 2026-11-15). 80+ leads; NULL under ~1y history. `rs_raw` is the persisted input (for subset-run re-ranking; not a filter metric).
- `rs_vs_industry_1y` / `rs_vs_industry_3y` (COMPANY, unit `%` = percentage points; since 2026-11-21) — total return minus the industry's benchmark ETF's over 1 / 3 years (3y not annualised). > 0 = beat its own industry. **Pair with `industry_etf_fit = industry`** (or `theme`, since 2026-12-14: a fund for neighbouring industries, e.g. XRT for retailers) for the clean reading: with `sector` the yardstick is the broad sector SPDR. `industry_etf` (Classification) names the ETF. Not in any score. Outliers are real multi-baggers (SEZL 3y +7,400) — use thresholds, not means.

### Scores (0-100; derived RESULTS of scoring rules — not rules themselves)
- `overall_score` (ALL_TRADED) — weighted blend: Quality 25, Value 22, Momentum 20, Growth 18, Income 15 (Settings-adjustable); empty categories drop out and re-weight. **NULL below half of that weight** (since 2026-11-15) — so funds (momentum + income only) have none.
- `value_score`, `quality_score` (COMPANY) — peer-relative (industry→sector). Value no longer uses `forward_pe`; a fair-value tail's margin of safety doesn't count.
- `growth_score` (COMPANY) — universe-ranked: robust revenue / EPS trend growth checked against the forecast (`*_growth_checked`: a lower forecast pulls it halfway down, a higher one adds nothing), FCF trend, latest YoYs, steadiness, revisions, surprise. No 3y/5y CAGRs since 2026-11-15.
- `momentum_score` (ALL_TRADED) — RS rank + MA distances + 52w-high distance.
- `income_score` (DIVIDEND_PAYERS) — absolute income targets; NULL for non-payers.
- **Every category score is NULL below half of its input weight** (since 2026-11-15); `<category>_inputs` (%) stores the share. Scores are ranked against a fixed set (listed companies; one class per fund), not every row in the table. A score block now drops thin-data names — add `<category>_score is null` as an OR child only if you really want them.
- `orphan_score` (standard/reit only) — growth_score gated to under-covered (no estimates, or analyst_count below own peer-group median) + solvent (current_ratio ≥ 1.1) names; the "neglected firm effect"; NaN otherwise.
- `peer_strength` (0-100; companies) — strength vs listed $2B+ peers on the measures that fit the company TYPE (banks: ROA/ROTCE/pre-tax margin/tangible equity/TBV-per-share growth; insurers, REITs, brokers their own sets; ordinary: ROIC, cash conversion, margin steadiness, debt/EBITDA, interest cover, Piotroski). **The right strength column for banks, insurers, REITs and brokers**, where the category scores use ill-fitting metrics. `peer_strength_measures` = how many measures it rests on. Empty for mortgage REITs and shells. The type-specific measures (`roa_3y`, `rotce_3y`, `tangible_equity_ratio`, `debt_to_capital`, `ebitda_interest_cover`, `tbv_ps_growth`, …) are filterable too.

### Classification (text; multi-pick filters)
- `sector`, `industry` (COMPANY), `fund_family` (FUNDS; ~96% filled from fund_overview). Filtered via `is any of` / `is none of` value lists.
- `stock_category` (COMPANY; growth / income / both / early / neither) — growth = `category_growth` ≥ 12%/yr; income = regular `div_yield` ≥ 2.5% + `div_years_paid` ≥ 5; early = loss-maker (latest year + most of last 3) under $1B revenue, replaces growth/neither. **Growth screens: `is any of growth, both`; income screens: `is any of income, both`.** NULL for funds and shells. Lines are Settings (`CATEGORY_*`), not fixed.
- `growth_so_far` (COMPANY; long-running / picked up / moderate / recently listed / short record) — revenue-per-share track record over up to 12y (`revenue_ps_growth_long`, `revenue_years`). long-running = ≥ 10%/yr + rising most years; picked up = last ~6y ≥ 5 points above the long run. **"short record" is mostly foreign filers (only ~4 years of statements)** — a compounder screen using `is any of long-running` silently drops TSM, Novo Nordisk etc.; add `short record` + a `revenue_ps_growth` floor to keep them.
- `growth_ahead` (COMPANY; starting / speeding up / steady / slowing / slowing sharply) — next-year revenue forecast vs the ~6y per-share rate (raw forecast: acquisitions read as speeding up). NULL without a forecast. **Compounder screen: `growth_so_far is any of long-running` AND `growth_ahead is none of slowing sharply`** (NULL fails `is none of` — add an `is null` OR child to keep names without a forecast).

### Statement items (raw $ line items — Fundamentals chart only, NOT filter metrics)
`diluted_eps`, `ebitda`, `free_cash_flow` (OCF + capex — derived, yfinance's own column is sparse), `gross_profit`, `net_income`, `operating_income`, `stockholders_equity`, `total_assets`, `total_debt`, `total_revenue`.

---

## 4. Scoring rules → goodness (the "Score" filter variant)

`analysis_layer/scoring_rules.py` turns each metric into a stored 0-100 `_goodness`
column (100 = strong). A rule = **shape** + **anchor**:

- Shapes: `higher_better`, `lower_better`, `sweet_spot` (100 inside `[lo, hi]`, linear falloff scaled by 1.5×IQR fence).
- Anchors: `peer` (percentile within industry→sector→universe tiers), `universe` (percentile across all), `absolute` (a pivot `value` → 50 at the line, or a band, or used as-is when already 0-100 like `rs_rank`).
- `positive_only`: negative values masked to NaN first (negative P/E ≠ cheap).
- Sparse per-screen-type `overrides` (today: REIT yield band 4-10, REIT payout band 80-95).
- User deviations live in machine-local `scoring_rules.json`; `metric_goodness()` is the ONE code path (never reimplement strong/weak logic).
- Filter `compare: "score"` resolves to `{column}_goodness` — useful for "top decile regardless of raw scale" conditions (e.g. `pe` score ≥ 80 means "cheaper than ~80% by the rule", peer-aware, without picking a raw P/E number).

---

## 5. Filter system — block model and semantics

### Block JSON shape (`services/filter_engine.py`)

```json
{
  "enabled": true,
  "param":   "roe",            // base key from filter_registry.BASE_BY_KEY
  "window":  null,             // growth suffix for growth bases, e.g. "cagr_3y"
  "compare": "value",          // "value" | "vs_sector" | "vs_industry" | "vs_type" | "score"
  "op":      ">",              // see operators below
  "vmode":   "V",              // "V" literal | "P" another parameter's column
  "value":   12,               // number/text; a base-key when vmode == "P"; a LIST for is any of/none of
  "vmode2":  "V", "value2": 30, // second operand, only for op == "between"
  "or_children": [ { /* same shape, no or_children nesting deeper */ } ]
}
```

### Column resolution
`resolve_column(param, window, compare)`:
- growth base + window → `{param}_{window}` (e.g. `revenue` + `cagr_3y` → `revenue_cagr_3y`)
- compare `vs_sector`/`vs_industry` → append suffix (`roe_vs_sector`); offered only when the column exists in analysis.db (data-driven)
- compare `vs_type` → `{col}_vs_type` (% above/below the symbol's own **screen_type** median). Same data-driven offer, but the analysis layer only builds it for `settings.SCORE_VS_TYPE_COLUMNS` — the five category scores plus `overall_score`. Use it to ask "strong *for a bank*" without mixing types.
- compare `score` → `{col}_goodness`
- P-mode (`vmode: "P"`) resolves `value` as another base key's **raw value column** — enables cross-parameter comparisons like `price > ma_200` or `ma_50 > ma_200` (golden cross), `intrinsic_value_dcf > price`.

### Operators
`>` `<` `>=` `<=` `=` `!=` `between` (two operands) | `is null` `is not null` |
`starts_with` `contains` (text) | `is any of` `is none of` (value = list; offered for
low-cardinality/categorical columns — text classifications and tiny numeric enums).
Text equality (`= bullish` on `macd_crossover`) works via `=`/`!=` on non-numeric columns.

### Evaluation semantics (critical for authoring)
1. Top-level enabled blocks **AND** together.
2. A block passes when its own condition **OR any enabled `or_children` condition** is true — children are fallbacks, one nesting level only.
3. **NULL fails every operator except `is null`/`is not null`** — including `!=` and `is none of` (forced). This is why N/A fallbacks (§7) are essential.
4. Incomplete blocks (missing value) are skipped, not failed.
5. Missing column → block condition all-False (a typo'd param silently kills all rows — dry-run catches this).
6. `run_filter` first restricts rows to `selected_types` via `screen_type`, then applies blocks.

### Applicability gating
The Filter page offers only metrics meaningful for **ALL** selected types (strict
intersection, `bases_for_types`). When authoring: choose `selected_types` first, then use
only params whose registry `applies` covers every selected type — otherwise a block
references a column that's NULL for one whole type and silently zeroes it out.

### `.filt` file format
Location: `settings.FILTERS_DIR` (project `filters/`). Plain JSON, hand-editable:

```json
{
  "version": 1,
  "saved_at": "<UTC ISO timestamp>",
  "selected_types": ["standard"],
  "comment": "<usage writeup — markdown, \\n line breaks>",
  "ai_instructions": "<verbatim origin spec — markdown, \\n line breaks>",
  "blocks": [ /* block list, no _id fields */ ]
}
```

- `comment` = travels-with-the-filter usage writeup, three sections: **What it does** /
  **How to tweak** / **How to sort for best picks** (name a primary sort + tiebreaker
  matching the thesis, AND which scores to avoid and why). Shown editable on Filter,
  read-only on Output.
- `ai_instructions` = the verbatim plain-English source spec the filter was built from
  (or a manual-build note). Read-only + collapsed in the UI. Keep distinct from comment;
  fill BOTH. Manual re-saves stamp a dated provenance note and preserve skill specs.
- Never overwrite an existing `<name>.filt` — save as `<name>_v2.filt`, `_v3`, … (next free).
- Save via `filter_engine.save_filterset_to(path, selected_types, blocks, comment, ai_instructions)`.

---

## 6. Filter authoring procedure (condensed from make_filters SKILL.md)

The `/make_filters` skill reads specs from `filters/create_filters.md`; ad-hoc chat
requests follow the same discipline. The SKILL.md is canonical for the procedure —
this is the condensed mirror:

1. Choose `selected_types`; verify every param's applicability covers them all.
2. **Clarify the brief** where it is silent on block-changing dimensions (pre-profit
   tolerance, size band, risk ceiling, liquidity floor, result size, dividend
   relevance, screen types, sort intent): at most 2-3 questions, one at a time, each
   with a proposed default. A complete brief gets zero questions.
3. Express every threshold in the param's stored unit (§2). This is the #1 failure mode.
4. Add N/A fallbacks per §7.
5. **Validate + dry-run against analysis.db BEFORE saving — never ship a zero-result
   or structurally broken filter** (one Python session does both):

```python
from core.database import Database
from config import settings
from services import filter_engine as FE
from scripts.validate_filt import validate_payload   # structural checks

types  = ["standard"]
blocks = [...]                                       # same shape as the .filt
payload = {"selected_types": types, "blocks": blocks,
           "comment": comment, "ai_instructions": ai_instructions}
errors, warns = validate_payload(payload)            # must be ZERO errors
print(errors, warns)

df = Database(settings.ANALYSIS_DB).read("analysis")
scoped = df[df["screen_type"].isin(types)]           # the rows the filter will see
running = scoped
for i, b in enumerate(blocks, 1):
    m = FE._block_mask(scoped, b)
    alone = int(m.sum()) if m is not None else len(scoped)
    rm = FE._block_mask(running, b)
    running = running[rm] if rm is not None else running
    print(f"[{i}] {b['param']}: alone={alone}  survivors={len(running)}")
print("TOTAL:", len(FE.run_filter(df, set(types), blocks)))
```

   TOTAL ≈ 0 → the block with `alone`≈0 is the culprit: wrong unit/scale, over-tight
   threshold, or missing N/A fallback. `survivors` shows which block kills the set in
   combination. Healthy screens usually land ~20-500 matches; >1000 = probably too
   loose. (Saved files re-check via `python -m scripts.validate_filt <file>` / `--all`.)
6. Fill `comment` + `ai_instructions`; version-suffix if the name exists (show the
   user a diff vs the newest existing version first); write/refresh the End Report at
   `filters/create_filters_report.md` (names, reasoning, clarification answers, sort
   guidance, dry-run counts).
7. The Output page's **🔍 Filter Fail** action (view=filter_fail) shows per-symbol
   per-block pass/fail with actual values — the calibration feedback loop. New
   findings from it get recorded in §7 below.

---

## 7. Metric gotchas — N/A traps (NULL fails everything)

**This section is the CANONICAL, LIVING home for N/A traps and calibration values.**
The `/make_filters` skill reads it (its own file stays procedure-only), and
`scripts/validate_filt.py` warns on the missing-fallback patterns below. When a
Filter Fail review reveals a new trap or a better calibration, add it HERE.

| Trap | Cause | Mandatory fix |
|---|---|---|
| `eps_cagr_1y/3y/5y` N/A | base- or current-year EPS ≤ 0 (loss↔profit transition) — drops AMZN/TSLA-style names | ALWAYS add `forward_eps_growth >= <same threshold>` as an OR child |
| `*_cagr_5y` N/A | <5y of data (recent IPOs, thin backfill) | add the `cagr_3y` variant at the same threshold as an OR child |
| `altman_z` N/A | formula needs manufacturer-style tangible assets; asset-light tech/software can't compute it | when other health blocks exist (debt_to_ebitda, interest_coverage, current_ratio), add `altman_z is null` as an OR child |
| margin/trend metrics N/A (`gross_margin_trend_3y` etc.) | pre-revenue or short history | if the brief allows not-yet-profitable names, never make these a sole hard gate — add `is null` OR child or a fallback the early-stage name can satisfy |
| `debt_to_ebitda`/`interest_coverage` N/A | no debt / no interest expense (often the HEALTHIEST names) — **or negative EBITDA** (since 2026-11-15) | add `is null` OR child AND a separate `ebitda_negative = 0` OR `is null` block (see quality_compounders.filt) |
| `atr_pct` NULL for mutual funds | flat NAV, no intraday range | exclude mutual_fund from types or fallback |
| `rs_rank` NULL | <~1y price history | pair with `history_years` gate or accept the drop |
| `rs_vs_industry_*` NULL | under 1 / 3 years of prices, a `level_shift` / `bad_adj` price flag, a broken adjusted close, or a fund / non-company row | accept the drop, or add an `is null` OR child for young listings |
| **`<metric>_vs_sector`/`_vs_industry` silently all-False** | the column only exists for metrics in `settings.PEER_COMPARABLE_METRICS` — a block on any other metric's peer variant returns ZERO rows, silently | check the tuple first. `ps`/`pb`/`p_fcf`/`ev_revenue` were added 2026-08-13 (they had zeroed `small_cap_winners` and `financial_compounders`), so the list is now 15; anything still outside it must use the **Score variant** (`compare: "score"` → `{col}_goodness`), which is peer-anchored anyway |
| `fair_value_bear`/`_bull` NULL | no usable growth trend (fewer than 4 years, or a loss year), so no scenario could be computed | NULL here means **"no range available", NOT "no downside"** — a filter on `margin_of_safety_bear` therefore EXCLUDES those names rather than judging them. Intended; add an `is null` OR child only if you want them back |

Calibrations learned from Filter Fail reviews (starting points, not hard rules):
`current_ratio` floor **1.1** for broad growth screens; `atr_pct` ceiling **5.5**.

From the 2026-08-13 rebuild of all 13 briefs (counts against the post-fade universe):
- `margin_of_safety >= 30` now yields ~694 standard names before other blocks; **15 is the
  better "meaningfully cheap" bar** post-fade (the fade lowered fair values, so the old 30
  means something stricter than it used to).
- `div_payout_ratio` **30-60 is the single tightest income block** — it cut `dividend_growers`
  from 168 to 68 on its own. Widen to 20-70 when a fuller list matters.
- Screens that intersect several strict-but-explicit asks land ~15 rather than the usual
  20-500: `defensive_anchors` (D/E<1 + Altman>3 + 10y streak + low ATR) and
  `undervalued_quality` (cheap vs industry + ROIC + above MA200). That scarcity is real,
  not a bug — say so rather than quietly loosening what the brief explicitly asked for.

---

## 8. Domain knowledge — how these metrics are used in practice (web research)

Compressed findings that inform threshold choices and filter design:

- **Minervini Trend Template / IBD momentum** (maps to our MA + 52w + rs_rank params):
  price > MA150 & MA200; MA150 > MA200; MA200 rising ≥ 1 month; MA50 > MA150 > MA200;
  price > MA50; ≥ 30% above 52w low; within 25% of 52w high; RS rank ≥ 70 (ideally 80-90+).
  In P-mode our engine can express the full MA stack (`ma_50 > ma_150`, etc.).
- **Estimate revisions & PEAD** (our Estimates/Earnings categories): upward EPS revisions
  are among the strongest documented short-horizon return signals (the Zacks-rank engine);
  post-earnings-announcement drift means positive surprises keep paying for weeks-months —
  `earnings_surprise_last` + `eps_revision_1m/3m` + `eps_revision_breadth` together
  replicate this factor stack.
- **Forensic scores**: Beneish M cutoff -1.78 (above = flag); unreliable for financials/
  healthcare. Altman Z zones 3 / 1.8; manufacturer-designed. Both are absolute-threshold
  metrics — never peer-compare them. Used as due-diligence gates, not ranking signals.
- **GARP / Lynch**: PEG < 1 with growth 15-30%, ROE > 15%, D/E < 0.6, current ratio > 1 is
  the canonical GARP shape; our `peg`/`forward_peg` absolute anchor at 1.0 encodes it.
- **Quality compounders**: high & durable ROIC (> cost of capital ~10%), fat stable gross
  margin (pricing power), low debt/EBITDA, steady growth (high R², low CV) — quality
  screens rarely look cheap, so sorting them by `value_score` buries the best names.
- **Insider signal**: net BUYING is the informative side (selling has many motives);
  effect strongest in small caps and banks, weakest in tech; `> 0` filter is the standard use.
- **Dividend safety**: FCF-based coverage beats earnings payout ratio (accounting-
  manipulable; the Walgreens 290%-payout aristocrat trap). Standard screen shape: yield > 2%,
  payout < 70%, 10+ year streak, coverage headroom. Long streaks alone are not safety.
- **Neglected-firm effect** (`orphan_score`): under-covered stocks can be systematically
  mispriced; requires a solvency gate so "neglected" isn't just "distressed".

---

## 9. Category → sort guidance for Output (matching filter theses)

When writing a `.filt` comment's "How to sort" section, match the sort to the thesis:

| Filter thesis | Sort primary | Tiebreak | Avoid (and why) |
|---|---|---|---|
| Growth / emerging | `growth_score` | `momentum_score` (market recognition) | `overall/quality/value_score` — reward mature/cheap names, bury early growers |
| Quality compounder | `quality_score` | `momentum_score` (hot industries) | `income_score` (not the goal), `value_score` (compounders rarely cheap) |
| Value / margin of safety | `margin_of_safety_bear` (still cheap in the pessimistic case — the strongest single value test) or `value_score` | `quality_score` (avoid value traps); `bear_flag_count` ascending | `momentum_score` (value often means out of favor) |
| Income | `income_score` | `quality_score` / `div_coverage` | `growth_score` |
| Momentum / trend | `momentum_score` or `rs_rank` | `growth_score` or `eps_revision_1m` | `value_score` |
