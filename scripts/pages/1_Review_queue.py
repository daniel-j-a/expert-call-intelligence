"""Review queue: accept, edit or reject falsifiable claims and flagged transcripts."""

from datetime import date

from ui_common import current_user, demo_mode, gate

import streamlit as st                     # noqa: E402

from db import admin                        # noqa: E402
from migrate_tier1 import embed_batch       # noqa: E402
from review_ops import KINDS, decide_claim, decide_transcript, open_queue   # noqa: E402
import auto_review as AR                    # noqa: E402
import undo_ui                              # noqa: E402
from groups import commodity_labels, group_items   # noqa: E402

gate("SUPABASE_SECRET_KEY")

st.title(":material/inbox: Review queue")
st.caption("Falsifiable claims go on the ledger only after a person confirms them. Flagged and "
           "quarantined transcripts wait here too. Routine items are decided automatically, each forecast "
           "is pre-checked so you can apply the suggestions in bulk, and every decision can be undone "
           "(the banner after you act, or 'Recent decisions' at the bottom).")

db = admin()
reviewer = current_user()      # signed-in Google address, recorded on each decision
if not reviewer:
    reviewer = st.sidebar.text_input("Your name (recorded on each decision)",
                                     value=st.session_state.get("reviewer", ""), key="reviewer")
demo = demo_mode()
kind_filter = st.sidebar.radio("Show", ["Everything", "Claims", "Transcripts"], horizontal=False)
show_synth = demo or st.sidebar.checkbox("Include synthetic test calls", value=False)

items = open_queue(db, {"Claims": "claim"}.get(kind_filter))
if kind_filter == "Transcripts":
    items = [i for i in items if i["item_type"] != "claim"]
if demo:
    items = [i for i in items if (i.get("transcript") or {}).get("is_synthetic")]
elif not show_synth:
    items = [i for i in items if not (i.get("transcript") or {}).get("is_synthetic")]

PRIORITY = {1: "Urgent", 2: "Normal", 3: "Low"}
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

def done(msg, pairs=None):
    """Say what happened and, when given what was decided, offer Undo."""
    if pairs:
        undo_ui.remember(pairs, msg)
    else:
        st.session_state.flash = msg
    st.rerun()


if st.session_state.get("flash"):
    st.success(st.session_state.pop("flash"))
undo_ui.banner(db, embed_batch)
if not items:
    st.success("Nothing waiting for review.")

# --- Grouping -----------------------------------------------------------------------
claim_items = [i for i in items if i["item_type"] == "claim" and i.get("claim")]
topics = commodity_labels(db, [i["item_id"] for i in claim_items]) if claim_items else {}
SUGGESTION_LABEL = {"accept": "Accept as is", "confirm_date": "Accept and confirm the date",
                    "not_scored": "Keep as ordinary claims, don't score", None: "Needs a person"}


def suggestion_group(i):
    s_ = AR.suggested(i) if i["item_type"] == "claim" else None
    return SUGGESTION_LABEL[s_[0] if s_ else None]


GROUPERS = {
    "Commodity": lambda i: topics.get(i["item_id"]) if i["item_type"] == "claim" else "Calls and extractions",
    "Expert": lambda i: ((i.get("expert") or {}).get("full_name") or "Unknown expert") if i["item_type"] == "claim" else "Calls and extractions",
    "Suggestion": lambda i: suggestion_group(i) if i["item_type"] == "claim" else "Calls and extractions",
    "None": lambda i: "All items",
}
if items:
    by = st.segmented_control("Group by", list(GROUPERS), default="Commodity", key="group_by",
                              help="How the lists below are arranged. The bulk table is sorted the same way.") or "None"
else:
    by = "None"
group_of = GROUPERS[by]
order = {name: n for n, (name, _) in enumerate(group_items(items, group_of))}
items = sorted(items, key=lambda i: (order[group_of(i) or "Other topics"], i["priority"], i["opened_at"]))

