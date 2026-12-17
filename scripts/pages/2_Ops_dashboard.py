"""Ops dashboard: what needs attention, pipeline, search health, coverage, weekly eval and the claim ledger."""

from ui_common import current_user, demo_mode, gate

import altair as alt                         # noqa: E402
import pandas as pd                          # noqa: E402
import streamlit as st                       # noqa: E402

from db import admin                         # noqa: E402
from ops_data import collect                 # noqa: E402

gate("SUPABASE_SECRET_KEY")


@st.cache_data(ttl=60, show_spinner="Loading…")
def load(include_synthetic, synthetic_only=False):
    return collect(admin(), include_synthetic=include_synthetic, synthetic_only=synthetic_only)


def money(x, nd=3):
    return "–" if x is None else f"${x:.{nd}f}"


def esc(text):
    return str(text).replace("$", "\\$")


st.title(":material/monitoring: Operations")
top = st.columns([4, 1, 1])
top[0].caption("Live from the Tier 1 database. Refreshes every minute; synthetic test calls hidden unless shown.")
demo = demo_mode()
synth = demo or top[1].toggle("Show synthetic", value=False)
if top[2].button("Refresh now"):
    load.clear()
D = load(synth, demo)
O = D["overview"]

# Overview ----------------------------------------------------------------------
Q = D["queue"]
c = st.columns(5)
c[0].metric("Experts in default search", O["experts_searchable"],
            help="People with at least one expert call. Discovery-call interviewees are searchable only with the "
                 f"toggle on. {O['interviewees']} interviewees · {O['transcripts']} transcripts.")
c[1].metric("Waiting for review", O["open_review"],
            help="Open by type: " + (", ".join(f"{t} {n}" for t, n in Q["by_type"].most_common()) or "none")
                 + ". By priority: " + (", ".join(f"P{p} {n}" for p, n in sorted(Q["by_priority"].items())) or "none")
                 + ". Decided so far: " + (", ".join(f"{k} {v}" for k, v in Q["decided_30d"].items()) or "none") + ".")
try:
    c[1].page_link("pages/1_Review_queue.py", label=f"{O['open_review_claims']} falsifiable · open", icon=":material/inbox:")
except Exception:    # page opened on its own, outside the multipage app
    c[1].caption(f"{O['open_review_claims']} falsifiable claims")
c[2].metric("Checkable forecasts", O["falsifiable"])
c[2].caption(f"{O['falsifiable_accepted']} confirmed by a reviewer")
c[3].metric("Questions, last 7 days", O["questions_7d"])
c[3].caption("helpful: " + ("not rated yet" if O["helpful_rate"] is None
                            else f"{O['helpful_rate']:.0%} of {O['rated']} rated"))
c[4].metric("Claude spend, 30 days", money(O["cost_30d"], 2))
c[4].caption(esc(f"{money(O['cost_per_transcript'])} per transcript · {money(O['cost_per_question'])} per question"))

# Needs attention: one line each, warnings first ----------------------------------------
att = sorted(D["attention"], key=lambda a: a[0] != "warning")
if att:
    n_warn = sum(1 for a in att if a[0] == "warning")
    n_note = len(att) - n_warn
    with st.container(border=True):
        st.markdown(f"**Needs attention** · {n_warn} warning{'' if n_warn == 1 else 's'}, "
                    f"{n_note} note{'' if n_note == 1 else 's'}")
        for level, title, detail, links in att:
            t, k = st.columns([7, 2])
            t.markdown(esc(f"{':orange[:material/warning:]' if level == 'warning' else ':blue[:material/info:]'} "
                           f"**{title}** · :gray[{detail}]"))
            for kind, target, label in links:
                if kind == "page":
                    k.page_link(target, label=label, icon=":material/arrow_forward:")
                else:                       # anchor on this page, or an outside site
                    k.markdown(f"[{label} {'↗' if kind == 'url' else '↓'}]({target if kind == 'url' else '#' + target})")

left, right = st.columns([3, 2])

