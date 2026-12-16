"""One-time fill: SEC cover-page share counts for symbols with a non-standard split factor (fix list §36).

From now on every EDGAR fetch stores each company's cover counts
(`EdgarFinancials._write` -> `data_layer/sec_cover_shares.write`), from the
company-facts response it already reads. This fills `financials.db`
`sec_cover_shares` once for the companies whose stored split events can use it
(a non-standard factor: a spin-off or a split + spin-off), so `split_events` can
be rebuilt before their next EDGAR fetch. One small SEC request per company (the
company-concept API: this one field only), paced under SEC's 10 a second.

The table is new, so nothing existing is changed and no backup is taken.

    python -m scripts.fetch_sec_cover_shares --dry-run   # list the companies only
    python -m scripts.fetch_sec_cover_shares
"""

from __future__ import annotations

import argparse
import time

import pandas as pd

from config import secrets, settings
from core.database import Database
from core.net import configure_tls
from data_layer import sec_cover_shares, split_events

URL = ("https://data.sec.gov/api/xbrl/companyconcept/CIK{cik:010d}/dei/"
       f"{sec_cover_shares.CONCEPT}.json")
PAUSE_S = 0.15


def targets() -> dict[int, list[str]]:
    """{CIK: [symbols]} of symbols with a stored non-standard split factor."""
    with Database(settings.OHLCV_DB) as db:
        ev = db.query(f"SELECT symbol, ratio FROM {split_events.TABLE}")
    syms = sorted(set(ev.loc[~ev["ratio"].map(split_events.is_standard), "symbol"]))
    with Database(settings.SYMBOLS_DB) as db:
        s = db.query("SELECT symbol, cik FROM symbols WHERE cik IS NOT NULL")
    s = s[s["symbol"].isin(syms)]
    out: dict[int, list[str]] = {}
    for sym, cik in zip(s["symbol"], s["cik"]):
        out.setdefault(int(cik), []).append(sym)
    return out


def main() -> None:
    p = argparse.ArgumentParser(description="One-time fill of SEC cover-page share counts")
    p.add_argument("--dry-run", action="store_true", help="list the companies only")
    args = p.parse_args()
    tg = targets()
    print(f"{len(tg)} companies ({sum(map(len, tg.values()))} symbols)")
    if args.dry_run:
        return
    configure_tls()
    import requests

    frames, none, failed = [], 0, []
    for i, (cik, syms) in enumerate(sorted(tg.items()), 1):
        try:
            r = requests.get(URL.format(cik=cik), headers={"User-Agent": secrets.SEC_USER_AGENT},
                             timeout=30)
            if r.status_code == 404:
                none += 1
            else:
                r.raise_for_status()
                pts = r.json().get("units", {}).get("shares")
                for sym in syms:
                    f = sec_cover_shares.from_points(sym, pts)
                    (frames.append(f) if not f.empty else None)
        except Exception as exc:   # one company failing must not stop the fill
            failed.append(f"{cik}: {exc}")
        if i % 100 == 0:
            print(f"  {i}/{len(tg)}", flush=True)
        time.sleep(PAUSE_S)
    with Database(settings.FINANCIALS_DB) as db:
        n = sec_cover_shares.write(db, frames)
    got = pd.concat(frames)["symbol"].nunique() if frames else 0
    print(f"{n} cover counts for {got} symbols written; no field for {none} companies; "
          f"{len(failed)} failed")
    for f in failed[:20]:
        print("  ", f)


if __name__ == "__main__":
    main()
