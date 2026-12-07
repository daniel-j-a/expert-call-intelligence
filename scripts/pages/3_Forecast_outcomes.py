"""Forecast outcomes: record whether confirmed forecasts held once their horizon has passed."""

from ui_common import current_user, demo_mode, gate

import pandas as pd                        # noqa: E402
import streamlit as st                     # noqa: E402

from db import admin                        # noqa: E402
from groups import commodity_labels, group_items   # noqa: E402
import outcome_sources as OS                # noqa: E402
from resolution_ops import (BASELINE_KINDS, BASELINE_LABEL, OUTCOME_LABEL, OUTCOMES,   # noqa: E402
                            SCORE, TOLERANCE_RULES, TOLERANCE_VERSION, forecasts, resolve, summary, undo)

gate("SUPABASE_SECRET_KEY")

st.title(":material/target: Forecast outcomes")
st.caption("Check confirmed forecasts against what happened once their horizon has passed. "
           "Internal only: track records are never shown to clients or experts as numbers.")

db = admin()
resolver = current_user()
if not resolver:
    resolver = st.sidebar.text_input("Your name (recorded on each outcome)",
                                     value=st.session_state.get("resolver", ""), key="resolver")
demo = demo_mode()
show_synth = demo or st.sidebar.checkbox("Include synthetic test calls", value=False,
                                         help="Synthetic calls have forecasts already past due, for practice.")

try:
    F = forecasts(db, include_synthetic=show_synth, synthetic_only=demo)
except Exception as e:                      # table not created yet
    if "claim_resolutions" in str(e):
        st.error("The claim_resolutions table doesn't exist yet: run tier1_resolutions.sql in Supabase.")
        st.stop()
    raise
S = summary(F["resolved"])

c = st.columns(5)
c[0].metric("Due to check", len(F["due"]))
c[1].metric("Past due, needs review first", len(F["blocked"]))
c[2].metric("Due in the next 90 days", len(F["upcoming"]))
c[3].metric("Resolved", S["resolved"])
c[4].metric("Held (internal)", "–" if S["hit_rate"] is None else f"{S['hit_rate']:.0%}",
            help="Average score over scored outcomes: held 1, partially held 0.5, failed 0. "
                 "Internal only, and meaningless until there are many outcomes.")

if st.session_state.get("flash"):
    st.success(st.session_state.pop("flash"))

_all_claims = F["due"] + F["blocked"] + F["upcoming"] + F["resolved"]
_topics = commodity_labels(db, [c["id"] for c in _all_claims])
GROUPERS = {
    "Commodity": lambda c: _topics.get(c["id"]),
    "Expert": lambda c: c["expert"].get("full_name") or "Unknown expert",
    "Month due": lambda c: (c["horizon_end"] or "")[:7] or "No date",
    "None": lambda c: "All",
}
by = st.segmented_control("Group by", list(GROUPERS), default="Commodity", key="fc_group",
                          help="Arranges every list below the same way.") or "None"
grp = GROUPERS[by]


def grouped(claims):
    """[(heading or None, claims)] in group order; one unlabelled group when not grouping."""
    if by == "None":
        return [(None, claims)]
    return [(f"{name} · {len(cs)}", cs) for name, cs in group_items(claims, grp)] if by != "Month due" else \
        [(f"{name} · {len(cs)}", cs) for name, cs in sorted(group_items(claims, grp), key=lambda kv: kv[0])]


def done(msg):
    st.session_state.flash = msg
    st.rerun()


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def _prices():
    """Latest World Bank Pink Sheet prices; cached for six hours."""
    return OS.pink_sheet()


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def _fx():
    """GBP/USD monthly averages (Bank of England, FRED as fallback); only fetched for GBP forecasts."""
    return OS.usd_per_gbp()


def who(c):
    e = c["expert"]
    return (f"**{e.get('full_name', 'Unknown expert')}**{', ' + e['current_title'] if e.get('current_title') else ''}"
            f" · call {c['call']}{' · synthetic' if c['is_synthetic'] else ''} · said {c.get('observed_at') or '?'}"
            f" · resolves by **{c['horizon_end']}** ({c['horizon_source']}) · {c.get('polarity') or ''}")


with st.expander(f"Tolerance rules ({TOLERANCE_VERSION})"):
    st.dataframe(pd.DataFrame(TOLERANCE_RULES, columns=["Claim shape", "Held", "Partially held", "Failed"]),
                 hide_index=True, width="stretch")
    st.caption("Fixed before any scoring. Apply them mechanically: don't soften a miss because the reasoning "
               "was sound, and don't credit a lucky hit the claim didn't predict. Hedged claims are still "
               "scored; their polarity is kept alongside. Score the baseline with the same rule.")

