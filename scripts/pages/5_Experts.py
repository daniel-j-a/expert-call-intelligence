"""Experts: directory, and a deep-dive profile per expert (expertise, employment, engagements, claims)."""

from ui_common import badge, current_user, demo_mode, gate

from datetime import date, datetime, time, timezone   # noqa: E402

import pandas as pd                        # noqa: E402
import streamlit as st                     # noqa: E402

from db import admin                        # noqa: E402
import experts_ops as X                     # noqa: E402

gate("SUPABASE_SECRET_KEY")

db = admin()
user = current_user()
if not user:
    user = st.sidebar.text_input("Your name (recorded on each change)", value=st.session_state.get("editor", ""), key="editor")
demo = demo_mode()
show_synth = demo or st.sidebar.checkbox("Include synthetic test experts", value=False)

try:
    db.table("expert_imports").select("id").limit(1).execute()
except Exception:
    st.error("Run tier1_experts.sql in Supabase first (adds employment history, engagement details and imports).")
    st.stop()


@st.cache_data(ttl=30, show_spinner=False)
def _load(include_synthetic, synthetic_only, _v):
    return X.load(admin(), include_synthetic, synthetic_only)


def reload(msg=None):
    st.session_state.data_v = st.session_state.get("data_v", 0) + 1
    if msg:
        st.session_state.flash = msg
    st.rerun()


D = _load(show_synth, demo, st.session_state.get("data_v", 0))
E, N = D["experts"], D["nodes"]


def node_label(nid):
    n = N[nid]
    return f"{X.KIND_LABEL.get(n['kind'], n['kind'])} · {n['path'].replace('/', ' › ')}"


def need_user():
    if not user:
        st.info("Enter your name in the sidebar to make changes.")
        return True
    return False


if st.session_state.get("flash"):
    st.success(st.session_state.pop("flash"))

expert_id = st.query_params.get("expert")
if expert_id and expert_id not in E:
    st.query_params.pop("expert", None)
    expert_id = None

