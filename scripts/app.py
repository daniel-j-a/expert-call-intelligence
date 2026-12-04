#!/usr/bin/env python3
"""
Expert-network RAG demo (Streamlit), Tier 1.

Hybrid search over the Tier 1 tables (search_tier1.search: keyword + vector, fused with RRF),
answers by Claude Haiku 5.5 at low effort grounded in profiles, interview notes and on-record
claims. Every question is logged to search_log; thumbs up/down are saved to the same row.

Run:  double-click run_demo.command   (or: streamlit run scripts/app.py)
Keys: VOYAGE_API_KEY and SUPABASE_SECRET_KEY from .env, ANTHROPIC_API_KEY from env or .env.
      Optional DEMO_PASSWORD in .env puts a password on the page.
      The secret key bypasses RLS: it stays server-side (Streamlit never sends it to the browser).
"""

from llm import MODEL
from ui_common import current_user, gate   # loads .env before search_tier1 reads keys

import streamlit as st                                  # noqa: E402
from search_tier1 import ask, rate                      # noqa: E402

SEARCH_LIMIT = 5

EXAMPLES = [
    "Which experts know the palm oil supply chain?",
    "Who understands the EUDR deforestation regulation?",
    "Who can talk about coconut oil?",
    "What do experts expect for palm oil prices?",
]

st.set_page_config(page_title="Expert Insights", page_icon="🔎", layout="centered")


def save_rating(log_id, key):
    value = st.session_state.get(key)        # 1 = thumbs up, 0 = thumbs down, None = cleared
    rate(log_id, None if value is None else (1 if value == 1 else -1))


st.title("🔎 Expert Insights")
st.caption("Ask about the expert interviews: commodities, functions, regulations, companies, forecasts.")

gate("VOYAGE_API_KEY", "ANTHROPIC_API_KEY", "SUPABASE_SECRET_KEY")

st.session_state.setdefault("history", [])

include_discovery = st.toggle(
    "Include discovery-call interviewees",
    help="Off: only people interviewed as subject-matter experts. On: also potential clients "
         "interviewed about how they buy research (their commodity interest isn't expertise).")

cols = st.columns(2)
for i, example in enumerate(EXAMPLES):
    if cols[i % 2].button(example, width="stretch"):
        st.session_state.pending = example

question = st.chat_input("Ask a question about the experts…") or st.session_state.pop("pending", None)

if question:
    with st.spinner("Searching and writing the answer…"):
        result = ask(question, limit=SEARCH_LIMIT, include_discovery=include_discovery,
                     user_email=current_user())
    st.session_state.history.insert(0, {"q": question, **result})

for item in st.session_state.history:
    with st.chat_message("user"):
        st.write(item["q"])
    with st.chat_message("assistant"):
        if "failed" in item["path"]:
            st.warning(f"Search ran in reduced mode: {item['path']}")
        st.markdown(item["answer"])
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
        key = f"rating_{item['log_id']}"
        st.feedback("thumbs", key=key, on_change=save_rating, args=(item["log_id"], key))
        st.caption(f"{MODEL} · cost ≈ ${item['cost']:.4f} · search {item['latency_ms']} ms")
