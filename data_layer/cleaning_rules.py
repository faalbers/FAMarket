"""
Value-level cleaning rules for fetched data (data-system fix list, Group A).

Each rule turns a known Yahoo placeholder or impossible value into NULL (or into
the value it should have been), following the "NULL = not applicable" convention.
The same functions run in two places, so the two can never drift:

  * at import — the yfinance / EDGAR sanitize steps, on every new fetch;
  * once, over the stored rows — ``scripts/clean_stored_data.py`` (and
    ``scripts/fix_share_scale.py`` for ``repair_share_scale``).

Every function takes a DataFrame, returns ``(cleaned_frame, counts)`` where
``counts`` maps a rule name to the number of cells it changed. Columns a frame
doesn't have are skipped, so a rule is safe on any subset of a table. Import
callers ignore the counts (sanitize fixes are silent, per the logging policy);
the cleanup script reports them.

Rules and the evidence behind them: ``docs/fix_list_for_data_system_done.md``.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

Counts = dict[str, int]

# --- quotes ----------------------------------------------------------------- #
# Upper bounds past which a Yahoo ratio is a data error, not a real value.
BETA_ABS_MAX = 10.0          # |beta| above this is noise (ELOX showed -169,205)
PAYOUT_RATIO_MAX = 10.0      # a fraction: 10 = 1,000% of earnings
GROSS_MARGIN_MAX = 1.0       # a fraction: gross profit can't exceed revenue

# --- estimates -------------------------------------------------------------- #
# Value columns that hold a placeholder 0 when no analyst covers the horizon,
# keyed by the analyst-count column that tells whether the row is real.
_ESTIMATE_GROUPS: dict[str, tuple[str, ...]] = {
    "rev_num_analysts": ("rev_avg", "rev_low", "rev_high", "rev_year_ago", "rev_growth"),
    "eps_num_analysts": ("eps_avg", "eps_low", "eps_high", "eps_year_ago", "eps_growth"),
}


def _null_where(df: pd.DataFrame, col: str, mask: pd.Series) -> int:
    """Set ``df[col]`` to NULL where ``mask`` is true; return how many cells changed."""
    mask = mask.fillna(False).astype(bool)
    n = int(mask.sum())
    if n:
        df[col] = df[col].astype(object)
        df.loc[mask, col] = None
    return n


def _num(df: pd.DataFrame, col: str) -> pd.Series:
    return pd.to_numeric(df[col], errors="coerce")


def clean_quotes(df: pd.DataFrame) -> tuple[pd.DataFrame, Counts]:
    """Quote snapshot rules (fix list §5, §7, §25.5)."""
    counts: Counts = {}
    if "recommendationMean" in df.columns:
        # The scale is 1 (strong buy) .. 5 (sell); 0 is Yahoo's "no rating".
        counts["recommendationMean_zero"] = _null_where(
            df, "recommendationMean", _num(df, "recommendationMean") == 0)
    if "beta" in df.columns:
        counts["beta_out_of_range"] = _null_where(
            df, "beta", _num(df, "beta").abs() > BETA_ABS_MAX)
    if "payoutRatio" in df.columns:
        counts["payoutRatio_out_of_range"] = _null_where(
            df, "payoutRatio", _num(df, "payoutRatio") > PAYOUT_RATIO_MAX)
    if "grossMargins" in df.columns:
        counts["grossMargins_out_of_range"] = _null_where(
            df, "grossMargins", _num(df, "grossMargins") > GROSS_MARGIN_MAX)
    if "shortName" in df.columns:
        if "longName" not in df.columns:
            df["longName"] = None
        long_missing = df["longName"].isna() | (df["longName"].astype(str).str.strip() == "")
        short_present = df["shortName"].notna() & (df["shortName"].astype(str).str.strip() != "")
        fill = long_missing & short_present
        n = int(fill.sum())
        if n:
            df["longName"] = df["longName"].astype(object)
            df.loc[fill, "longName"] = df.loc[fill, "shortName"]
        counts["longName_from_shortName"] = n
    return df, counts


def clean_estimates(df: pd.DataFrame) -> tuple[pd.DataFrame, Counts]:
    """Analyst-estimate rules (fix list §5).

    A 0 in a revenue/EPS estimate column is a placeholder only when the horizon has
    no analysts (count 0 or missing). With analysts, 0 can be a real forecast — a
    pre-revenue biotech forecast at $0 revenue — so those rows are left alone.
    """
    counts: Counts = {}
    for count_col, value_cols in _ESTIMATE_GROUPS.items():
        if count_col in df.columns:
            no_analysts = _num(df, count_col).fillna(0) == 0
        else:
            no_analysts = pd.Series(True, index=df.index)
        n = 0
        for col in value_cols:
            if col in df.columns:
                n += _null_where(df, col, no_analysts & (_num(df, col) == 0))
        counts[f"{count_col.split('_')[0]}_zero_no_analysts"] = n
    return df, counts


# A Yahoo statement period with none of these is a leftover, not data (fix list §1).
CORE_FIELDS = ("total_revenue", "net_income", "total_assets")


def drop_empty_periods(df: pd.DataFrame) -> tuple[pd.DataFrame, Counts]:
    """Drop Yahoo periods with no revenue, net income AND total assets (fix list §1).

    Yahoo lists its oldest year (and some odd quarters) with only a few minor lines.
    Stored, such a row "owns" the period, so the EDGAR backfill never fills it — and
    if EDGAR did, the next Yahoo fetch would upsert the empty version back over it.
    Yahoo-only: an EDGAR row is never dropped by this rule.
    """
    present = [c for c in CORE_FIELDS if c in df.columns]
    if present:
        empty = df[present].isna().all(axis=1)
    else:
        empty = pd.Series(True, index=df.index)
    return df[~empty].copy(), {"empty_periods_dropped": int(empty.sum())}


def clean_financials(df: pd.DataFrame) -> tuple[pd.DataFrame, Counts]:
    """Statement rules (fix list §24).

    ``stockholders_equity`` = 0 is a placeholder: Yahoo returns it for partnerships
    (equity is "partners' capital") and some new listings, and a few EDGAR rows
    carry it too. Take ``common_stock_equity`` when it holds a non-zero figure
    (negative equity included), else store NULL.
    """
    counts: Counts = {"stockholders_equity_from_common": 0, "stockholders_equity_zero": 0}
    if "stockholders_equity" not in df.columns:
        return df, counts
    zero = (_num(df, "stockholders_equity") == 0).fillna(False)
    if not zero.any():
        return df, counts
    if "common_stock_equity" in df.columns:
        common = _num(df, "common_stock_equity")
        use_common = zero & common.notna() & (common != 0)
    else:
        common = pd.Series(float("nan"), index=df.index)
        use_common = pd.Series(False, index=df.index)
    to_null = zero & ~use_common
    df["stockholders_equity"] = df["stockholders_equity"].astype(object)
    df.loc[use_common, "stockholders_equity"] = common[use_common]
    df.loc[to_null, "stockholders_equity"] = None
    counts["stockholders_equity_from_common"] = int(use_common.sum())
    counts["stockholders_equity_zero"] = int(to_null.sum())
    return df, counts


# --- share-count scale (SEC filer tagging errors) ---------------------------- #
# Filers sometimes tag a share count at the wrong scale: Kohl's FY2021 diluted
# shares as 148 (148 million), Teva 2017 as 1,016. The error is always an exact
# power of 1,000, and only in EDGAR rows. Evidence: done file, revenue-per-share fix.
AVG_SHARE_COLS = (("diluted_average_shares", "diluted_eps"), ("basic_average_shares", "basic_eps"))
INSTANT_SHARE_COLS = ("ordinary_shares_number", "share_issued")
SHARE_SCALE_COLS = ("symbol", "period_end", "source", "net_income", "diluted_eps", "basic_eps",
                    *(c for c, _ in AVG_SHARE_COLS), *INSTANT_SHARE_COLS)
_ANCHOR_AGREE = 0.1        # log10: a count within ~26% of net income / EPS is an anchor
_SCALE_TOL = 0.35          # log10: an off-by-1000^k value sits within this of 3k
_INSTANT_TOL = 0.15        # log10: period-end count vs the same row's average count
_ANCHOR_MAX_GAP = pd.Timedelta(days=3 * 366)
_MIN_EPS = 0.05            # smaller EPS values are too rounded for the NI / EPS check
_SHARE_SCALE_ROUNDS = 10


def _log10(s: pd.Series) -> pd.Series:
    s = pd.to_numeric(s, errors="coerce")
    return np.log10(s.where(s > 0))


def _power_k(off: pd.Series, tol: float) -> pd.Series:
    """k where `off` (log10) sits within `tol` of 3k, k != 0; else 0."""
    k = np.round(off / 3)
    return k.where((k != 0) & ((off - 3 * k).abs() < tol), 0).fillna(0)


def _nearest(df: pd.DataFrame, lg: pd.Series, anchors: pd.Series) -> pd.Series:
    """log10 value of the nearest anchor row of the same symbol (by period_end,
    within `_ANCHOR_MAX_GAP`), aligned to df's index."""
    a = (df.loc[anchors, ["symbol", "_pe"]].assign(_alg=lg[anchors])
         .rename(columns={"_pe": "_ape"}).sort_values("_ape"))
    q = df[["symbol", "_pe"]].assign(_i=np.arange(len(df))).sort_values("_pe")
    if a.empty:
        return pd.Series(np.nan, index=df.index)
    m = pd.merge_asof(q, a, left_on="_pe", right_on="_ape", by="symbol",
                      direction="nearest", tolerance=_ANCHOR_MAX_GAP)
    return pd.Series(m.sort_values("_i")["_alg"].to_numpy(), index=df.index)