# =======================================================================================
# Directory
# =======================================================================================
if not expert_id:
    st.title(":material/groups: Experts")
    st.caption("Everyone we've engaged: what they know (from calls and as claimed), and their history with us. "
               "Pick a row to open the profile.")
    rows = X.directory_rows(E, N)

    if True:  # available in demo mode too (saved as synthetic)
        with st.expander(":material/person_add: Add an expert"):
            if demo:
                st.info("Demo: the expert is saved as a fictional test expert, so it only ever shows in demo mode "
                        "(and under 'Include synthetic test experts' in the full app).")
            st.caption("For someone we know but haven't had on a call yet (or whose call isn't in the system). "
                       "Add areas, employment and engagements on their profile afterwards, or import a LinkedIn PDF or CV there.")
            with st.form("add_expert", clear_on_submit=False):
                a, b, c = st.columns(3)
                n_name = a.text_input("Full name *")
                n_title = b.text_input("Current title")
                n_org = c.text_input("Current organisation")
                a, b, c = st.columns(3)
                n_sen = a.text_input("Seniority", placeholder="e.g. Director")
                n_city = b.text_input("City")
                n_cc = c.text_input("Country (2 letters)", max_chars=2)
                a, b = st.columns(2)
                n_langs = a.text_input("Languages (comma-separated)")
                n_li = b.text_input("LinkedIn profile link", placeholder="https://www.linkedin.com/in/…")
                n_notes = st.text_area("Analyst notes", height=70)
                n_otc = st.checkbox("Open to Counsel placements")
                dup_ok = st.session_state.get("dup_ok") == n_name.strip().lower() and bool(n_name.strip())
                if dup_ok:
                    st.caption("A second person with this name will be allowed this time.")
                go = st.form_submit_button("Add expert", type="primary", icon=":material/person_add:", disabled=not user)
            if go:
                try:
                    new_id = X.create_expert(
                        db, n_name, {"current_title": n_title.strip() or None, "seniority": n_sen.strip() or None,
                                     "city": n_city.strip() or None, "country_code": n_cc,
                                     "languages": [x.strip() for x in n_langs.split(",") if x.strip()],
                                     "linkedin_url": n_li.strip() or None, "analyst_notes": n_notes.strip() or None,
                                     "open_to_counsel": n_otc}, user, org_name=n_org, allow_duplicate=dup_ok, synthetic=demo)
                    st.session_state.pop("dup_ok", None)
                    st.session_state.data_v = st.session_state.get("data_v", 0) + 1
                    st.session_state.flash = f"Added {n_name.strip()}. Add their areas and employment below."
                    st.query_params["expert"] = new_id
                    st.rerun()
                except X.DuplicateExpert as err:
                    st.warning(f"{err} Open the existing profile instead, or add a second person with the same name.")
                    x, y, _ = st.columns([1, 1, 3])
                    x.link_button("Open existing profile", f"?expert={err.expert_id}", icon=":material/open_in_new:")
                    if y.button("Add anyway"):
                        st.session_state.dup_ok = n_name.strip().lower()
                        st.rerun()
                except ValueError as err:
                    st.error(str(err))

    f1, f2, f3 = st.columns([2, 3, 2])
    q = f1.text_input("Search name, title, organisation or area", placeholder="e.g. cocoa, trader, Brazil")
    present = sorted({nid for r in rows for nid in r["_nodes"]} | {n for n in N if N[n]["kind"] in ("region", "organisation_type")},
                     key=lambda n: (X.KIND_ORDER.index(N[n]["kind"]) if N[n]["kind"] in X.KIND_ORDER else 99, N[n]["path"]))
    if st.session_state.get("dir_preset") in present:
        st.session_state["dir_pick"] = [st.session_state.pop("dir_preset")]
    st.session_state.pop("dir_preset", None)
    pick = f2.multiselect("Expertise (all must match; includes sub-areas)", present, format_func=node_label, key="dir_pick")
    svc = f3.multiselect("Has done", X.CLIENT_SERVICES, format_func=X.SERVICE.get)
    g1, g2, g3, g4 = st.columns(4)
    counsel_only = g1.checkbox("Open to Counsel only")
    gaps_only = g2.checkbox("With expertise gaps")
    show_disc = False if demo else g3.checkbox("Include discovery-only interviewees", help="People we interviewed for customer research only.")
    show_dnu = g4.checkbox("Include do-not-use")

    want = [X.descendants(N, nid) for nid in pick]
    out = []
    for r in rows:
        if q and q.lower() not in r["_text"]:
            continue
        if any(not (r["_nodes"] & d) for d in want):
            continue
        if svc and not set(svc) <= r["_kinds"]:
            continue
        if counsel_only and not r["Open to Counsel"]:
            continue
        if gaps_only and not r["Gaps"]:
            continue
        if not show_disc and r["_kinds"] and r["_kinds"] <= {"discovery"}:
            continue
        if not show_dnu and r["_do_not_use"]:
            continue
        out.append(r)
    out.sort(key=lambda r: (-(r["Direct"] + r["Opinion"] + r["Counsel"]), r["Expert"]))

    c = st.columns(5)
    c[0].metric("Experts shown", len(out))
    engs = set().union(*(r["_engs"] for r in out)) if out else set()
    c[1].metric("Expert Call calls", sum(1 for _, k in engs if k == "direct"), help="Completed, distinct calls")
    c[2].metric("Expert Opinion", sum(1 for _, k in engs if k == "opinion"), help="Distinct Opinion engagements")
    c[3].metric("Counsel placements", sum(1 for _, k in engs if k == "counsel"), help="Active or completed")
    c[4].metric("Open to Counsel", sum(1 for r in out if r["Open to Counsel"]))

    if not out:
        st.info("No experts match." + ("" if show_synth else " Synthetic test experts are hidden."))
        st.stop()
    cols = ["Expert", "Title", "Organisation", "Areas", "Function", "Direct", "Opinion", "Counsel", "Last call", "Next",
            "Forecasts", "Disagreements", "Gaps", "Open to Counsel"]
    if show_disc:
        cols.insert(8, "Discovery")
    df = pd.DataFrame(out)
    ev = st.dataframe(df[cols], hide_index=True, width="stretch", on_select="rerun", selection_mode="single-row",
                      column_config={"Areas": st.column_config.TextColumn(width="medium"),
                                     "Open to Counsel": st.column_config.CheckboxColumn()})
    sel = ev.selection.rows if ev and getattr(ev, "selection", None) else []
    if sel:
        st.query_params["expert"] = out[sel[0]]["id"]
        st.rerun()
    st.caption("Areas show what an expert has shown on calls or has been tagged with by an analyst. "
               "Gaps: claimed but never shown on a call, or shown on calls but never claimed (spec §4.6).")
    st.stop()

