"""Price grid across flexible dates. Only dates that were really searched are shown; everything else is labelled, never invented."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Optional

import pandas as pd


def date_axes(s, dep_date: date, ret_date: Optional[date]) -> tuple:
    before = s.flex_before if s.flex_before >= 0 else s.flex_days
    after = s.flex_after if s.flex_after >= 0 else s.flex_days
    outs = [dep_date + timedelta(days=k) for k in range(-before, after + 1)]
    rets = [ret_date + timedelta(days=k) for k in range(-before, after + 1)] if ret_date else []
    outs = [d for d in outs if d >= date.today()]
    rets = [d for d in rets if d >= date.today()]
    return outs, rets


def valid_pairs(s, outs: list, rets: list) -> list:
    """Date combinations that make sense: return after departure and inside your min/max trip length."""
    return [(d, r) for d in outs for r in rets if r > d and s.min_trip_days <= (r - d).days <= s.max_trip_days]


def build_grid(scored: list, outs: list, rets: list, searched_out: set, searched_ret: set, metric: str = "actual", searched_pairs=None) -> tuple:
    """Returns (long_df, summary). long_df: one row per date pair with value and status:
    'result' | 'no result' (searched, nothing valid) | 'not searched'."""
    val = (lambda sc: sc.actual_total) if metric == "actual" else (lambda sc: sc.effective)
    best = {}
    for sc in scored:
        o, r = sc.dates
        if (o, r) not in best or val(sc) < val(best[(o, r)]):
            best[(o, r)] = sc
    rows = []
    pairs = [(d, None) for d in outs] if not rets else [(d, r) for d in outs for r in rets if r > d]
    for d, r in pairs:
        sc = best.get((d, r))
        searched = ((d, r) in searched_pairs) if searched_pairs is not None else ((d in searched_out) and (r is None or r in searched_ret))
        rows.append({"out": d, "ret": r, "value": val(sc) if sc else None, "actual": sc.actual_total if sc else None,
                     "effective": sc.effective if sc else None, "hours": sc.hours if sc else None, "complete": sc.complete if sc else None,
                     "status": "result" if sc else ("no result" if searched else "not searched"), "itinerary_id": sc.itinerary.id if sc else None})
    df = pd.DataFrame(rows)
    summary = {}
    got = df[df["status"] == "result"] if not df.empty else df
    if not got.empty:
        cheapest = got.loc[got["actual"].idxmin()]
        bestc = got.loc[got["effective"].idxmin()]
        summary = {"cheapest_out": cheapest["out"], "cheapest_ret": cheapest["ret"], "cheapest_actual": cheapest["actual"],
                   "best_out": bestc["out"], "best_ret": bestc["ret"], "best_effective": bestc["effective"], "best_actual": bestc["actual"],
                   "spread": float(got["actual"].max() - got["actual"].min()), "n_results": len(got), "n_pairs": len(df)}
        cheap_by_out = got.groupby("out")["actual"].min()
        summary["cheapest_departure_date"] = cheap_by_out.idxmin()
        if got["ret"].notna().any():
            summary["cheapest_return_date"] = got.groupby("ret")["actual"].min().idxmin()
    return df, summary