def repair_share_scale(df: pd.DataFrame) -> tuple[pd.DataFrame, Counts]:
    """Rescale EDGAR share counts tagged at the wrong power of 1,000.

    * Anchors: EDGAR rows whose average share count agrees with the row's own
      net income / EPS (same filing, so the same split basis). Yahoo rows are
      never anchors: Yahoo re-states old counts for later splits (ParkerVision's
      1-for-100), while EDGAR keeps each count as first filed.
    * Every other EDGAR average count off from the nearest anchor (same symbol,
      within 3 years) by close to an exact 1,000^k is divided by 1,000^k — unless
      the row's own NI / EPS cleanly says the value is right as it is or wrong
      the other way (Loar's pre-IPO units).
    * Period-end counts (`ordinary_shares_number`, `share_issued`): against the
      same row's average count when that one is an anchor or was repaired, else
      the nearest anchor among the period-end counts.
    * Only EDGAR rows change. EPS values tagged at the wrong scale (ICE 2013
      quarters at 1,850,000) are not repaired; they just can't be anchors.

    A repaired row that now agrees with its EPS becomes an anchor for its
    neighbours, so the pass repeats until nothing changes (5 rounds on the
    stored table, 2026-11-22; each later-round change moved closer to its own
    row's EPS). Works on any number of symbols at once; a second run changes
    nothing.
    """
    cols = [c for c, _ in AVG_SHARE_COLS if c in df.columns] +            [c for c in INSTANT_SHARE_COLS if c in df.columns]
    counts: Counts = {c: 0 for c in cols}
    if df.empty or not cols or "symbol" not in df.columns or "period_end" not in df.columns:
        return df, counts
    before = df[cols].apply(pd.to_numeric, errors="coerce")
    df["_pe"] = pd.to_datetime(df["period_end"], errors="coerce")
    edgar = (df["source"] == "edgar") if "source" in df.columns else pd.Series(True, index=df.index)
    edgar &= df["_pe"].notna()
    ni = _num(df, "net_income") if "net_income" in df.columns else pd.Series(np.nan, index=df.index)
    for _ in range(_SHARE_SCALE_ROUNDS):
        if not _share_scale_pass(df, edgar, ni):
            break
    df.drop(columns="_pe", inplace=True)
    for c in cols:
        after = pd.to_numeric(df[c], errors="coerce")
        counts[c] = int((~((before[c].isna() & after.isna()) | np.isclose(before[c], after))).sum())
    return df, counts