# Pipeline ------------------------------------------------------------------------
STEPS = {   # short text for the table, long text for the expander
    "pipeline": ("One Drive file, start to finish",
                 "One transcript file from the Drive Inbox, start to finish. Failed = the file was quarantined or is being retried."),
    "profile": ("Writes the expert profile and tags",
                "Reads the call and writes the expert's profile: role, organisation, taxonomy tags. Failed = a validation problem; the call is sent to review."),
    "claims": ("Extracts claims, quotes, horizons",
               "Extracts the claims (facts, forecasts, estimates, opinions) with the quote and forecast horizon. Failed = a validation problem; the call is sent to review."),
    "embed": ("Search vectors for profile and claims",
              "Turns the profile and each claim into a search vector (Voyage), which is what lets search match meaning, not just words."),
    "triangulation": ("Compares claims across experts",
                      "Compares each claim with related claims from other experts: agrees, contradicts, refines. Contradictions go to the review queue as leads."),
    "forecast_check": ("Suggests accept / confirm date / skip",
                       "Judges whether a forecast is checkable and suggests accept, confirm the date, or don't score. Shown as suggestions in the review queue."),
    "expert_import": ("Reads a LinkedIn PDF or CV",
                      "Reads an uploaded LinkedIn PDF or CV and proposes profile changes. Nothing applies until an analyst approves."),
}
with left:
    st.subheader("Pipeline")
    P = D["pipeline"]
    order = ["received", "converting", "extracting", "review", "live", "quarantined", "rejected"]
    shown = [(k, P["by_state"].get(k, 0)) for k in order
             if P["by_state"].get(k, 0) or k in ("review", "live", "quarantined")]
    st.markdown("Transcripts: " + "  ".join(
        f":{'red' if k == 'quarantined' and n else 'gray'}-badge[{k} {n}]" for k, n in shown))
    st.caption(f"Arrived via Drive: {P['drive_received']} · last Drive file "
               f"{(P['last_drive_file'] or 'none yet')[:16].replace('T', ' ')} · other sources: "
               + ", ".join(f"{k} {v}" for k, v in P["by_source"].items() if k != "drive"))
    runs = P["runs_30d"]
    if runs:
        agents = sorted({a for a, _ in runs})
        st.dataframe(pd.DataFrame([{"Step": a, "OK": runs.get((a, "succeeded"), 0), "Failed": runs.get((a, "failed"), 0),
                                    "What it does": STEPS.get(a, ("", ""))[0]} for a in agents]),
                     hide_index=True, width="stretch", height=38 + 35 * len(agents),
                     column_config={"Step": st.column_config.TextColumn(width=110),
                                    "OK": st.column_config.NumberColumn(width=60),
                                    "Failed": st.column_config.NumberColumn(width=70),
                                    "What it does": st.column_config.TextColumn(width=300)})
        st.caption("Step runs, last 30 days.")
        with st.expander("What each step does, and what 'failed' means"):
            for a in agents:
                if a in STEPS:
                    st.markdown(f"**{a}** · {STEPS[a][1]}")

# Search health -----------------------------------------------------------------------
S = D["search"]
with right:
    st.subheader("Search health · 30 days")
    p50 = "–" if S["latency_p50"] is None else f"{S['latency_p50'] / 1000:.1f} s"
    p90 = "" if S["latency_p90"] is None else f" (p90 {S['latency_p90'] / 1000:.1f} s)"
    st.markdown(f"**{S['total_30d']}** questions · **{S['no_result']}** with no result · "
                f"**{S['thumbs_up']}** helpful / **{S['thumbs_down']}** not · median **{p50}**{p90}")
    if S["per_day"]:
        st.bar_chart(pd.DataFrame(sorted(S["per_day"].items()), columns=["Day", "Questions"]).set_index("Day"),
                     color="#3B6B55", height=130)
    st.caption("Search path: " + (", ".join(f"{k} {v}" for k, v in S["paths"].items()) or "no questions yet")
               + ". Anything other than 'hybrid' means one half of the search found nothing or failed."
               + (f" · {S['users_30d']} signed-in user(s)." if S["users_30d"] else ""))
    if S["recent_down"]:
        st.caption("Recent questions rated down: " + " · ".join(S["recent_down"]))

# Coverage --------------------------------------------------------------------------
C = D["coverage"]


def coverage_chart(rows, key, color):
    """Clickable horizontal bars; returns the clicked label (or None)."""
    df = pd.DataFrame(rows, columns=["Area", "Experts"])
    sel = alt.selection_point(name="pick", fields=["Area"], on="click", empty=False)
    ch = (alt.Chart(df).mark_bar(color=color, cornerRadiusEnd=3, cursor="pointer")
          .encode(x=alt.X("Experts:Q", axis=alt.Axis(tickMinStep=1, title=None)),
                  y=alt.Y("Area:N", sort="-x", title=None, axis=alt.Axis(labelLimit=240)),
                  opacity=alt.condition(sel, alt.value(1), alt.value(0.75)),
                  tooltip=["Area", "Experts"])
          .add_params(sel).properties(height=34 + 26 * len(df)))
    ev = st.altair_chart(ch, key=key, on_select="rerun", use_container_width=True)
    pts = (ev.get("selection") or {}).get("pick") or []
    return pts[0].get("Area") if pts else None


