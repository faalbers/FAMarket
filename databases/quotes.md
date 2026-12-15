# quotes.db — Yahoo Finance quote and profile snapshot

One row per symbol holding Yahoo Finance's `info` record: price snapshot, company profile, Yahoo's own pre-computed ratios, analyst targets, short interest, and fund details.
It is a **current snapshot only** — each fetch overwrites the symbol's row, so there is no history.

Join key: `symbol` (see `symbols.md` for shared conventions). Snapshot (2026-11-22): ~39.8k rows, 235 columns.

## How it is retrieved

- Source: Yahoo Finance's quote/profile record for each symbol — one request per symbol.
- Fetched for every active, non-index symbol, of every security type.
- Normally refetched weekly. Rows for symbols that later stopped being fetched (delisted, abandoned) **stay with their old values** — check `fetched_at`.
- Every scalar field Yahoo returns becomes its own column, named exactly as Yahoo names it (camelCase). Lists/dicts (e.g. company officers) are dropped. Columns only exist for fields Yahoo has ever returned, so most are sparse.
- Cleaning: blanks, `"N/A"`, `"-"`, NaN and infinities are stored as NULL. A symbol with no usable price at all gets no row.
- Placeholder and impossible values are stored as NULL (since 2026-11-11):
  - `recommendationMean` = 0 (the scale is 1-5; 0 is Yahoo's "no rating");
  - `|beta|` > 10, `payoutRatio` > 10 (1,000%), `grossMargins` > 1 (100%).
- Empty `longName` is filled from `shortName`.
- Otherwise values are stored **as Yahoo returns them**. Nothing is recalculated here.

## Columns added on top of Yahoo's fields

- **`symbol`** (key).
- **`quote_type`** — Yahoo's raw `quoteType` (`EQUITY`, `ETF`, `MUTUALFUND`, `INDEX`, …).
- **`security_type_yf`** — that type normalized to the `security_type` vocabulary of `symbols.db` (stock / etf / mutual_fund / index; NULL if unmapped).
- **`fetched_at`** — UTC time this row was written.
- **`fund_categoryName`**, **`fund_family`**, **`fund_legalType`** — ETFs and mutual funds only, from Yahoo's fund-overview block. `fund_family` is much better filled than Yahoo's `fundFamily`; prefer it.

## Table `fund_holdings` — ETF top holdings (since 2026-12-06)

- One row per (fund, holding): **`symbol`** (the ETF), **`rank`** (1 = largest), **`holding`** (Yahoo's ticker; foreign listings keep their exchange suffix, e.g. `AEM.TO`), **`name`**, **`weight`** (fraction of the fund, 0-1), **`fetched_at`**.
- Source: Yahoo's fund request, the same one that fills `fund_*` above, so no extra request. ETFs only; Yahoo gives the top 10.
- Each quotes fetch replaces an ETF's rows; when Yahoo returns none, the stored rows stay. Written by `data_layer/fund_holdings.py`.
- First filled by `scripts/fetch_fund_holdings.py` for the 431 benchmark-candidate ETFs (2026-12-06: 428 with holdings; none for AMJB, ATMP, MLPB).
- **Used by:** `analysis_layer/industry_rs.py`, the industry benchmark holdings test and, since 2026-12-14, its theme tier (share of the top 10 in the industry's sector as well as the industry) (`analysis.md`, table `industry_benchmark`).
- **Known limits:** top 10 only, so an equal-weight fund's top 10 are a small part of it (KRE ~12%).

## Main Yahoo field groups (not exhaustive)

- **Identity / profile** — `shortName`, `longName`, `displayName`, `sector`, `industry` (Yahoo's taxonomy — the sector/industry used in every other database), `country`, `city`, `website`, `longBusinessSummary`, `fullTimeEmployees`, `exchange`, `fullExchangeName`, `currency`, `financialCurrency`.
- **Price snapshot** — `currentPrice`, `regularMarketPrice`, `previousClose`, `open`, `dayLow`, `dayHigh`, `volume`, `averageVolume`, `fiftyTwoWeekLow/High`, `fiftyDayAverage`, `twoHundredDayAverage`, `allTimeHigh/Low`.
  - Taken whenever the fetch ran, possibly mid-session. For analysis-grade prices use `ohlcv.db`.
- **Size and shares** — `marketCap`, `enterpriseValue`, `sharesOutstanding`, `floatShares`, `impliedSharesOutstanding`.
- **Yahoo's valuation ratios** — `trailingPE`, `forwardPE`, `priceToBook`, `priceToSalesTrailing12Months`, `enterpriseToEbitda`, `enterpriseToRevenue`, `pegRatio`, `trailingPegRatio`, `trailingEps`, `forwardEps`, `bookValue`.
- **Yahoo's fundamentals (TTM)** — `totalRevenue`, `ebitda`, `freeCashflow`, `operatingCashflow`, `totalCash`, `totalDebt`, `grossMargins`, `operatingMargins`, `profitMargins`, `returnOnEquity`, `returnOnAssets`, `debtToEquity`, `currentRatio`, `quickRatio`, `revenueGrowth`, `earningsGrowth`.
- **Dividends** — `dividendRate`, `dividendYield`, `trailingAnnualDividendRate/Yield`, `payoutRatio`, `fiveYearAvgDividendYield`, `exDividendDate`, `lastDividendValue`.
- **Ownership and short interest** — `heldPercentInsiders`, `heldPercentInstitutions`, `sharesShort`, `shortRatio`, `shortPercentOfFloat`.
- **Analysts** — `targetMeanPrice`, `targetHighPrice`, `targetLowPrice`, `recommendationMean` (1 = strong buy … 5 = sell), `recommendationKey`, `numberOfAnalystOpinions`, `averageAnalystRating`.
- **Risk** — `beta`, ISS governance scores `auditRisk`, `boardRisk`, `compensationRisk`, `shareHolderRightsRisk`, `overallRisk` (1-10).
- **Funds** — `totalAssets`, `netAssets`, `navPrice`, `category`, `fundFamily`, `netExpenseRatio`, `annualReportExpenseRatio`, `ytdReturn`, `threeYearAverageReturn`, `fiveYearAverageReturn`, `beta3Year`, `morningStarOverallRating`, `morningStarRiskRating`, `yield`, `annualHoldingsTurnover`.

## Units — Yahoo is inconsistent, check before using

- **Fractions** (0.25 = 25%): `grossMargins`, `operatingMargins`, `profitMargins`, `returnOnEquity`, `returnOnAssets`, `payoutRatio`, `heldPercentInsiders`, `heldPercentInstitutions`, `revenueGrowth`, `earningsGrowth`, `trailingAnnualDividendYield`, `shortPercentOfFloat`.
- **Already percent** (2.22 = 2.22%): `dividendYield`, `fiveYearAvgDividendYield`, `debtToEquity` (84 = 0.84x).
- **Dates as Unix epoch seconds**: `exDividendDate`, `lastFiscalYearEnd`, `mostRecentQuarter`, `lastSplitDate`, `dividendDate`, `earningsTimestamp*`, `firstTradeDateEpochUtc`. `firstTradeDateMilliseconds` is in milliseconds.
- **Money** is in `currency` for price fields. Statement-based fields (`totalRevenue`, `ebitda`, …) are in `financialCurrency`, which differs for many foreign filers (CAD, EUR, CNY, JPY, …).

## How it is used

- `sector`, `industry`, `country` and `fund_family` are copied into `analysis.db`.
- `sharesOutstanding`, `beta`, `forwardEps`, `floatShares`, `marketCap`, `currency`, `financialCurrency` feed analysis calculations.
- Yahoo's ratios are used as a fallback (and a cross-check) when the ratios computed from statements aren't possible — see `analysis.md`, `valuation_basis`.

## Known limitations

- Yahoo field coverage varies by security type and by symbol. Absence of a column value is normal.
- Yahoo data quality issues exist: e.g. a few `beta` values are absurdly large (hundreds+), and `floatShares` can be in different share-class units than `sharesOutstanding` (e.g. BRK-B).
- No history: a ratio here is "as of `fetched_at`" only.