def _share_scale_pass(df: pd.DataFrame, edgar: pd.Series, ni: pd.Series) -> int:
    """One pass of `repair_share_scale`; returns the number of cells changed."""
    changed = 0

    ok_avg = pd.Series(False, index=df.index)
    for col, eps_col in AVG_SHARE_COLS:
        if col not in df.columns:
            continue
        lg = _log10(df[col])
        if eps_col in df.columns:
            eps = _num(df, eps_col)
            implied = (ni / eps).where((eps.abs() >= _MIN_EPS) & (ni.abs() > 0)
                                       & (np.sign(ni) == np.sign(eps)))
        else:
            implied = pd.Series(np.nan, index=df.index)
        vs_eps = lg - _log10(implied)
        anchors = edgar & lg.notna() & (vs_eps.abs() < _ANCHOR_AGREE)
        k = _power_k(lg - _nearest(df, lg, anchors), _SCALE_TOL)
        clean_eps = (vs_eps - 3 * np.round(vs_eps / 3)).abs() < _ANCHOR_AGREE
        worse = vs_eps.notna() & clean_eps & ((vs_eps - 3 * k).abs() > vs_eps.abs())
        fix = edgar & ~anchors & ~worse & (k != 0)
        if fix.any():
            df[col] = pd.to_numeric(df[col], errors="coerce")
            df.loc[fix, col] = df.loc[fix, col] / 10 ** (3 * k[fix])
        changed += int(fix.sum())
        if col == "diluted_average_shares":
            ok_avg = anchors | fix

    ref = _log10(df["diluted_average_shares"].where(ok_avg)) if "diluted_average_shares" in df.columns \
        else pd.Series(np.nan, index=df.index)
    for col in INSTANT_SHARE_COLS:
        if col not in df.columns:
            continue
        lg = _log10(df[col])
        anchors = edgar & lg.notna() & ((lg - ref).abs() < _INSTANT_TOL)
        k = _power_k(lg - ref, _INSTANT_TOL)
        k = k.where(k != 0, _power_k(lg - _nearest(df, lg, anchors), _SCALE_TOL))
        fix = edgar & ~anchors & (k != 0)
        if fix.any():
            df[col] = pd.to_numeric(df[col], errors="coerce")
            df.loc[fix, col] = df.loc[fix, col] / 10 ** (3 * k[fix])
        changed += int(fix.sum())
    return changed