# =======================================================================================
# Profile
# =======================================================================================
e = E[expert_id]
s = e["summary"]
if st.button("All experts", icon=":material/arrow_back:"):
    st.query_params.pop("expert", None)
    st.rerun()

badges = []
if e["is_synthetic"]:
    badges.append(badge("synthetic", "gray"))
if e.get("do_not_use"):
    badges.append(badge("do not use" + (f": {e['do_not_use_reason']}" if e.get("do_not_use_reason") else ""), "red", "block"))
if e.get("open_to_counsel"):
    badges.append(badge("open to Counsel", "green", "handshake"))
if s["active_counsel"]:
    badges.append(badge("on a Counsel placement", "blue", "push_pin"))
st.title(e["full_name"])
st.markdown(" · ".join(x for x in [e.get("current_title"), e.get("org"), e.get("seniority")] if x) or "_No title on record_")
loc = ", ".join(x for x in [e.get("city"), e.get("country_code")] if x)
st.caption(" · ".join(x for x in [loc, ", ".join(e.get("languages") or []),
                                   f"[LinkedIn]({e['linkedin_url']})" if e.get("linkedin_url") else None,
                                   f"profile updated from a document {e['enriched_at'][:10]}" if e.get("enriched_at") else None] if x))
if badges:
    st.markdown(" ".join(badges))

tabs = st.tabs([":material/dashboard: Overview", ":material/psychology: Expertise", ":material/work_history: Employment",
                ":material/event: Engagements", ":material/format_quote: What they've said", ":material/edit: Edit & import"])

# Overview ------------------------------------------------------------------------------
with tabs[0]:
    m = st.columns(6)
    m[0].metric("Expert Call calls", s["completed"]["direct"], help=f"Lead expert on {s['lead']['direct']}")
    m[1].metric("Expert Opinion", s["completed"]["opinion"], help=f"Lead expert on {s['lead']['opinion']}")
    m[2].metric("Counsel placements", s["completed"]["counsel"] + len(s["active_counsel"]),
                help=f"{len(s['active_counsel'])} active now")
    m[3].metric("Next scheduled", X._eng_date(s["scheduled"][0]) if s["scheduled"] else "–")
    m[4].metric("Claims on record", len(e["claims"]), help="Not counting rejected claims")
    m[5].metric("Disagreements", e["disagreements"], help="Contradictions with other experts, not rejected")
    st.caption(f"First engaged {s['first'] or '–'} · last {s['last'] or '–'}"
               + (f" · {s['completed']['discovery']} discovery interview(s)" if s["completed"]["discovery"] else ""))
    if e.get("analyst_notes"):
        st.markdown("**Analyst notes**")
        st.markdown(e["analyst_notes"])
    top = [a for a in e["areas"] if a["shown"] or (a["claimed_level"] or 0) >= 2][:8]
    if top:
        st.markdown("**Strongest areas:** " + ", ".join(
            f"{a['label']}{' (shown and claimed)' if a['shown'] and a['claimed_level'] else ''}" for a in top))
    gaps = [a for a in e["areas"] if a["gap"]]
    if gaps:
        st.markdown("**Gaps between claimed and shown**")
        for a in gaps:
            st.markdown(f"- :material/warning: {node_label(a['node_id'])}: {a['gap']}"
                        + (f" (claimed level {a['claimed_level']}, {X.CLAIMED_SOURCE.get(a['claimed_source'], '')})"
                           if a["claimed_level"] is not None else f" ({a['claims']} claims)"))
        st.caption("Claimed but not shown: either the coverage is aspirational, or we've never asked them about it. "
                   "Shown but not claimed: expertise we didn't know we had.")