# Due ---------------------------------------------------------------------------------
st.subheader("Due to check")
if not resolver:
    st.info("Enter your name in the sidebar to record outcomes.")
if not F["due"]:
    st.success("Nothing due. Confirmed forecasts appear here the day after their horizon ends.")
for heading, _cs in grouped(F["due"]):
    if heading:
        st.markdown(f"#### {heading}")
    for c in _cs:
        with st.expander(f"{c['horizon_end']} · {c['expert'].get('full_name', '?')} · {c['claim_text'][:100]}"):
            st.markdown(who(c))
            st.markdown(f"**Forecast:** {c['claim_text']}")
            if c.get("verbatim_span"):
                st.markdown(f"> {c['verbatim_span']}")
            if c.get("quantity_value") is not None:
                st.caption(f"Stated quantity: {c['quantity_value']} {c.get('quantity_unit') or ''} "
                           f"{('(' + c['quantity_basis'] + ')') if c.get('quantity_basis') else ''}")
            rule = OS.rule_for(c["claim_text"])
            if rule:
                st.markdown("**Check against public data**")
                st.caption(f"{rule['says']}. Source: World Bank Pink Sheet (free, monthly averages).")
                if st.button("Check against World Bank data", key=f"chk_{c['id']}", icon=":material/query_stats:"):
                    with st.spinner("Fetching the latest prices…"):
                        try:
                            st.session_state[f"prop_{c['id']}"] = OS.evaluate(rule, _prices(), _fx() if rule['unit'] == 'GBP/t' else {})
                        except Exception as err:
                            st.error(f"Couldn't fetch the data: {type(err).__name__}: {str(err)[:150]}")
                prop = st.session_state.get(f"prop_{c['id']}")
                if prop:
                    ev = prop["evidence"]
                    st.markdown(f"**Proposed outcome: {OUTCOME_LABEL[prop['outcome']]}** · {prop['observed']}")
                    st.caption(prop["note"])
                    if ev.get("series"):
                        st.altair_chart(OS.chart(ev), use_container_width=True)
                    st.caption("A proposal from the data, scored by the fixed tolerance rules. It isn't saved until you record it."
                               + ("" if resolver else " **To record it, type your name in the sidebar and press Enter.**"))
                    if st.button("Record this outcome", key=f"rec_{c['id']}", type="primary", icon=":material/save:",
                                 disabled=not resolver):
                        try:
                            resolve(db, c, {"outcome": prop["outcome"], "tolerance_note": prop["tolerance_note"],
                                            "baseline_kind": "none", "method": "external_data",
                                            "evidence": {**ev, "note": prop["note"]}}, resolver)
                            st.session_state.pop(f"prop_{c['id']}", None)
                            done(f"Saved: {OUTCOME_LABEL[prop['outcome']]}")
                        except ValueError as err:
                            st.error(str(err))
                st.markdown("**Or record it by hand**")
            with st.form(f"r_{c['id']}"):
                outcome = st.radio("Outcome", OUTCOMES, format_func=OUTCOME_LABEL.get, horizontal=True, index=None)
                tol = st.text_input("Rule applied", placeholder="e.g. Direction: EU palm oil imports fell 7% y/y, so held")
                a, b = st.columns([2, 1])
                url = a.text_input("Source link")
                obs = b.text_input("Observed value", placeholder="e.g. 4.1 MMT")
                note = st.text_area("What happened (for someone checking later)", height=70)
                st.markdown("**Consensus at the time of the call** (did the expert beat it?)")
                x, y, z = st.columns(3)
                bk = x.selectbox("Baseline", BASELINE_KINDS, format_func=BASELINE_LABEL.get)
                bv = y.number_input("Baseline value (if numeric)", value=None, step=0.01)
                bo = z.selectbox("Baseline outcome, same rule", [None] + list(SCORE),
                                 format_func=lambda o: "–" if o is None else OUTCOME_LABEL[o])
                save = st.form_submit_button("Save outcome", type="primary", icon=":material/save:", disabled=not resolver)
            if save:
                form = {"outcome": outcome, "tolerance_note": tol, "baseline_kind": bk, "baseline_value": bv,
                        "baseline_outcome": bo, "evidence": {"source_url": url.strip(), "observed_value": obs.strip(),
                                                             "note": note.strip()}}
                try:
                    r = resolve(db, c, form, resolver)
                    done(f"Saved: {OUTCOME_LABEL[r['outcome']]}"
                         + ("" if r["beat_baseline"] is None else f" · beat baseline {float(r['beat_baseline']):.1f}"))
                except ValueError as err:
                    st.error(str(err))