def who_panel(label):
    info = C["who"].get(label)
    if not info:
        return
    with st.container(border=True):
        st.markdown(f"**{label}** · {len(info['experts'])} expert(s)")
        for eid, nm in sorted(info["experts"].items(), key=lambda x: x[1]):
            if st.button(nm, key=f"x_{label}_{eid}", type="tertiary", icon=":material/person:"):
                st.session_state.pop("dir_preset", None)
                st.query_params["expert"] = eid
                st.switch_page("pages/5_Experts.py")
        if st.button("Open in Experts directory", key=f"open_{label}", icon=":material/groups:"):
            st.session_state["dir_preset"] = info["node_id"]
            st.switch_page("pages/5_Experts.py")


cov_l, cov_r = st.columns(2)
with cov_l:
    st.subheader("Coverage · commodities")
    st.caption(f"From expert calls only · {C['l2_covered']} of {C['l2_total']} commodities covered · click a bar for the experts")
    if C["commodities"]:
        who_panel(coverage_chart(C["commodities"], "cov_com", "#3B6B55") or "")
with cov_r:
    st.subheader("Coverage · regulations & certifications")
    st.caption("Experts per regulation or certification · click a bar for the experts")
    if C["regulations"]:
        who_panel(coverage_chart(C["regulations"], "cov_reg", "#6B8FB5") or "")

# Weekly eval ------------------------------------------------------------------------
import eval_search_tier1 as EV               # noqa: E402

st.subheader("Weekly retrieval eval")
user = current_user()
if not user:
    user = st.sidebar.text_input("Your name (recorded on each change)", value=st.session_state.get("editor", ""), key="editor")
tab_last, tab_mine = st.tabs([":material/fact_check: Latest run", ":material/edit_note: Your questions"])


def _custom(ev):
    return ((ev or {}).get("metrics") or {}).get("custom") or {}


with tab_last:
    if S["evals"]:
        e = S["evals"][0]
        m = e["metrics"]
        cu = _custom(e)
        st.markdown(f"**{e['run_at'][:10]}** · built-in questions **{e['passed']}/{e['total']}** pass"
                    + (f" · your questions **{cu['passed']}/{cu['total']}** pass" if cu.get("total") else "")
                    + f" · recall {m.get('recall_hybrid_discovery') or 0:.2f} · precision {m.get('precision_hybrid_discovery') or 0:.2f}"
                    + f" · {':green[OK]' if e['ok'] else ':red[below the bar]'}")
        st.caption("Runs every Monday 06:00 UTC on Modal, free (search only, no Claude calls). A question passes when "
                   "at least 80% of the experts it should find (up to 5) are in the top 5. ★ = your question.")
        hist, perq = st.columns(2)

        def yours(x):
            cx = _custom(x)
            return f"{cx['passed']}/{cx['total']}" if cx.get("total") else "–"
        hist.dataframe(pd.DataFrame([{"Run": x["run_at"][:10], "Passed": f"{x['passed']}/{x['total']}", "Yours": yours(x),
                                      "Recall": round(x["metrics"].get("recall_hybrid_discovery") or 0, 2),
                                      "OK": x["ok"]} for x in S["evals"]]), hide_index=True, width="stretch")
        rows = [("", r) for r in m.get("per_question", [])] + [("★ ", r) for r in cu.get("per_question", [])]
        perq.dataframe(pd.DataFrame([{"Question": mark + r["q"], "Recall": r["recall"], "Path": r.get("path"),
                                      "Missed": ", ".join(r.get("missed") or [])} for mark, r in rows]),
                       hide_index=True, width="stretch",
                       column_config={"Question": st.column_config.TextColumn(width=340)})
    else:
        st.caption("No retrieval eval recorded yet.")


@st.cache_data(ttl=60, show_spinner=False)
def _people(synthetic):
    rows = admin().table("experts").select("id,full_name,current_title,is_synthetic").is_("deleted_at", "null").execute().data
    return sorted(((r["id"], r["full_name"] + (f", {r['current_title']}" if r.get("current_title") else ""))
                   for r in rows if bool(r["is_synthetic"]) == synthetic), key=lambda x: x[1].lower())