# Expertise -----------------------------------------------------------------------------
with tabs[1]:
    st.caption("**From calls**: tags from the call profile (● confidence) and how many of their claims touch the area. "
               "**Claimed**: set by an analyst or approved from a LinkedIn PDF / CV. The two are kept separate.")
    if e["areas"]:
        tbl = [{"Type": X.KIND_LABEL.get(a["kind"], a["kind"]), "Area": a["path"].replace("/", " › "),
                "From calls": ("●" * max(1, round((a["profile_conf"] or 0) * 3)) if a["profile_conf"] is not None else "")
                + (f" {a['claims']} claim(s)" if a["claims"] else ""),
                "Last discussed": a["last_discussed"] or "",
                "Claimed": "" if a["claimed_level"] is None else
                f"{X.LEVEL[a['claimed_level']]} ({X.CLAIMED_SOURCE.get(a['claimed_source'], '?')})",
                "Gap": a["gap"] if a["gap"] else ""} for a in e["areas"]]
        st.dataframe(pd.DataFrame(tbl), hide_index=True, width="stretch",
                     column_config={"Area": st.column_config.TextColumn(width="large")})
        with st.expander("Evidence from calls"):
            for a in e["areas"]:
                if a["evidence"]:
                    st.markdown(f"**{a['label']}**: {a['evidence'][:400]}")
                if a["claimed_note"]:
                    st.caption(f"{a['label']} (claimed): {a['claimed_note']}")
    else:
        st.info("No expertise recorded yet.")

    st.markdown("#### Add or change claimed expertise")
    with st.form("claim_form", clear_on_submit=True):
        a, b, c = st.columns([3, 1.3, 1.2])
        nid = a.selectbox("Area (type to search the taxonomy)", sorted(N, key=lambda n: (X.KIND_ORDER.index(N[n]["kind"])
                          if N[n]["kind"] in X.KIND_ORDER else 99, N[n]["path"])), format_func=node_label, index=None)
        lvl = b.selectbox("Level", list(X.LEVEL), format_func=X.LEVEL.get, index=2)
        src = c.selectbox("Source", list(X.CLAIMED_SOURCE), format_func=X.CLAIMED_SOURCE.get)
        note = st.text_input("Why (optional)", placeholder="e.g. 8 years running cocoa origination in Côte d'Ivoire")
        if st.form_submit_button("Save", type="primary", icon=":material/save:", disabled=not user) and nid:
            X.set_claimed(db, e["id"], nid, lvl, src, user, note)
            reload(f"Saved: {N[nid]['label']} at level {lvl}.")
    claimed = [a for a in e["areas"] if a["claimed_level"] is not None]
    if claimed:
        c1, c2 = st.columns([3, 1])
        rm = c1.selectbox("Remove a claimed area", [a["node_id"] for a in claimed], format_func=node_label, index=None,
                          key="rm_claim")
        if c2.button("Remove", icon=":material/delete:", disabled=not (user and rm)):
            X.clear_claimed(db, e["id"], rm)
            reload("Removed the claimed level (anything from calls stays).")

# Employment ----------------------------------------------------------------------------
with tabs[2]:
    SRC = {"manual": "Added by hand", "transcript": "Mentioned on a call", "linkedin_pdf": "LinkedIn PDF",
           "cv": "CV", "vendor": "Vendor"}
    if e["employment"]:
        st.dataframe(pd.DataFrame([{"Organisation": r["org_name"], "Title": r.get("title") or "",
                                    "From": (r.get("started_on") or "")[:7], "To": "present" if r["is_current"] else (r.get("ended_on") or "")[:7],
                                    "Source": " + ".join(SRC.get(x, x) for x in r["sources"])
                                    + (f" ({', '.join(r['source_refs'])})" if r["source_refs"] else "")}
                                   for r in e["employment"]]), hide_index=True, width="stretch")
    else:
        st.info("No employment history yet. Add it below, or import a LinkedIn PDF / CV under Edit & import.")
    with st.form("job_form", clear_on_submit=True):
        st.markdown("**Add a role**")
        a, b = st.columns(2)
        org = a.text_input("Organisation")
        title = b.text_input("Title")
        c, d, f = st.columns([1, 1, 1])
        start = c.text_input("From", placeholder="2019 or 2019-03")
        end = d.text_input("To", placeholder="2023 or 2023-06")
        cur = f.checkbox("Current role")
        if st.form_submit_button("Add role", icon=":material/add:", disabled=not user):
            try:
                X.add_employment(db, e["id"], org, title, start, end, cur, user)
                reload(f"Added {org}.")
            except ValueError as err:
                st.error(str(err))
    if e["employment"]:
        c1, c2 = st.columns([3, 1])
        ri = c1.selectbox("Delete a role", list(range(len(e["employment"]))), index=None, key="rm_job",
                          format_func=lambda i: f"{e['employment'][i]['org_name']} · {e['employment'][i].get('title') or ''}")
        if c2.button("Delete role", icon=":material/delete:", disabled=not (user and ri is not None)):
            X.delete_employment(db, e["employment"][ri]["ids"])
            reload("Role deleted.")