# Blocked ------------------------------------------------------------------------------
if F["blocked"]:
    st.subheader("Past due, but not ready to score")
    st.caption("Confirm these in the review queue first: accept the forecast and tick 'Horizon confirmed' "
               "once the end date is right. Inferred horizons are never scored.")
    for heading, cs in grouped(F["blocked"]):
        if heading:
            st.markdown(f"**{heading}**")
        st.dataframe(pd.DataFrame([{"Resolves by": c["horizon_end"], "Expert": c["expert"].get("full_name"),
                                    "Call": c["call"], "Why not yet": "; ".join(c["blockers"]),
                                    "Forecast": c["claim_text"]} for c in cs]),
                     hide_index=True, width="stretch", column_config={"Forecast": st.column_config.TextColumn(width=760), "Why not yet": st.column_config.TextColumn(width=320)})
    try:
        st.page_link("pages/1_Review_queue.py", label="Open the review queue →", icon=":material/inbox:")
    except Exception:
        pass

# Upcoming -----------------------------------------------------------------------------
if F["upcoming"]:
    st.subheader("Coming up (next 90 days)")
    for heading, cs in grouped(F["upcoming"]):
        if heading:
            st.markdown(f"**{heading}**")
        st.dataframe(pd.DataFrame([{"Resolves by": c["horizon_end"], "Expert": c["expert"].get("full_name"),
                                    "Call": c["call"], "Horizon": c["horizon_source"], "Reviewed": c["review_state"],
                                    "Forecast": c["claim_text"]} for c in cs]),
                     hide_index=True, width="stretch", column_config={"Forecast": st.column_config.TextColumn(width=760)})

# Resolved -----------------------------------------------------------------------------
if F["resolved"]:
    st.subheader("Resolved")
    if S["with_baseline"]:
        st.caption(f"{S['with_baseline']} outcome(s) have a baseline; beat it on average by "
                   f"{S['beat_baseline_rate']:.2f} (0 = no better than consensus, 1 = right where consensus was wrong).")
    for heading, cs in grouped(F["resolved"]):
        if heading:
            st.markdown(f"#### {heading}")
        for c in cs:
            r = c["resolution"]
            with st.expander(f"{OUTCOME_LABEL[r['outcome']]} · {c['expert'].get('full_name', '?')} · {c['claim_text'][:90]}"):
                st.markdown(who(c))
                st.markdown(f"**Forecast:** {c['claim_text']}")
                ev = r.get("evidence") or {}
                st.markdown(f"**Outcome:** {OUTCOME_LABEL[r['outcome']]}"
                            + ("" if r["score"] is None else f" (score {float(r['score']):.1f})")
                            + f" · rule: {r.get('tolerance_note') or '-'}")
                if ev.get("observed_value") or ev.get("source_url"):
                    url = (ev.get("source_url") or "").split(" · ")
                    links = " · ".join(f"[{ev.get('source_name') or 'source'}]({u})" if i == 0 else f"[GBP/USD, FRED]({u})"
                                       for i, u in enumerate(url) if u.startswith("http")) or (ev.get("source_url") or "-")
                    st.markdown(f"Observed: {ev.get('observed_value') or '-'} · source: {links}")
                if ev.get("series"):
                    st.altair_chart(OS.chart(ev), use_container_width=True)
                    st.caption("Line: monthly average price. Dashed red: the forecast's threshold. Shaded: the months it was checked over.")
                if ev.get("note"):
                    st.caption(ev["note"])
                if r.get("baseline_kind"):
                    st.caption(f"Baseline: {BASELINE_LABEL.get(r['baseline_kind'])}"
                               + ("" if r.get("baseline_value") is None else f" ({r['baseline_value']})")
                               + ("" if r["baseline_score"] is None else f", scored {float(r['baseline_score']):.1f}")
                               + ("" if r["beat_baseline"] is None else f" · beat baseline {float(r['beat_baseline']):.1f}"))
                st.caption(f"Resolved {r['resolved_on']} by {r.get('reviewed_by') or '?'} · {r['method']}")
                if st.button("Undo (back to due)", icon=":material/undo:", key=f"u_{c['id']}", disabled=not resolver):
                    undo(db, c["id"])
                    done("Outcome removed; the forecast is due again.")
