"""Review queue: accept, edit or reject falsifiable claims and flagged transcripts."""

from datetime import date

from ui_common import current_user, gate

import streamlit as st                     # noqa: E402

from db import admin                        # noqa: E402
from migrate_tier1 import embed_batch       # noqa: E402
from review_ops import KINDS, decide_claim, decide_transcript, open_queue   # noqa: E402

st.set_page_config(page_title="Review queue", page_icon="✅", layout="wide")
gate("SUPABASE_SECRET_KEY")

st.title("✅ Review queue")
st.caption("Falsifiable claims go on the ledger only after a person confirms them. Flagged and "
           "quarantined transcripts wait here too.")

db = admin()
reviewer = current_user()      # signed-in Google address, recorded on each decision
if not reviewer:
    reviewer = st.sidebar.text_input("Your name (recorded on each decision)",
                                     value=st.session_state.get("reviewer", ""), key="reviewer")
kind_filter = st.sidebar.radio("Show", ["Everything", "Claims", "Transcripts"], horizontal=False)
show_synth = st.sidebar.checkbox("Include synthetic test calls", value=False)

items = open_queue(db, {"Claims": "claim"}.get(kind_filter))
if kind_filter == "Transcripts":
    items = [i for i in items if i["item_type"] != "claim"]
if not show_synth:
    items = [i for i in items if not (i.get("transcript") or {}).get("is_synthetic")]

PRIORITY = {1: "🔴 1 urgent", 2: "🟠 2", 3: "🟡 3"}
counts = {}
for i in items:
    counts[i["item_type"]] = counts.get(i["item_type"], 0) + 1
c1, c2, c3, c4 = st.columns(4)
c1.metric("Open items", len(items))
c2.metric("Claims", counts.get("claim", 0))
c3.metric("Transcripts", counts.get("transcript", 0))
c4.metric("Failed extractions", counts.get("extraction", 0))

if not reviewer:
    st.info("Enter your name in the sidebar to make decisions.")
else:
    st.caption(f"Decisions are recorded as {reviewer}.")

if not items:
    st.success("Nothing waiting for review.")
    st.stop()


def done(msg):
    st.session_state.flash = msg
    st.rerun()


if st.session_state.get("flash"):
    st.success(st.session_state.pop("flash"))

for it in items[:30]:
    t = it.get("transcript") or {}
    label_src = f"{t.get('legacy_interview_id', '?')}{' · synthetic' if t.get('is_synthetic') else ''}"
    if it["item_type"] == "claim" and it.get("claim"):
        c = it["claim"]
        title = f"{PRIORITY.get(it['priority'], it['priority'])} · Claim · {label_src} · {c['claim_text'][:90]}"
    else:
        title = f"{PRIORITY.get(it['priority'], it['priority'])} · {it['item_type'].title()} · {label_src}"

    with st.expander(title):
        st.caption(f"Why it's here: {it.get('reason') or '-'} · opened {it['opened_at'][:10]}")

        if it["item_type"] == "claim" and it.get("claim"):
            c = it["claim"]
            e = it.get("expert") or {}
            st.markdown(f"**{e.get('full_name', 'Unknown expert')}**, {e.get('current_title') or ''} · "
                        f"said {c.get('observed_at') or 'date unknown'} · {c.get('polarity') or ''}"
                        f"{' · ' + c['stated_confidence'] if c.get('stated_confidence') else ''}")
            if c.get("verbatim_span"):
                st.markdown(f"> {c['verbatim_span']}")
            with st.form(f"f_{it['id']}"):
                text = st.text_area("Claim", c["claim_text"], height=80)
                a, b, d = st.columns(3)
                kind = a.selectbox("Kind", KINDS, index=KINDS.index(c["kind"]))
                fals = b.checkbox("Falsifiable (a checkable forecast)", value=c["is_falsifiable"])
                confirmed = d.checkbox("Horizon confirmed", value=c.get("horizon_source") == "confirmed",
                                       help=f"Extracted horizon was {c.get('horizon_source') or 'none'}. "
                                            "Tick if the end date is right as shown (edit it first if not).")
                h1, h2 = st.columns(2)
                hs = h1.date_input("Horizon start", value=date.fromisoformat(c["horizon_start"]) if c.get("horizon_start") else None)
                he = h2.date_input("Horizon end (resolves by)", value=date.fromisoformat(c["horizon_end"]) if c.get("horizon_end") else None)
                note = st.text_input("Note (optional)")
                x, y, z = st.columns(3)
                acc = x.form_submit_button("Accept", type="primary", disabled=not reviewer)
                rej = y.form_submit_button("Reject", disabled=not reviewer)
                esc = z.form_submit_button("Escalate", disabled=not reviewer)
            if acc or rej or esc:
                edits = {}
                if text.strip() != c["claim_text"]:
                    edits["claim_text"] = text.strip()
                if kind != c["kind"]:
                    edits["kind"] = kind
                if fals != c["is_falsifiable"]:
                    edits["is_falsifiable"] = fals
                if (hs.isoformat() if hs else None) != c.get("horizon_start"):
                    edits["horizon_start"] = hs
                if (he.isoformat() if he else None) != c.get("horizon_end"):
                    edits["horizon_end"] = he
                if edits.get("horizon_end") and c.get("horizon_source") is None:
                    edits["horizon_source"] = "inferred"
                decision = "accept" if acc else "reject" if rej else "escalate"
                try:
                    decide_claim(db, it, decision, reviewer, note, edits, confirmed, embed=embed_batch)
                    done(f"Claim {decision}ed" + (f" with {len(edits)} edit(s)" if decision == "accept" and edits else ""))
                except ValueError as err:
                    st.error(str(err))
        else:
            st.markdown(f"**File:** {t.get('source_filename') or '-'} · **state:** {t.get('state')}")
            if t.get("quarantine_reason"):
                st.warning(f"Quarantined: {t['quarantine_reason']}. Fix the file and drop it in the Drive "
                           "Inbox again; then reject this item.")
            if it["item_type"] == "extraction":
                st.info("Claim extraction failed validation, so no claims from this call are on the ledger. "
                        "Accept keeps the transcript searchable without claims.")
            with st.form(f"f_{it['id']}"):
                note = st.text_input("Note (optional)")
                x, y, z = st.columns(3)
                acc = x.form_submit_button("Accept", type="primary", disabled=not reviewer,
                                           help="Mark the transcript live (synthetic calls stay out of search)")
                rej = y.form_submit_button("Reject", disabled=not reviewer,
                                           help="Take the transcript and all its claims out of use")
                esc = z.form_submit_button("Escalate", disabled=not reviewer)
            if acc or rej or esc:
                decision = "accept" if acc else "reject" if rej else "escalate"
                decide_transcript(db, it, decision, reviewer, note)
                done(f"Transcript {decision}ed")

if len(items) > 30:
    st.caption(f"Showing the first 30 of {len(items)} open items, highest priority first.")
