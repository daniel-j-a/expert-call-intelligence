"""
Grouping for the claim and forecast lists: by commodity (from the claim's taxonomy tags), expert,
call, kind of suggestion or month. Tags are read once per page load (two queries).
"""

_NONE = ["00000000-0000-0000-0000-000000000000"]
REGULATION = "Regulation & certification"
OTHER = "Other topics"


_NODES = {"at": 0.0, "rows": None}


def _taxonomy_nodes(db, max_age=600):
    """The taxonomy barely changes: fetch it once per ten minutes, not on every page run."""
    import time
    if _NODES["rows"] is None or time.time() - _NODES["at"] > max_age:
        _NODES["rows"] = {n["id"]: n for n in db.table("taxonomy_nodes").select("id,kind,path,label").execute().data}
        _NODES["at"] = time.time()
    return _NODES["rows"]


def commodity_labels(db, claim_ids):
    """claim id -> 'Cocoa', 'Palm Oil', ... (the commodity the claim is tagged with; otherwise a
    regulation tag, otherwise 'Other topics')."""
    ids = list(claim_ids)
    if not ids:
        return {}
    nodes = _taxonomy_nodes(db)
    tags = {}
    for i in range(0, len(ids), 100):
        for r in db.table("claim_taxonomy").select("claim_id,node_id").in_("claim_id", ids[i:i + 100] or _NONE).execute().data:
            n = nodes.get(r["node_id"])
            if n:
                tags.setdefault(r["claim_id"], []).append(n)
    out = {}
    for cid in ids:
        ns = tags.get(cid, [])
        coms = sorted((n for n in ns if n["kind"] in ("commodity", "derivative")), key=lambda n: (len(n["path"].split("/")), n["path"]))
        if coms:
            parts = coms[0]["path"].split("/")
            out[cid] = parts[1] if len(parts) > 1 else parts[0]
        elif any(n["kind"] == "regulation_certification" for n in ns):
            out[cid] = REGULATION
        else:
            out[cid] = OTHER
    return out


def group_items(items, key):
    """[(label, [items])], biggest group first, 'Other topics' last. key: item -> label."""
    groups = {}
    for it in items:
        groups.setdefault(key(it) or OTHER, []).append(it)
    return sorted(groups.items(), key=lambda kv: (kv[0] == OTHER, -len(kv[1]), kv[0]))