# Engagements ---------------------------------------------------------------------------
with tabs[3]:
    claims_by_eng = {}
    for cl in e["claims"]:
        claims_by_eng[cl["engagement_id"]] = claims_by_eng.get(cl["engagement_id"], 0) + 1
    if e["engagements"]:
        rows = []
        for g in e["engagements"]:
            when = X._eng_date(g)
            if g["kind"] == "counsel":
                when = f"{g.get('start_on') or '?'} → {g.get('end_on') or 'open'}" + (f" · {float(g['days_per_week']):g} d/wk" if g.get("days_per_week") else "")
            late = (g.get("status") == "scheduled" and X._eng_date(g) and X._eng_date(g) < date.today().isoformat())
            rows.append({"When": when, "Service": X.SERVICE.get(g["kind"], g["kind"]), "Role": X.ROLE.get(g["role"], g["role"]),
                         "Lead analyst": g.get("lead_analyst") or "", "Client": g.get("client_name") or "",
                         "Status": X.STATUS.get(g.get("status"), g.get("status")) + (" (date passed)" if late else ""),
                         "Transcript": ", ".join(t["legacy_interview_id"] or "" for t in g["transcripts"]),
                         "Claims": claims_by_eng.get(g["id"], 0), "Source": "calendar" if g.get("gcal_event_id") else ("hand" if g.get("created_by") else "pipeline")})
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    else:
        st.info("No engagements on record.")

    st.markdown("#### Add an engagement")
    others = sorted((x for x in E if x != e["id"]), key=lambda x: E[x]["full_name"])
    kind = st.radio("Service", X.CLIENT_SERVICES + ["internal"], format_func=X.SERVICE.get, horizontal=True, key="new_kind")
    with st.form("eng_form", clear_on_submit=True):
        if kind == "counsel":
            st.caption("Counsel: a senior expert embedded with the client 2–3 days a week, up to 12 months, "
                       "with monthly strategic reviews.")
            a, b, c, d = st.columns(4)
            status = a.selectbox("Status", ["scheduled", "active", "completed", "cancelled"], format_func=X.STATUS.get)
            start_on = b.date_input("Start", value=None)
            end_on = c.date_input("End (≤ 12 months)", value=None)
            dpw = d.number_input("Days per week", min_value=0.5, max_value=5.0, value=2.5, step=0.5)
            call_date, when_t, dur = None, None, None
        else:
            a, b, c, d = st.columns(4)
            status = a.selectbox("Status", ["completed", "scheduled", "cancelled", "no_show"], format_func=X.STATUS.get)
            call_date = b.date_input("Date", value=None)
            when_t = c.time_input("Time (scheduled calls)", value=None)
            dur = d.number_input("Minutes", min_value=0, max_value=600, value=60, step=15)
            start_on = end_on = dpw = None
        a, b, c = st.columns(3)
        names = X.analysts()
        la = a.selectbox("Lead analyst", names + ["Other (type below)"], index=None)
        la_other = a.text_input("Other analyst", label_visibility="collapsed", placeholder="Other analyst's name")
        client = b.text_input("Client", help="Hidden from anything client-facing; demo mode shows fictional data only.")
        role = c.radio(f"{e['full_name']}'s role", ["lead_expert", "respondent"], format_func=X.ROLE.get, horizontal=True,
                       index=1 if kind != "counsel" else 0)
        co = []
        if kind == "opinion":
            co = st.multiselect("Other experts on this Opinion (as Regular)", others, format_func=lambda x: E[x]["full_name"])
        notes = st.text_input("Notes")
        if st.form_submit_button("Add engagement", type="primary", icon=":material/add:", disabled=not user):
            when = None
            if call_date and when_t:
                when = datetime.combine(call_date, when_t).astimezone(timezone.utc).isoformat()
            fields = {"kind": kind, "status": status, "call_date": call_date, "scheduled_at": when, "duration_min": dur or None,
                      "lead_analyst": la_other.strip() if la == "Other (type below)" else la, "client_name": client.strip() or None,
                      "start_on": start_on, "end_on": end_on, "days_per_week": dpw, "notes": notes.strip() or None,
                      "title": f"{X.SERVICE[kind]} · {e['full_name']}"}
            try:
                X.save_engagement(db, fields, [(e["id"], role)] + [(x, "respondent") for x in co], user)
                reload("Engagement added.")
            except ValueError as err:
                st.error(str(err))
    manual = [g for g in e["engagements"] if not g["transcripts"]]
    if manual:
        st.markdown("#### Update or delete (engagements without a transcript)")
        gid = st.selectbox("Engagement", [g["id"] for g in manual], index=None, key="upd_eng",
                           format_func=lambda i: next(f"{X._eng_date(g)} · {X.SERVICE.get(g['kind'])} · {X.STATUS.get(g.get('status'))}"
                                                      for g in manual if g["id"] == i))
        if gid:
            g = next(g for g in manual if g["id"] == gid)
            a, b, c = st.columns([2, 1, 1])
            opts = ["scheduled", "active", "completed", "cancelled"] if g["kind"] == "counsel" else ["scheduled", "completed", "cancelled", "no_show"]
            new = a.selectbox("Status", opts, index=opts.index(g.get("status")) if g.get("status") in opts else 0,
                              format_func=X.STATUS.get, key="upd_status")
            if b.button("Save status", icon=":material/save:", disabled=not user):
                db.table("engagements").update({"status": new, "updated_at": X._now()}).eq("id", gid).execute()
                reload("Status updated.")
            if c.button("Delete", icon=":material/delete:", disabled=not user or bool(g.get("gcal_event_id")),
                        help="Calendar events are removed by deleting them in the calendar."):
                X.delete_engagement(db, gid)
                reload("Engagement deleted.")