# --- Yahoo rows left on the pre-split basis (fix list §30) ------------------ #
# Yahoo restates the average counts, the balance-sheet counts and each EPS line
# SEPARATELY: Monster's FY2024 row has diluted shares 1,013M (old basis) beside
# ordinary shares 1,946M (restated); Sensei's FY2024 has diluted shares 630M (old
# basis) beside EPS -2.50 (restated: net income / EPS = 31M shares). So each group
# finds its own basis.
#   Count groups: (basis columns, columns multiplied by the factor).
_SPLIT_COUNT_GROUPS = (
    (("diluted_average_shares", "basic_average_shares"),
     ("diluted_average_shares", "basic_average_shares")),
    (("ordinary_shares_number", "share_issued"),
     ("ordinary_shares_number", "share_issued", "treasury_shares_number")),
)
#   EPS columns: each is its own group, its basis = the count it implies
#   (net income to common / EPS), divided by the factor.
SPLIT_PER_SHARE_COLS = ("diluted_eps", "basic_eps")
SPLIT_SHARE_COLS = ("diluted_average_shares", "basic_average_shares", "ordinary_shares_number",
                    "share_issued", "treasury_shares_number")
SPLIT_NI_COLS = ("net_income_common_stockholders", "net_income")   # read only, first present wins
_BASIS_TOL = float(np.log(1.25))   # a row within 25% of its neighbour on the chosen basis
_EPS_MIN = 0.05                     # smaller EPS: too rounded to imply a share count


