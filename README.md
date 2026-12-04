# Expert-call intelligence layer

Turns expert-network interview transcripts into a searchable, reviewable knowledge base. It records who knows what, plus a ledger of the checkable forecasts experts made on calls.

A transcript dropped in a Google Drive folder is converted and deduplicated. Claude then extracts a structured expert profile and a list of claims, and the results are validated against a JSON schema. Everything is written to Postgres with embeddings. Analysts search it in plain English, get a cited answer, and rate it. Anything uncertain goes to a human review queue. An ops dashboard and a weekly retrieval eval keep watch.

> The real interview data is private and is **not** in this repo. The `synthetic/` folder has six generated test calls with planted claims, so the pipeline and evals can be run end to end.

## Architecture

```
Google Drive Inbox ──(Modal cron, every 15 min)──► pipeline.py
   │  convert .docx/.txt → text, sha256 dedupe, fail-closed validation
   │  Claude (Haiku): expert profile  ─┐  forced tool use, schema-checked,
   │  Claude (Haiku): claims          ─┘  repaired or routed to review
   │  Voyage embeddings (512-d)
   ▼
Supabase Postgres + pgvector ◄──── review queue (accept / edit / reject)
   │  experts, engagements, transcripts, claims, taxonomy, coverage,
   │  agent_runs (one row per step, with cost), search_log, eval_runs
   ▼
Hybrid search (SQL): keyword ts_rank_cd + vector cosine, fused with RRF (k=60)
   ▼
Streamlit app on Modal behind Google sign-in
   search + cited answer + 👍/👎 · review queue · ops dashboard
Weekly retrieval eval (Modal cron) → eval_runs → dashboard
```

## What's interesting in here

- **Structured extraction that fails closed.** Every model call uses forced tool use against a JSON schema built from `extraction_schema.json`. Output is checked by `conform()`. Malformed items are dropped and flagged, the profile call is retried once on a shape problem, and whatever is still uncertain goes to the review queue instead of into search. Files that can't be processed go to a Quarantine folder after 3 attempts.
- **A claim ledger.** Claims are typed (forecast, fact, opinion and so on). Falsifiable forecasts carry a horizon date that is either stated on the call or inferred, so they can be checked later.
- **Hybrid search in SQL.** `tier1_search.sql` fuses a keyword ranking (built in Python as a prefix OR tsquery) with a pgvector ranking using Reciprocal Rank Fusion. If one half fails, the search degrades to the other and logs which path ran. By default the pool excludes synthetic data, rejected transcripts and people who appeared only on discovery calls.
- **Observability from day one.** Every pipeline step writes an `agent_runs` row with latency, cost and error. Every question is logged with its search path, latency, cost, user and rating. The ops dashboard turns these into a "needs attention" list.
- **Evals.** `eval_search_tier1.py` scores retrieval with recall@5 and precision against rule-based ground truth, and runs weekly on Modal. `eval_claims.py` scores claim extraction against the synthetic calls' planted claims.
- **Security defaults.** RLS is on for every Tier 1 table with no anon policies. The search functions are executable by `service_role` only. Endpoints use bearer auth with constant-time comparison. The app refuses to start without sign-in configured and lets nobody in if the allowlist is empty.

## Results (on the private dataset)

| | Recall@5 | Precision | Questions passing |
|---|---|---|---|
| Original vector-only search | 0.96 | 0.77 | 6/7 |
| Hybrid search (RRF) | 0.97 | 0.74 | 7/7 |

The full build, covering extraction for 26 transcripts and about 560 claims plus all test runs, cost about **$0.30** in Claude usage with Haiku.

## Repo layout

```
modal_pipeline.py        Drive → pipeline cron + bearer-auth manual trigger (Modal)
modal_app_ui.py          Streamlit app behind Google sign-in + weekly eval cron (Modal)
tier1_schema.sql         data model: experts, engagements, transcripts, claims, taxonomy, queue, runs
tier1_search.sql         hybrid search functions, search_log columns, eval_runs
extraction_prompt.md     extraction instructions
extraction_schema.json   output schema (also used to build the tool schema)
commodity_taxonomy.json  776-node commodity / function / regulation taxonomy
scripts/
  pipeline.py            the Drive pipeline
  llm.py                 Claude client, forced tool calls, cost accounting
  tier1_rows.py          shared row builders (pipeline + migration)
  search_tier1.py        hybrid search, prompt building, answers, logging, ratings
  search_common.py       embedding, keyword and profile-text helpers
  review_ops.py          review queue actions
  ops_data.py            dashboard metrics
  app.py, pages/         Streamlit search, review queue, ops dashboard
  ui_common.py, streamlit_auth.py   sign-in gate and allowlist
  eval_search_tier1.py, eval_claims.py   evals
  make_synthetic.py      generates synthetic test calls from synthetic/plans.json
  migrate_tier1.py       one-off migration from the prototype schema
  (rag_*.py, hybrid_search.py, eval_rag.py, …)   the earlier prototype, kept for history
                         (it ran on a single `interviews` table, since retired: see retire_interviews.sql)
synthetic/               six synthetic calls with planted claims
```

## Running it

1. Install the dependencies: `pip install -r requirements.txt`.
2. Copy `.env.example` to `.env` and fill it in.
3. In the Supabase SQL editor, run `tier1_schema.sql`, then `tier1_search.sql`.
4. Process files locally: `python3 scripts/pipeline.py --list`, then `python3 scripts/pipeline.py --limit=1`.
5. Run the app: `streamlit run scripts/app.py`, or double-click `run_demo.command`.
6. Deploy:
   - Create Modal secrets with the same keys as your `.env`.
   - Set `MODAL_WORKSPACE`.
   - Run `modal deploy modal_pipeline.py` and `modal deploy modal_app_ui.py`.

The Modal files reference secrets by name (`expert-intel-tier1`, `google-drive-sa`, `expert-intel-app-auth`, `api-auth-token`). Rename them to match your own.

## Stack

Python, Claude Haiku (Anthropic API), Voyage AI embeddings, Supabase Postgres + pgvector, Modal (cron, web endpoints, hosting), Streamlit, Google Drive API, Google OIDC.

## Known limits

- There is no redaction step, because the system was built for internal use. It is required before anything client-facing.
- The retrieval eval set is small (7 questions). It is a regression check, not a benchmark.
- Forecast resolution (marking claims right or wrong once their horizon passes) is the next piece to build.
