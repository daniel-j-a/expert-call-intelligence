"""
The 'Undo' bits shared by the Review queue, Disagreements and Forecast pages.

  remember(pairs, message)   after a decision: stash what to undo and what to say
  banner(db, embed)          at the top of the page: the message and an Undo button
  recent_panel(db, ...)      list of recent decisions with an Undo button on each
"""

import streamlit as st

import review_ops as R

KEY = "_last_action"


def remember(pairs, message):
    """pairs: [(item_type, item_id)] decided just now."""
    st.session_state[KEY] = {"pairs": list(pairs), "message": message}


def banner(db, embed=None):
    last = st.session_state.get(KEY)
    if not last:
        return
    a, b = st.columns([6, 1], vertical_alignment="center")
    a.success(last["message"], icon=":material/check_circle:")
    if b.button("Undo", key="undo_last", icon=":material/undo:", help="Put these back where they were"):
        n = sum(1 for t, i in last["pairs"] if R.undo(db, t, i, embed))
        st.session_state.pop(KEY, None)
        st.session_state["flash"] = f"Undone: {n} item(s) are back in the queue."
        st.rerun()


def recent_tabs(db, reviewer, embed=None, limit=30, key="recent", auto_caption=None):
    """'By people' and 'Automatic' tabs of recent decisions, from a single query."""
    rows = R.recent_decisions(db, limit * 3)
    is_auto = lambda r: (r.get("assigned_to") or "").startswith("auto:")    # noqa: E731
    people = [r for r in rows if not is_auto(r)][:limit]
    auto = [r for r in rows if is_auto(r)][:limit]
    tp, ta = st.tabs([":material/person: By people", ":material/smart_toy: Automatic"])
    with tp:
        recent_panel(db, reviewer, embed, rows=people, key=key + "p")
    with ta:
        if auto_caption:
            st.caption(auto_caption)
        recent_panel(db, reviewer, embed, rows=auto, key=key + "a")


def recent_panel(db, reviewer, embed=None, who="people", limit=30, key="recent", rows=None):
    """Recent decisions with Undo. who: 'people' | 'auto' | None (ignored when rows are given)."""
    rows = R.recent_decisions(db, limit, who) if rows is None else rows
    if not rows:
        st.caption("Nothing decided yet.")
        return
    kind = {"claim": "forecast / claim", "transcript": "call", "extraction": "extraction", "claim_link": "disagreement"}
    for q in rows:
        who_ = (q.get("assigned_to") or "")
        who_ = "automatic rule: " + who_[5:] if who_.startswith("auto:") else (who_ or "?")
        a, b = st.columns([7, 1], vertical_alignment="center")
        a.markdown(f"**{q['state'].title()}** · {kind.get(q['item_type'], q['item_type'])} · {(q.get('closed_at') or '')[:16].replace('T', ' ')} · {who_}  \n"
                   f"{q['label'][:220]}" + (f"  \n_{q['note_text'][:160]}_" if q.get("note_text") else ""))
        if b.button("Undo", key=f"{key}_{q['id']}", icon=":material/undo:", disabled=not reviewer):
            R.undo(db, q["item_type"], q["item_id"], embed)
            st.session_state["flash"] = "Put back in the queue."
            st.rerun()