def restate_yahoo_splits(df: pd.DataFrame,
                         splits: dict[str, list[tuple[pd.Timestamp, float]]],
                         ) -> tuple[pd.DataFrame, Counts]:
    """Put Yahoo share counts and EPS on today's split basis where Yahoo hasn't.

    Yahoo restates a statement for a later split only sometimes: Booking (25:1,
    2026-04) and CrowdStrike (4:1, 2026-07) were restated by the next fetch;
    Monster (2:1, 2026-08-11), Amphenol (2026-09-03), Mueller (2026-07-01) and
    SFBS (2026-08-21) were still served on the old basis in December, beside a
    post-split quarter (Monster FY2025 984M diluted shares, Q3 2026 1,980M).
    The average counts, the balance-sheet counts and each EPS line are restated
    separately, so each group finds its own basis: a count group by its counts
    (`_SPLIT_COUNT_GROUPS`), an EPS column by the count it implies (net income to
    common / EPS) — Yahoo's EPS is often already restated beside an old-basis
    count (Sensei, Clean Energy Tech), or right beside a mis-scaled one (IFCNF
    FY2024: 2.44M diluted shares, EPS on the 24.4M basis).

    `splits`: {symbol: [(ex-date, ratio), ...] ascending} — REAL splits only
    (`data_layer/split_events.load_real`; a spin-off factor changes no count).

    Per symbol and group, Yahoo rows of both frequencies on one timeline:
      * a row dated after the last split is on today's basis (its filing came
        after the split) — the anchor;
      * an older row may already include the first k of the m splits after its
        period end (k = 0..m). Each candidate is compared with the nearest row on
        a known basis (same column); it is taken when within 25% and within half
        the distance to the next candidate — else the row is left as it is.
        Newest first, then repeated so a row refused against a newer neighbour
        can match an older one resolved meanwhile (Skyquest FY2025: +25% shares
        to the next quarter, 4% to the previous one);
      * counts are multiplied by the remaining factor, EPS divided by it.

    EDGAR rows are never changed (stored as first filed, by design). A symbol
    with no row after its last split has no anchor and is left until one arrives.
    A second run changes nothing.
    """
    counts: Counts = {"split_restated_cells": 0}
    if (df.empty or not splits or "symbol" not in df.columns
            or "period_end" not in df.columns):
        return df, counts
    yahoo = (df["source"] == "yfinance") if "source" in df.columns else pd.Series(True, index=df.index)
    pe = pd.to_datetime(df["period_end"], errors="coerce")
    ok = yahoo & pe.notna() & df["symbol"].isin(list(splits))
    num = lambda c: pd.to_numeric(df[c], errors="coerce")
    # (basis values, columns x factor, columns / factor, same-row count to match first)
    groups: list[tuple[pd.DataFrame, list[str], list[str], str | None]] = []
    for basis, mult in _SPLIT_COUNT_GROUPS:
        basis = [c for c in basis if c in df.columns]
        if basis:
            groups.append((pd.DataFrame({c: num(c) for c in basis}),
                           [c for c in mult if c in df.columns], [], None))
    ni_col = next((c for c in SPLIT_NI_COLS if c in df.columns), None)
    raw: dict[str, pd.Series] = {}      # counts as stored, before any restatement
    for c, pair in zip(SPLIT_PER_SHARE_COLS, ("diluted_average_shares", "basic_average_shares")):
        if c in df.columns and ni_col is not None:
            # A 2-decimal EPS under 0.05 implies no usable count (rounding: -0.01 is
            # anything from -0.005 to -0.015) -> not judged, left as it is.
            eps = num(c).where(num(c).abs() >= _EPS_MIN)
            groups.append((pd.DataFrame({c: num(ni_col) / eps}), [], [c], pair))
            if pair in df.columns:
                raw[pair] = num(pair)
    today: dict[str, pd.Series] = {}    # count column -> its value where on today's basis
    for vals, mult, div, pair in groups:
        row_ref = today.get(pair) if pair else None
        row_raw = raw.get(pair) if pair else None
        known_all: set = set()
        for sym, idx in df.index[ok].groupby(df.loc[ok, "symbol"]).items():
            known = _restate_factors(sorted(idx, key=lambda i: pe[i], reverse=True),
                                     pe, vals, splits[sym], row_ref, row_raw)
            known_all.update(known)
            for i, f in known.items():
                if abs(f - 1.0) <= 1e-9:
                    continue
                for c in mult:
                    v = pd.to_numeric(df.at[i, c], errors="coerce")
                    if pd.notna(v):
                        df.at[i, c] = float(v) * f
                        counts["split_restated_cells"] += 1
                for c in div:
                    v = pd.to_numeric(df.at[i, c], errors="coerce")
                    if pd.notna(v):
                        df.at[i, c] = float(v) / f
                        counts["split_restated_cells"] += 1
        for c in mult:
            today[c] = num(c).where(df.index.isin(list(known_all)))
        if pair and pair in today and pair in raw and ni_col is not None:
            # A tiny EPS can't place itself; it follows its count when the two
            # agreed as stored (Sensei Q1 2025: -0.02 beside 719M -> -0.40 beside 36M).
            c = div[0]
            e = num(c)
            fc = today[pair] / raw[pair]
            follow = (ok & (e.abs() < _EPS_MIN) & (e != 0) & fc.notna()
                      & ((fc - 1).abs() > 1e-9)
                      & ((num(ni_col) / (e * raw[pair])).between(0.8, 1.25)))
            for i in df.index[follow]:
                df.at[i, c] = float(e[i]) / float(fc[i])
                counts["split_restated_cells"] += 1
    return df, counts