# --- Bulk: apply the forecast check's suggestions ---------------------------------
LABEL = {"accept": "Accept as is", "confirm_date": "Accept, confirm date", "not_scored": "Keep, don't score"}
bulk = [(i, AR.suggested(i)) for i in items if i["item_type"] == "claim" and i.get("claim")]
bulk = [(i, s) for i, s in bulk if s]       # already in group order
if bulk:
    with st.expander(f":material/bolt: Apply suggestions in bulk ({len(bulk)} forecasts have one)", expanded=True):
        st.caption("Each forecast was read by an automatic check against the expert's words. Rows start ticked "
                   f"where it was fairly sure (confidence {AR.SAFE_CONFIDENCE:.1f} or more). Tick the rows you want, "
                   "then apply the suggestion, keep them as ordinary claims (not scored), or reject them. "
                   "Decisions are recorded as yours.")
        import pandas as pd
        df = pd.DataFrame([{
            "Tick": s[2] >= AR.SAFE_CONFIDENCE,
            "Group": group_of(i) if by != "None" else "",
            "Suggestion": LABEL[s[0]] + (f" ({s[1]})" if s[0] == "confirm_date" and s[1] else ""),
            "Confidence": s[2],
            "Claim": i["claim"]["claim_text"],
            "Why": (i["reason"].split("suggests: ", 1)[1].split(" · ", 1)[1:] or [""])[0][:300],
            "Call": (i.get("transcript") or {}).get("legacy_interview_id"),
        } for i, s in bulk])
        if by == "None":
            df = df.drop(columns=["Group"])
        edited = st.data_editor(df, hide_index=True, width="stretch",
                                disabled=[c for c in ("Group", "Suggestion", "Confidence", "Claim", "Why", "Call") if c in df.columns],
                                column_config={"Confidence": st.column_config.NumberColumn(format="%.2f"),
                                               "Claim": st.column_config.TextColumn(width=620),
                                               "Why": st.column_config.TextColumn(width=620)},
                                key="bulk_editor")
        n = int(edited["Tick"].sum())
        ticked = [i for (i, _), t in zip(bulk, edited["Tick"]) if t]
        x, y, z = st.columns(3)
        go_apply = x.button(f"Apply suggestion to {n}", type="primary", icon=":material/done_all:", disabled=not reviewer or n == 0,
                            help="Do what the Suggestion column says for each ticked forecast")
        go_plain = y.button(f"Don't score {n}", icon=":material/remove_done:", disabled=not reviewer or n == 0,
                            help="Keep the ticked claims as ordinary claims (still searchable), off the forecast ledger")
        go_reject = z.button(f"Reject {n}", icon=":material/close:", disabled=not reviewer or n == 0,
                             help="Take the ticked claims out of use: search stops returning them")
        if go_apply or go_plain or go_reject:
            ok, failed, pairs = 0, [], []
            for i in ticked:
                try:
                    if go_apply:
                        AR.apply_suggestion(db, i, reviewer, embed=embed_batch)
                    elif go_plain:
                        decide_claim(db, i, "accept", reviewer, "bulk: don't score", {"is_falsifiable": False})
                    else:
                        decide_claim(db, i, "reject", reviewer, "bulk: rejected")
                    ok += 1
                    pairs.append((i["item_type"], i["item_id"]))
                except ValueError as err:
                    failed.append(f"{i['claim']['claim_text'][:60]}: {err}")
            verb = "Applied the suggestion to" if go_apply else "Kept as ordinary claims:" if go_plain else "Rejected"
            done(f"{verb} {ok} forecast(s)." + (f" {len(failed)} failed: " + "; ".join(failed) if failed else ""), pairs)

SHOWN = 40
shown_group = None
for it in items[:SHOWN]:
    g = group_of(it) or "Other topics"
    if by != "None" and g != shown_group:
        shown_group = g
        n_in = sum(1 for x in items if (group_of(x) or "Other topics") == g)
        st.markdown(f"#### {g} · {n_in}")
    t = it.get("transcript") or {}
    label_src = f"{t.get('legacy_interview_id', '?')}{' · synthetic' if t.get('is_synthetic') else ''}"
    if it["item_type"] == "claim" and it.get("claim"):
        c = it["claim"]
        title = f"{PRIORITY.get(it['priority'], it['priority'])} · Claim · {label_src} · {c['claim_text'][:90]}"
    else:
        title = f"{PRIORITY.get(it['priority'], it['priority'])} · {it['item_type'].title()} · {label_src}"

    with st.expander(title):
        st.caption(f"Why it's here: {(it.get('reason') or '-').split(chr(10) + chr(10) + 'Auto-check:')[0]} · "
                   f"opened {it['opened_at'][:10]}")

        if it["item_type"] == "claim" and it.get("claim"):
            c = it["claim"]
            e = it.get("expert") or {}
            st.markdown(f"**{e.get('full_name', 'Unknown expert')}**, {e.get('current_title') or ''} · "
                        f"said {c.get('observed_at') or 'date unknown'} · {c.get('polarity') or ''}"
                        f"{' · ' + c['stated_confidence'] if c.get('stated_confidence') else ''}")
            if c.get("verbatim_span"):
                st.markdown(f"> {c['verbatim_span']}")
            if "Auto-check:" in (it.get("reason") or ""):
                st.info(it["reason"].split("\n\n")[-1])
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
                acc = x.form_submit_button("Accept", type="primary", icon=":material/check:", disabled=not reviewer)
                rej = y.form_submit_button("Reject", icon=":material/close:", disabled=not reviewer)
                esc = z.form_submit_button("Escalate", icon=":material/flag:", disabled=not reviewer)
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
                    done(f"Claim {decision}ed" + (f" with {len(edits)} edit(s)" if decision == "accept" and edits else ""),
                         [(it["item_type"], it["item_id"])])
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
                acc = x.form_submit_button("Accept", type="primary", icon=":material/check:", disabled=not reviewer,
                                           help="Mark the transcript live (synthetic calls stay out of search)")
                rej = y.form_submit_button("Reject", icon=":material/close:", disabled=not reviewer,
                                           help="Take the transcript and all its claims out of use")
                esc = z.form_submit_button("Escalate", icon=":material/flag:", disabled=not reviewer)
            if acc or rej or esc:
                decision = "accept" if acc else "reject" if rej else "escalate"
                decide_transcript(db, it, decision, reviewer, note)
                done(f"Transcript {decision}ed", [(it["item_type"], it["item_id"])])

if len(items) > SHOWN:
    st.caption(f"Showing the first {SHOWN} of {len(items)} open items. Decide some, or use the bulk table above for the rest.")

# --- Recent decisions, with undo ------------------------------------------------------
st.divider()
st.subheader("Recent decisions")
st.caption("Undo puts an item back in the queue exactly as it was, including any edits you made when you accepted it.")
undo_ui.recent_tabs(db, reviewer, embed_batch, key="r", auto_caption=(
    "Routine items closed by rules (flags on test and discovery calls, weak disagreements) "
    "and by the forecast check once it is allowed to decide."))
