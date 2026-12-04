"""Ops dashboard: pipeline, review queue, coverage, search health and the claim ledger."""

from ui_common import gate

import pandas as pd                          # noqa: E402
import streamlit as st                       # noqa: E402

from db import admin                         # noqa: E402
from ops_data import collect                 # noqa: E402

st.set_page_config(page_title="Ops dashboard", page_icon="📊", layout="wide")
gate("SUPABASE_SECRET_KEY")


@st.cache_data(ttl=60, show_spinner="Loading…")
def load(include_synthetic):
    return collect(admin(), include_synthetic=include_synthetic)


st.title("📊 Ops dashboard")
top = st.columns([4, 1, 1])
top[0].caption("Live from the Tier 1 database. Refreshes every minute; synthetic test calls hidden unless shown.")
synth = top[1].toggle("Show synthetic", value=False)
if top[2].button("Refresh now"):
    load.clear()
D = load(synth)
O = D["overview"]


def money(x, nd=3):
    return "–" if x is None else f"${x:.{nd}f}"


# Overview ----------------------------------------------------------------------
c = st.columns(5)
c[0].metric("Experts in default search", O["experts_searchable"],
            help="People with at least one expert call. Discovery-call interviewees are searchable only "
                 "with the toggle on.")
c[0].caption(f"{O['interviewees']} interviewees · {O['transcripts']} transcripts")
c[1].metric("Waiting for review", O["open_review"])
c[1].caption(f"{O['open_review_claims']} falsifiable claims")
c[2].metric("Checkable forecasts", O["falsifiable"])
c[2].caption(f"{O['falsifiable_accepted']} confirmed by a reviewer")
c[3].metric("Questions, last 7 days", O["questions_7d"])
c[3].caption("helpful: " + ("not rated yet" if O["helpful_rate"] is None
                            else f"{O['helpful_rate']:.0%} of {O['rated']} rated"))
c[4].metric("Claude spend, 30 days", money(O["cost_30d"], 2))
c[4].caption(f"{money(O['cost_per_transcript'])} per transcript · {money(O['cost_per_question'])} per question")

# Needs attention ---------------------------------------------------------------
st.subheader("Needs attention")
for level, title, detail in D["attention"]:
    (st.warning if level == "warning" else st.info)(f"**{title}**  \n{detail}")

left, right = st.columns(2)

# Pipeline ------------------------------------------------------------------------
with left:
    st.subheader("Pipeline")
    P = D["pipeline"]
    order = ["received", "converting", "extracting", "review", "live", "quarantined", "rejected"]
    st.dataframe(pd.DataFrame([{"State": s, "Transcripts": P["by_state"].get(s, 0)} for s in order
                               if P["by_state"].get(s, 0) or s in ("review", "live", "quarantined")]),
                 hide_index=True, width="stretch")
    st.caption(f"Arrived via Drive: {P['drive_received']} · last Drive file "
               f"{(P['last_drive_file'] or 'none yet')[:16].replace('T', ' ')} · other sources: "
               + ", ".join(f"{k} {v}" for k, v in P["by_source"].items() if k != "drive"))
    runs = P["runs_30d"]
    if runs:
        agents = sorted({a for a, _ in runs})
        st.dataframe(pd.DataFrame([{"Step": a, "Succeeded": runs.get((a, "succeeded"), 0),
                                    "Failed": runs.get((a, "failed"), 0)} for a in agents]),
                     hide_index=True, width="stretch")
        st.caption("Step runs, last 30 days. A 'failed' profile or claims step includes validation "
                   "failures sent to review.")

# Review queue ----------------------------------------------------------------------
with right:
    st.subheader("Review queue")
    Q = D["queue"]
    st.dataframe(pd.DataFrame([{"Type": t, "Open": n} for t, n in Q["by_type"].most_common()] or
                              [{"Type": "-", "Open": 0}]), hide_index=True, width="stretch")
    st.caption("By priority: " + (", ".join(f"P{p}: {n}" for p, n in sorted(Q["by_priority"].items())) or "none open")
               + " · decided so far: " + (", ".join(f"{k} {v}" for k, v in Q["decided_30d"].items()) or "none"))
    try:
        st.page_link("pages/1_Review_queue.py", label="Open the review queue →", icon="✅")
    except Exception:   # page opened on its own, outside the multipage app
        st.caption("Open **Review queue** from the sidebar.")