def _restate_factors(order: list, pe: pd.Series, vals: pd.DataFrame,
                     ev: list[tuple[pd.Timestamp, float]],
                     row_ref: pd.Series | None = None,
                     row_raw: pd.Series | None = None) -> dict[object, float]:
    """{row: factor} for every row of one symbol and group whose basis is known
    (factor 1.0 = already on today's basis); `order` newest first. `row_ref`: a
    same-row value on today's basis to match first (an EPS line's diluted count).
    `row_raw`: that same-row value as stored — a row whose basis matches it but
    whose own basis stayed unknown is left alone: EPS consistent with its count
    moves only with the count (PPBT, BuzzFeed)."""
    refs: dict[object, float] = {}           # rows on a known basis -> their factor
    pending: list[tuple[object, list[float]]] = []
    for i in order:
        if vals.loc[i].isna().all():
            continue                          # nothing to tell this row's basis by
        after = [r for d, r in ev if d > pe[i]]
        if not after:
            refs[i] = 1.0                     # anchor: filed after the last split
            continue
        cands = [float(np.prod(after[k:])) for k in range(len(after) + 1)]   # k=m -> 1.0
        f = None
        a = vals.loc[i].dropna()
        if row_ref is not None and pd.notna(row_ref.get(i)):
            if len(a) and a.iloc[0] > 0 and row_ref[i] > 0:
                f = _unambiguous(float(np.log(a.iloc[0] / row_ref[i])), cands)
            if f is None:
                continue                      # misses its own known count: left alone
                                              # (BuzzFeed FY2023: other net-income line)
        elif row_raw is not None and pd.notna(row_raw.get(i)) and row_raw[i] > 0:
            if len(a) and a.iloc[0] > 0 and abs(np.log(a.iloc[0] / row_raw[i])) <= _BASIS_TOL:
                continue                      # same basis as a count we couldn't place
        if f is None:
            pending.append((i, cands))
        else:
            refs[i] = f
    while pending:                            # newest first; repeat while rows resolve
        left = []
        for i, cands in pending:
            f = _pick_factor(vals, pe, i, refs, cands)
            if f is None:
                left.append((i, cands))
            else:
                refs[i] = f
        if len(left) == len(pending):
            break
        pending = left
    return refs


def _pick_factor(vals: pd.DataFrame, pe: pd.Series, i, refs: dict[object, float],
                 cands: list[float]) -> float | None:
    """The candidate factor that puts row `i` on the basis of the nearest newer or
    nearest older row on a known basis (sharing a column) — whichever fits closer;
    None if neither exists or the fit is ambiguous."""
    fits = []
    for side in ([j for j in refs if pe[j] >= pe[i]], [j for j in refs if pe[j] < pe[i]]):
        for j in sorted(side, key=lambda j: abs(pe[j] - pe[i])):
            m = next((float(np.log(a / (b * refs[j])))
                      for a, b in ((vals.at[i, c], vals.at[j, c]) for c in vals.columns)
                      if pd.notna(a) and pd.notna(b) and a > 0 and b > 0), None)
            if m is not None:
                fits.append(m)
                break
    best = [f for f in (_unambiguous(m, cands) for m in fits) if f is not None]
    if not best:
        return None
    # both sides fit: take the closer one
    return min(best, key=lambda f: min(abs(m + float(np.log(f))) for m in fits))


def _unambiguous(m: float, cands: list[float]) -> float | None:
    """The candidate f with |m + log f| smallest, if within 25% AND within half the
    distance to the next candidate — then the restated value can't be read as
    another basis on a later run (idempotent). FBYD — counts up ~50%/yr beside a
    1.2 split — stays put."""
    dist = [abs(m + float(np.log(f))) for f in cands]
    best = int(np.argmin(dist))
    spacing = min((abs(np.log(cands[k] / cands[best])) for k in range(len(cands)) if k != best),
                  default=np.inf)
    return cands[best] if dist[best] <= min(_BASIS_TOL, spacing / 2) else None