# What they've said ---------------------------------------------------------------------
with tabs[4]:
    if not e["claims"]:
        st.info("No claims on record.")
    else:
        kinds = sorted({c["kind"] for c in e["claims"]})
        kk = st.multiselect("Claim types", kinds, default=kinds)
        fc = st.checkbox("Checkable forecasts only")
        cl = [c for c in e["claims"] if c["kind"] in kk and (c["is_falsifiable"] or not fc)]
        cl.sort(key=lambda c: (c.get("observed_at") or ""), reverse=True)
        st.dataframe(pd.DataFrame([{"Said": c.get("observed_at") or "", "Type": c["kind"],
                                    "Claim": c["claim_text"], "Resolves by": c.get("horizon_end") or "",
                                    "Outcome": (c["resolution"] or {}).get("outcome") or "",
                                    "Reviewed": c["review_state"]} for c in cl]),
                     hide_index=True, width="stretch", column_config={"Claim": st.column_config.TextColumn(width="large")})
        st.caption("Outcomes are internal only: never shown to clients or experts as a score.")
        if e["disagreements"]:
            try:
                st.page_link("pages/4_Disagreements.py", label=f"{e['disagreements']} disagreement(s) with other experts →", icon=":material/compare_arrows:")
            except Exception:
                pass

# Edit & import -------------------------------------------------------------------------
with tabs[5]:
    st.markdown("#### Profile details")
    with st.form("profile_form"):
        a, b, c = st.columns(3)
        title = a.text_input("Current title", value=e.get("current_title") or "")
        org = b.text_input("Current organisation", value=e.get("org") or "")
        sen = c.text_input("Seniority", value=e.get("seniority") or "", placeholder="e.g. Director")
        a, b, c = st.columns(3)
        city = a.text_input("City", value=e.get("city") or "")
        cc = b.text_input("Country (2 letters)", value=e.get("country_code") or "", max_chars=2)
        langs = c.text_input("Languages (comma-separated)", value=", ".join(e.get("languages") or []))
        li = st.text_input("LinkedIn profile link", value=e.get("linkedin_url") or "", placeholder="https://www.linkedin.com/in/…")
        notes = st.text_area("Analyst notes (written by a person)", value=e.get("analyst_notes") or "", height=100)
        a, b, c = st.columns([1, 1, 2])
        otc = a.checkbox("Open to Counsel placements", value=bool(e.get("open_to_counsel")))
        dnu = b.checkbox("Do not use", value=bool(e.get("do_not_use")))
        dnr = c.text_input("Do-not-use reason", value=e.get("do_not_use_reason") or "")
        if st.form_submit_button("Save profile", type="primary", icon=":material/save:", disabled=not user):
            try:
                X.save_expert(db, e["id"], {"current_title": title.strip() or None, "seniority": sen.strip() or None,
                                            "city": city.strip() or None, "country_code": cc,
                                            "languages": [x.strip() for x in langs.split(",") if x.strip()],
                                            "linkedin_url": li.strip() or None, "analyst_notes": notes.strip() or None,
                                            "open_to_counsel": otc, "do_not_use": dnu,
                                            "do_not_use_reason": dnr.strip() or None}, user,
                              org_name=org if org.strip() != (e.get("org") or "") else None)
                reload("Profile saved.")
            except ValueError as err:
                st.error(str(err))

    st.markdown("#### Import from LinkedIn or a CV")
    st.caption("On the expert's LinkedIn profile: **More → Save to PDF**, then upload it here (or upload their CV). "
               "Claude reads it (about $0.002) and proposes changes; nothing is saved until you approve. "
               "No scraping: LinkedIn's terms forbid it.")
    a, b = st.columns([3, 1])
    up = a.file_uploader("LinkedIn PDF or CV", type=["pdf", "docx", "txt"], key="imp_file")
    src = b.radio("This is", ["linkedin_pdf", "cv"], format_func={"linkedin_pdf": "LinkedIn PDF", "cv": "CV"}.get)
    if b.button("Read document", type="primary", icon=":material/description:", disabled=not (user and up)):
        with st.spinner("Reading…"):
            try:
                row, cost = X.read_document(db, e, up.name, up.getvalue(), src, user)
                reload(f"Read {up.name} (${cost:.4f}). Review the proposed changes below.")
            except (ValueError, PermissionError) as err:
                st.error(str(err))
    if st.button("Refresh from LinkedIn (enrichment vendor)", disabled=not user,
                 help="Placeholder: needs a Surfe or ScrapIn account (spec §4.1)."):
        try:
            X.fetch_vendor(db, e)
        except X.VendorNotConfigured as err:
            st.info(str(err))

    for imp in X.pending_imports(db, e["id"]):
        p = imp["proposed"]
        with st.container(border=True):
            st.markdown(f"**Proposed from {imp['file_name'] or imp['source']}** · read {imp['created_at'][:16].replace('T', ' ')} by {imp.get('created_by') or '?'}")
            if p.get("full_name") and p["full_name"].lower() != e["full_name"].lower():
                st.warning(f"The document is for **{p['full_name']}**, but this profile is **{e['full_name']}**. Check it's the right person.")
            if p.get("notes"):
                st.caption(p["notes"])
            with st.form(f"imp_{imp['id']}"):
                fields = []
                for f, lab in (("current_title", "Title"), ("current_org", "Organisation"), ("city", "City"),
                               ("country_code", "Country"), ("languages", "Languages")):
                    v = ", ".join(p.get(f) or []) if f == "languages" else p.get(f)
                    if v:
                        old = ", ".join(e.get("languages") or []) if f == "languages" else (e.get("org") if f == "current_org" else e.get(f))
                        if st.checkbox(f"{lab}: {old or '–'} → **{v}**", value=not old, key=f"f_{imp['id']}_{f}"):
                            fields.append(f)
                jobs = []
                if p.get("employment"):
                    st.markdown("Roles")
                    for i, j in enumerate(p["employment"]):
                        if st.checkbox(f"{j['org_name']} · {j.get('title') or ''} · {(j.get('started_on') or '?')[:7]} → "
                                       f"{'present' if j['is_current'] else (j.get('ended_on') or '?')[:7]}",
                                       value=True, key=f"j_{imp['id']}_{i}"):
                            jobs.append(i)
                tags = []
                if p.get("expertise"):
                    st.markdown("Claimed expertise (source: " + ("LinkedIn" if imp["source"] == "linkedin_pdf" else "CV") + ")")
                    for i, t in enumerate(p["expertise"]):
                        if st.checkbox(f"{node_label(t['node_id'])} · level {t['level']}"
                                       + (f" · _{t['evidence'][:120]}_" if t.get("evidence") else ""),
                                       value=True, key=f"t_{imp['id']}_{i}"):
                            tags.append(i)
                if p.get("dropped_tags"):
                    st.caption("Not in the taxonomy, left out: " + ", ".join(x for x in p["dropped_tags"] if x))
                a, b = st.columns(2)
                go = a.form_submit_button("Apply ticked changes", type="primary", icon=":material/done_all:", disabled=not user)
                drop = b.form_submit_button("Discard", icon=":material/close:", disabled=not user)
            if go:
                r = X.apply_import(db, imp, e, {"fields": fields, "jobs": jobs, "tags": tags}, user)
                reload(f"Applied: {r['fields']} field(s), {r['jobs']} role(s), {r['tags']} expertise tag(s).")
            if drop:
                X.discard_import(db, imp["id"], user)
                reload("Discarded.")
