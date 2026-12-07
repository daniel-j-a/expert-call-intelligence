"""Disagreements: where experts contradict each other, found by the disagreement check."""

from ui_common import current_user, demo_mode, gate

import streamlit as st                     # noqa: E402

from db import admin                        # noqa: E402
from link_ops import decide_link, list_links   # noqa: E402
import review_ops as R                      # noqa: E402
import undo_ui                              # noqa: E402

gate("SUPABASE_SECRET_KEY")

st.title(":material/compare_arrows: Disagreements")
st.caption("Claims from different experts that can't both be true. A real disagreement is a lead: "
           "material for an Opinion Note, or the question for the next expert call.")

db = admin()
reviewer = current_user()
if not reviewer:
    reviewer = st.sidebar.text_input("Your name (recorded on each decision)",
                                     value=st.session_state.get("reviewer", ""), key="reviewer")
demo = demo_mode()
show_synth = demo or st.sidebar.checkbox("Include synthetic test calls", value=False)
view = st.sidebar.radio("Show", ["To review", "Confirmed", "False alarms", "Agreements"])
STATES = {"To review": ("pending", "in_review"), "Confirmed": ("accepted",), "False alarms": ("rejected",),
          "Agreements": ("pending", "accepted")}
KINDS = ("corroborates", "refines") if view == "Agreements" else ("contradicts",)

try:
    links = list_links(db, kinds=KINDS, states=STATES[view], include_synthetic=show_synth, synthetic_only=demo)
except Exception as e:
    if "claim_links" in str(e):
        st.error("The claim_links table doesn't exist yet: run tier1_triangulation.sql in Supabase.")
        st.stop()
    raise

def show_recent():
    st.divider()
    st.subheader("Recent decisions")
    st.caption("Undo puts a disagreement back in the 'To review' list.")
    undo_ui.recent_tabs(db, reviewer, key="d", limit=20)


if st.session_state.get("flash"):
    st.success(st.session_state.pop("flash"))
undo_ui.banner(db)
if not links:
    st.info("Nothing here yet." + ("" if show_synth else " Synthetic test calls are hidden."))
    show_recent()
    st.stop()
if view == "To review" and not reviewer:
    st.info("Enter your name in the sidebar to confirm or reject.")

ICON = {"contradicts": ":material/bolt:", "corroborates": ":material/handshake:", "refines": ":material/zoom_in:"}


def side(col, c):
    e = c["expert"]
    col.markdown(f"**{e.get('full_name', 'Unknown')}**  \n{e.get('current_title') or ''}")
    col.caption(f"Call {c['call']} · said {c.get('said_on') or '?'} · {c['kind']}"
                + (f" · {c['polarity']}" if c.get("polarity") else "")
                + (f" · resolves by {c['horizon_end']}" if c.get("horizon_end") else ""))
    col.markdown(c["claim_text"])
    if c.get("verbatim_span"):
        col.markdown(f"> {c['verbatim_span'][:400]}")


st.caption(f"{len(links)} shown, grouped by the two experts, most confident first. Disagreements "
           "below 0.5 confidence are closed automatically as false alarms (undo on the Review queue page).")


def card(l):
    conf = float(l["confidence"] or 0)
    title = (f"{ICON.get(l['kind'], '')} {conf:.2f} · {l['a']['claim_text'][:90]}")
    with st.expander(title, expanded=False):
        a, b = st.columns(2)
        side(a, l["a"])
        side(b, l["b"])
        st.markdown(f"**Why ({l['kind']}, confidence {conf:.2f}):** {l.get('rationale') or '-'}")
        if l.get("settle_by"):
            st.markdown(f"**What would settle it:** {l['settle_by']}")
        if l["review_state"] in ("accepted", "rejected"):
            st.caption(f"{l['review_state']} by {l.get('reviewed_by') or '?'} on {(l.get('reviewed_at') or '')[:10]}")
        if view == "To review":
            note = st.text_input("Note (optional)", key=f"n_{l['id']}")
            x, y = st.columns(2)
            if x.button("Real disagreement", key=f"a_{l['id']}", type="primary", icon=":material/check:", disabled=not reviewer):
                decide_link(db, l, "accept", reviewer, note)
                undo_ui.remember([("claim_link", l["id"])], "Confirmed as a real disagreement.")
                st.rerun()
            if y.button("False alarm", key=f"r_{l['id']}", icon=":material/close:", disabled=not reviewer,
                        help="E.g. different region or period; search stops mentioning it"):
                decide_link(db, l, "reject", reviewer, note)
                undo_ui.remember([("claim_link", l["id"])], "Marked as a false alarm.")
                st.rerun()
        elif l["review_state"] in ("accepted", "rejected"):
            if st.button("Undo: back to review", key=f"u_{l['id']}", icon=":material/undo:", disabled=not reviewer,
                         help="Put it back in the 'To review' list"):
                R.undo(db, "claim_link", l["id"])
                st.session_state.flash = "Back in the 'To review' list."
                st.rerun()


groups = {}
for l in links:
    names = tuple(sorted([l["a"]["expert"].get("full_name") or "?", l["b"]["expert"].get("full_name") or "?"]))
    groups.setdefault(names, []).append(l)
order = sorted(groups.items(), key=lambda kv: -max(float(x["confidence"] or 0) for x in kv[1]))
shown = 0
for (n1, n2), ls in order:
    if shown >= 60:
        break
    st.markdown(f"#### {n1} vs {n2} · {len(ls)}")
    if view == "To review" and len(ls) > 1:
        x, y, _ = st.columns([2, 2, 4])
        key = f"{n1}|{n2}"
        if x.button(f"All {len(ls)} real", key=f"ga_{key}", disabled=not reviewer):
            for l in ls:
                decide_link(db, l, "accept", reviewer, "bulk: whole group")
            undo_ui.remember([("claim_link", l["id"]) for l in ls], f"{len(ls)} confirmed as real disagreements.")
            st.rerun()
        if y.button(f"All {len(ls)} false alarms", key=f"gr_{key}", disabled=not reviewer):
            for l in ls:
                decide_link(db, l, "reject", reviewer, "bulk: whole group")
            undo_ui.remember([("claim_link", l["id"]) for l in ls], f"{len(ls)} marked as false alarms.")
            st.rerun()
    for l in ls:
        card(l)
        shown += 1
if len(links) > shown:
    st.caption(f"Showing {shown} of {len(links)}.")

show_recent()