left, right = st.columns(2)

# Coverage --------------------------------------------------------------------------
with left:
    C = D["coverage"]
    st.subheader("Coverage · experts per commodity")
    st.caption(f"From expert calls only · {C['l2_covered']} of {C['l2_total']} commodities covered")
    if C["commodities"]:
        st.bar_chart(pd.DataFrame(C["commodities"], columns=["Commodity", "Experts"]).set_index("Commodity"),
                     horizontal=True, height=40 + 28 * len(C["commodities"]))
    if C["regulations"]:
        st.caption("Regulations & certifications: " + " · ".join(f"{k} {v}" for k, v in C["regulations"]))

# Search health -----------------------------------------------------------------------
with right:
    S = D["search"]
    st.subheader("Search health · last 30 days")
    m = st.columns(4)
    m[0].metric("Questions", S["total_30d"])
    m[1].metric("No result", S["no_result"])
    m[2].metric("👍 / 👎", f"{S['thumbs_up']} / {S['thumbs_down']}")
    m[3].metric("Search time p50", "–" if S["latency_p50"] is None else f"{S['latency_p50'] / 1000:.1f} s",
                help=None if S["latency_p90"] is None else f"p90 {S['latency_p90'] / 1000:.1f} s")
    if S["per_day"]:
        st.bar_chart(pd.DataFrame(sorted(S["per_day"].items()), columns=["Day", "Questions"]).set_index("Day"),
                     height=160)
    st.caption("Search path: " + (", ".join(f"{k} {v}" for k, v in S["paths"].items()) or "no questions yet")
               + ". Anything other than 'hybrid' means one half of the search found nothing or failed.")
    if S["recent_down"]:
        st.caption("Recent 👎 questions: " + " · ".join(S["recent_down"]))
    if S["users_30d"]:
        st.caption(f"{S['users_30d']} signed-in user(s) asked questions in the last 30 days.")
    if S["evals"]:
        e = S["evals"][0]
        m = e["metrics"]
        st.markdown(f"**Weekly retrieval eval** ({e['run_at'][:10]}): {e['passed']}/{e['total']} questions pass "
                    f"{'✅' if e['ok'] else '⚠️'} · recall {m.get('recall_hybrid_discovery', 0):.2f} · "
                    f"precision {m.get('precision_hybrid_discovery', 0):.2f}")
        with st.expander("Eval history and per-question results"):
            st.dataframe(pd.DataFrame([{"Run": x["run_at"][:10], "Passed": f"{x['passed']}/{x['total']}",
                                        "Recall": round(x["metrics"].get("recall_hybrid_discovery") or 0, 2),
                                        "OK": x["ok"]} for x in S["evals"]]), hide_index=True, width="stretch")
            st.dataframe(pd.DataFrame(m.get("per_question", [])), hide_index=True, width="stretch")
    else:
        st.caption("No retrieval eval recorded yet.")

# Claim ledger ------------------------------------------------------------------------
st.subheader("Claim ledger")
L = D["ledger"]
m = st.columns(4)
m[0].metric("Claims on record", L["claims"])
m[1].metric("Checkable forecasts", sum(L["by_review"].values()))
m[2].metric("Confirmed by reviewer", L["by_review"].get("accepted", 0))
m[3].metric("Due within 90 days", len(L["due"]))
st.caption("Claim kinds: " + ", ".join(f"{k} {v}" for k, v in L["by_kind"].most_common())
           + " · forecast horizons: " + ", ".join(f"{k or 'none'} {v}" for k, v in L["horizon_source"].items()))
if L["due"]:
    st.dataframe(pd.DataFrame(L["due"]), hide_index=True, width="stretch",
                 column_config={"Claim": st.column_config.TextColumn(width="large")})

# Recent errors ---------------------------------------------------------------------
if D["failures"]:
    with st.expander(f"Recent failed steps ({len(D['failures'])})"):
        st.dataframe(pd.DataFrame(D["failures"]), hide_index=True, width="stretch")
