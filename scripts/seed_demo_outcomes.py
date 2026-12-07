#!/usr/bin/env python3
"""
Demo outcomes for the Forecast outcomes page: some of the fictional experts' price forecasts have
reached their horizon, so they are checked against real public data (World Bank Pink Sheet; GBP
conversion from FRED). Synthetic claims only. No Claude calls.

  - the six forecasts with a rule (outcome_sources.RULES) are accepted as forecasts
    (reviewer 'demo-seed') so they are ready to score
  - four are resolved from the data; the other two are left due, so the 'Check against data'
    button can be tried live on the page

Safe to re-run: resolutions it made are replaced.

Usage: python3 scripts/seed_demo_outcomes.py
"""

from llm import load_env

load_env()

from db import admin                            # noqa: E402
import outcome_sources as O                     # noqa: E402
import resolution_ops as RO                     # noqa: E402
import review_ops as R                          # noqa: E402
from ops_data import _all                       # noqa: E402

SEED = "demo-seed (World Bank data)"
RESOLVE = ("London cocoa futures will be above 6,000 pounds", "London cocoa futures will fall below 4,000 pounds",
           "Crude palm kernel oil will be above 2,100", "The palm olein discount to soybean oil will narrow to below 50 US dollars a tonne by the end of Q2")


def main():
    db = admin()
    trans = {t["id"]: t for t in _all(db.table("transcripts").select("id,is_synthetic"))}
    # synthetic only
    syn = {t["id"] for t in trans.values() if t["is_synthetic"]}
    all_c = _all(db.table("claims").select("id,transcript_id,claim_text,review_state,horizon_source,horizon_end")
                 .eq("is_falsifiable", True).neq("review_state", "rejected"))
    claims = [c for c in all_c if c["transcript_id"] in syn and O.rule_for(c["claim_text"])]
    print(f"{len(claims)} synthetic forecast(s) with a data rule")

    # accept them as forecasts, through the review queue so the record is consistent
    items = {i["item_id"]: i for i in R.open_queue(db, "claim")}
    for c in claims:
        if c["review_state"] != "accepted" and c["id"] in items:
            R.decide_claim(db, items[c["id"]], "accept", "demo-seed", "demo data: ready to score")
        elif c["review_state"] != "accepted":
            db.table("claims").update({"review_state": "accepted", "reviewed_by": "demo-seed"}).eq("id", c["id"]).execute()

    ps, fx = O.pink_sheet(), O.usd_per_gbp()
    fresh = {c["id"]: c for c in R_forecasts(db)}
    for c in claims:
        db.table("claim_resolutions").delete().eq("claim_id", c["id"]).eq("reviewed_by", SEED).execute()
        if not c["claim_text"].startswith(RESOLVE):
            print(f"  left due: {c['claim_text'][:70]}")
            continue
        claim = fresh[c["id"]]
        r = O.evaluate(O.rule_for(c["claim_text"]), ps, fx)
        row = RO.resolve(db, claim, {
            "outcome": r["outcome"], "tolerance_note": r["tolerance_note"], "baseline_kind": "none", "method": "external_data",
            "evidence": {**r["evidence"], "note": r["note"]}}, SEED)
        print(f"  {r['outcome']:15} {r['observed']} | {c['claim_text'][:60]}")


def R_forecasts(db):
    F = RO.forecasts(db, include_synthetic=True)
    return F["due"] + F["blocked"] + F["upcoming"] + F["resolved"]


if __name__ == "__main__":
    main()