with tab_mine:
    try:
        admin().table("eval_questions").select("id").limit(1).execute()
        table_ok = True
    except Exception:
        table_ok = False
    if not table_ok:
        st.info("Run **eval_questions.sql** in the Supabase SQL editor once to turn this on.")
    else:
        qs = EV.custom_questions(synthetic=demo)
        st.caption("Add a question people really ask, and pick the experts who should come back for it. "
                   + ("In demo mode, questions use the fictional experts and run only when you press Try now. "
                      if demo else "Every Monday's run includes the questions here and reports them next to the built-in seven. ")
                   + "Removing one stops it being run; past results stay.")
        people = _people(demo)
        label = dict(people)
        last = {r["q"]: r for r in _custom(S["evals"][0] if S["evals"] else None).get("per_question", [])}
        tried = st.session_state.get("eval_tried", {})
        for q in qs:
            r = tried.get(q["id"]) or last.get(q["query"])
            who = ", ".join(label.get(i, "?").split(",")[0] for i in q["expected_expert_ids"]) or "no experts picked"
            a, b, d = st.columns([6, 3, 1], vertical_alignment="center")
            a.markdown(f"**{q['query']}**  \n:gray[Should find: {who}]")
            if r is None:
                b.caption("not run yet")
            else:
                recall = "–" if r["recall"] is None else f"{r['recall']:.2f}"
                miss = f"  \n:gray[missed: {', '.join(r['missed'])}]" if r.get("missed") else ""
                b.markdown(f"{':green[pass]' if r['passed'] else ':red[miss]'} · recall {recall}{miss}")
            if d.button("", key=f"rm_{q['id']}", icon=":material/delete:", help="Stop running this question"):
                if user:
                    admin().table("eval_questions").update({"active": False}).eq("id", q["id"]).execute()
                    st.rerun()
                else:
                    st.error("Enter your name in the sidebar first.")
        if qs and st.button("Try now", icon=":material/play_arrow:", help="Searches every question above now and scores it. Free."):
            st.session_state["eval_tried"] = {r["id"]: r for r in EV.run_custom(qs, synthetic_only=demo)}
            st.rerun()
        with st.form("add_eval_q", clear_on_submit=True):
            nq = st.text_input("Question", placeholder="e.g. Who knows Ghana cocoa farmgate pricing?")
            picks = st.multiselect("Experts who should come back", [i for i, _ in people], format_func=lambda i: label[i])
            if st.form_submit_button("Add question", icon=":material/add:", type="primary"):
                if not user:
                    st.error("Enter your name in the sidebar first.")
                elif not nq.strip() or not picks:
                    st.error("A question and at least one expert are needed.")
                else:
                    admin().table("eval_questions").insert({"query": nq.strip(), "expected_expert_ids": picks,
                                                            "is_synthetic": demo, "created_by": user}).execute()
                    st.rerun()

# Claim ledger ------------------------------------------------------------------------
st.subheader("Claim ledger")
L = D["ledger"]
m = st.columns(5)
m[0].metric("Claims on record", L["claims"])
m[1].metric("Checkable forecasts", sum(L["by_review"].values()))
m[2].metric("Confirmed by reviewer", L["by_review"].get("accepted", 0))
m[3].metric("Due within 90 days", len(L["due"]))
m[4].metric("Outcomes recorded", L["resolved"],
            help=", ".join(f"{k} {v}" for k, v in L["outcomes"].items()) or None)
cap, link = st.columns([5, 1], vertical_alignment="center")
cap.caption("Claim kinds: " + ", ".join(f"{k} {v}" for k, v in L["by_kind"].most_common())
            + " · forecast horizons: " + ", ".join(f"{k or 'none'} {v}" for k, v in L["horizon_source"].items()))
try:
    link.page_link("pages/3_Forecast_outcomes.py", label="Outcomes", icon=":material/target:")
except Exception:
    pass
if L["due"]:
    st.dataframe(pd.DataFrame(L["due"]), hide_index=True, width="stretch",
                 column_config={"Claim": st.column_config.TextColumn(width="large")})

# Disagreements: one line --------------------------------------------------------------
K = D["links"]
if K["pairs_checked"]:
    d1, d2 = st.columns([5, 1], vertical_alignment="center")
    false_alarms = f", {K['contradictions_rejected']} false alarms" if K["contradictions_rejected"] else ""
    waiting = "" if K.get("unchecked") is None else f" · {K['unchecked']} claims waiting (checked every 15 min)"
    d1.markdown(f"**Disagreements** · {K['by_kind'].get('contradicts', 0)} found, {K['contradictions_confirmed']} confirmed, "
                f"{K['contradictions_open']} waiting{false_alarms} · {K['by_kind'].get('corroborates', 0)} agreements · "
                f"{K['pairs_checked']} pairs compared{waiting}")
    try:
        d2.page_link("pages/4_Disagreements.py", label="Review", icon=":material/compare_arrows:")
    except Exception:
        pass

# Recent errors ---------------------------------------------------------------------
if D["failures"]:
    with st.expander(f"Recent failed steps ({len(D['failures'])})"):
        st.dataframe(pd.DataFrame(D["failures"]), hide_index=True, width="stretch")
