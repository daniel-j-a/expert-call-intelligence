#!/usr/bin/env python3
"""
Expert-network RAG demo (Streamlit), Tier 1.

Hybrid search over the Tier 1 tables (search_tier1.search: keyword + vector, fused with RRF),
answers by Claude Haiku 5.5 (low effort, thinking off, about 200 words, streamed as it's
written) grounded in on-record claims and trimmed interview notes. Every question is logged to search_log; thumbs up/down are saved to the same row.

Run:  double-click run_demo.command   (or: streamlit run scripts/Expert_Insights.py, which adds the navigation)
Keys: VOYAGE_API_KEY and SUPABASE_SECRET_KEY from .env, ANTHROPIC_API_KEY from env or .env.
      Optional DEMO_PASSWORD in .env puts a password on the page.
      The secret key bypasses RLS: it stays server-side (Streamlit never sends it to the browser).
"""

import time

from llm import MODEL
from ui_common import current_user, demo_mode, gate   # loads .env before search_tier1 reads keys

import streamlit as st                                  # noqa: E402
import streamlit.components.v1 as components           # noqa: E402
from search_tier1 import answer_stream, log_question, rate, search   # noqa: E402

SEARCH_LIMIT = 5

DEMO_EXAMPLES = [
    "Will Malaysian palm oil production rise in 2026?",
    "What do experts expect for cocoa prices?",
    "What's the outlook for arabica coffee prices and Brazil's crop?",
    "Does EUDR help or hurt smallholders?",
]

LINK_ICON = {"contradicts": ":material/bolt:", "corroborates": ":material/handshake:", "refines": ":material/zoom_in:", "supersedes": ":material/history:"}

EXAMPLES = [
    "Which experts know the palm oil supply chain?",
    "Who understands the EUDR deforestation regulation?",
    "Who can talk about coconut oil?",
    "What do experts expect for palm oil prices?",
]

st.markdown("<style>.block-container {max-width: 860px;}</style>", unsafe_allow_html=True)   # a reading column


def save_rating(log_id, key):
    value = st.session_state.get(key)        # 1 = thumbs up, 0 = thumbs down, None = cleared
    rate(log_id, None if value is None else (1 if value == 1 else -1))


st.title(":material/search: Expert Insights")
st.caption("Ask about the expert interviews: commodities, functions, regulations, companies, forecasts.")

gate("VOYAGE_API_KEY", "ANTHROPIC_API_KEY", "SUPABASE_SECRET_KEY")

demo = demo_mode()
st.session_state.setdefault("history", [])

include_discovery = False if demo else st.toggle(      # the demo data has no discovery calls to include
    "Include discovery-call interviewees",
    help="Off: only people interviewed as subject-matter experts. On: also potential clients "
         "interviewed about how they buy research (their commodity interest isn't expertise).")

def _pick_example():
    st.session_state.pending = st.session_state.example
    st.session_state.example = None          # back to the placeholder, so the same one can be picked again


st.selectbox("Suggested questions", DEMO_EXAMPLES if demo else EXAMPLES, index=None, key="example",
             placeholder="Pick a suggested question…", on_change=_pick_example, label_visibility="collapsed")

question = st.chat_input("Ask a question about the experts…") or st.session_state.pop("pending", None)


def render_sources(item):
    split = [l for l in item.get("links", []) if l["kind"] == "contradicts"]
    if item.get("links"):
        with st.expander((":material/bolt: Experts disagree here" if split else "How these experts' claims relate")
                         + f" ({len(item['links'])})", expanded=False):
            for l in item["links"]:
                st.markdown(f"{LINK_ICON.get(l['kind'], '')} **{l['kind']}** "
                            f"({float(l['confidence'] or 0):.2f}{', confirmed' if l['review_state'] == 'accepted' else ''})  \n"
                            f"**{l['a_expert']}:** {l['a_claim']}  \n**{l['b_expert']}:** {l['b_claim']}")
                st.caption((l.get("rationale") or "")
                           + (f" Would be settled by: {l['settle_by']}" if l.get("settle_by") else ""))
    if item["experts"]:
        with st.expander(f"Sources: {len(item['experts'])} experts · search: {item['path']} "
                         f"· matched by {item['matched_by']}"):
            st.dataframe(
                [{
                    "Expert": e["full_name"],
                    "Organisation": e.get("organisation"),
                    "Title": e.get("current_title"),
                    "Matched by": e["matched_by"],
                    "Similarity": round(e["similarity"], 2) if e.get("similarity") is not None else None,
                    "Claims used": len(e["claims"]),
                    "Call type": "discovery" if e["discovery_only"] else "expert",
                } for e in item["experts"]],
                hide_index=True, width="stretch",
            )


def render_footer(item):
    key = f"rating_{item['log_id']}"
    st.feedback("thumbs", key=key, on_change=save_rating, args=(item["log_id"], key))
    st.caption(f"{MODEL} · cost ≈ ${item['cost']:.4f} · search {item['latency_ms']} ms"
               + (f" · answer {item['answer_s']:.1f} s" if item.get("answer_s") else "")
               + (" · demo data" if item.get("demo") else ""))


def scroll_to_latest(n):
    """Bring the new question to the top of the screen. The question box is pinned at the bottom,
    so without this the page stays where the previous answer ended. n makes each script unique,
    so Streamlit runs it again for every question."""
    components.html(f"""<script>
      // question {n}
      const el = window.parent.document.getElementById("latest-question");
      if (el) el.scrollIntoView({{behavior: "auto", block: "start"}});
    </script>""", height=0)


if question:
    # The new question streams in at the top; earlier ones are shown below it.
    st.markdown('<div id="latest-question"></div>', unsafe_allow_html=True)
    scroll_to_latest(len(st.session_state.history))
    with st.chat_message("user"):
        st.write(question)
    with st.chat_message("assistant"):
        with st.spinner("Searching…"):
            found = search(question, limit=SEARCH_LIMIT, include_discovery=include_discovery, synthetic_only=demo)
        if "failed" in found["path"]:
            st.warning(f"Search ran in reduced mode: {found['path']}")
        out = {"text": "No relevant experts found.", "cost": 0.0}
        t0 = time.time()
        if found["experts"]:
            st.write_stream(answer_stream(question, found["experts"], found["links"], out))
        else:
            st.markdown(out["text"])
        log_id = log_question(question, found, out["cost"], current_user(), include_discovery, SEARCH_LIMIT,
                              answered=bool(found["experts"]), synthetic_only=demo, streamed=True)
        item = {"q": question, "demo": demo, **found, "answer": out["text"], "cost": out["cost"],
                "log_id": log_id, "answer_s": time.time() - t0}
        render_sources(item)
        render_footer(item)
    st.session_state.history.insert(0, item)

for item in st.session_state.history[1 if question else 0:]:
    with st.chat_message("user"):
        st.write(item["q"])
    with st.chat_message("assistant"):
        if "failed" in item["path"]:
            st.warning(f"Search ran in reduced mode: {item['path']}")
        st.markdown(item["answer"])
        render_sources(item)
        render_footer(item)
