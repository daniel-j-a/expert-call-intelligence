"""
Check forecasts against free public price data (Tier 1 stand-in for automated resolution, spec §14).

Source: the World Bank "Pink Sheet" (Commodity Price Data), monthly averages, free to download,
updated at the start of each month: https://www.worldbank.org/en/research/commodity-markets
GBP prices use the monthly GBP/USD average from FRED (series EXUSUK), also free, no key.

Python decides the outcome by the tolerance rules fixed in the spec (resolution_ops.TOLERANCE_RULES).
Claude is not involved. What a forecast is checked against is a small hand-written rule (RULES below),
so only forecasts with a rule can be checked this way; the rest are still resolved by hand. A rule
says which series, which months, and whether the forecast is "above X in month M", "stays above X
through a window", "falls below X at some point", or a spread between two series.

Limits, stated on every result: monthly averages hide days that dipped or spiked within the month,
and a proxy series is named as such. The outcome is a proposal; a person records it.
"""

import csv
import io
import re
import time
from pathlib import Path

PINK_PAGE = "https://www.worldbank.org/en/research/commodity-markets"
PINK_LINK = re.compile(r"https://thedocs\.worldbank\.org/en/doc/[0-9a-f-]+/related/CMO-Historical-Data-Monthly\.xlsx")
# GBP/USD, monthly average. Bank of England first (reachable from the Modal servers); FRED as a fallback
# (FRED times out from Modal's network, 2026-12-07).
BOE_URL = ("https://www.bankofengland.co.uk/boeapps/database/_iadb-fromshowcolumns.asp?csv.x=yes&Datefrom=01/Jan/2020"
           "&Dateto=now&SeriesCodes=XUMAUSS&CSVF=TN&UsingCodes=Y&VPD=Y&VFD=N")
BOE_PAGE = BOE_URL     # the CSV the figures come from
FX_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=EXUSUK"
FX_PAGE = "https://fred.stlouisfed.org/series/EXUSUK"
CACHE = Path("/tmp/pink_sheet_cache.xlsx")
CACHE_HOURS = 12

# Pink Sheet column -> (our key, unit as published)
COLUMNS = {"Cocoa": "cocoa", "Coconut oil": "coconut_oil", "Palm oil": "palm_oil",
           "Palm kernel oil": "palm_kernel_oil", "Soybean oil": "soybean_oil", "Coffee, Arabica": "arabica"}
LABEL = {"cocoa": "Cocoa", "coconut_oil": "Coconut oil", "palm_oil": "Palm oil", "palm_kernel_oil": "Palm kernel oil",
         "soybean_oil": "Soybean oil", "arabica": "Arabica coffee"}


def _get(url, timeout=60):
    import requests
    r = requests.get(url, timeout=timeout, headers={"User-Agent": "Mozilla/5.0 (research tool)"})
    r.raise_for_status()
    return r


def pink_sheet():
    """{series key: {'YYYY-MM': value}} in the published units ($/kg for cocoa and coffee, $/mt for the oils)."""
    import openpyxl
    if not CACHE.exists() or time.time() - CACHE.stat().st_mtime > CACHE_HOURS * 3600:
        link = PINK_LINK.search(_get(PINK_PAGE).text)
        if not link:
            raise RuntimeError("Couldn't find the Pink Sheet download link on the World Bank page")
        CACHE.write_bytes(_get(link.group(0), 120).content)
    wb = openpyxl.load_workbook(CACHE, read_only=True, data_only=True)
    rows = list(wb["Monthly Prices"].iter_rows(values_only=True))
    updated = next((str(r[0]) for r in rows[:6] if r and r[0] and "Updated" in str(r[0])), "")
    head = rows[4]
    cols = {COLUMNS[h]: i for i, h in enumerate(head) if h in COLUMNS}
    out = {k: {} for k in cols}
    for r in rows[6:]:
        if r and r[0] and re.match(r"\d{4}M\d{2}$", str(r[0])):
            month = f"{str(r[0])[:4]}-{str(r[0])[5:]}"
            for k, i in cols.items():
                v = r[i]
                if isinstance(v, (int, float)):
                    out[k][month] = float(v)
    out["_updated"] = updated
    return out


def usd_per_gbp():
    """{'YYYY-MM': USD per GBP}, monthly average, plus '_source' naming where it came from."""
    from datetime import datetime
    errors = []
    try:   # Bank of England series XUMAUSS: spot US$ into sterling, monthly average
        rows = list(csv.reader(io.StringIO(_get(BOE_URL, timeout=20).text)))[1:]
        out = {datetime.strptime(r[0].strip(), "%d %b %Y").strftime("%Y-%m"): float(r[1]) for r in rows if len(r) >= 2 and r[1].strip()}
        if out:
            return {**out, "_source": ("Bank of England (XUMAUSS)", BOE_PAGE)}
        errors.append("Bank of England returned no rows")
    except Exception as e:
        errors.append(f"Bank of England: {type(e).__name__}")
    try:
        rows = csv.reader(io.StringIO(_get(FX_URL, timeout=20).text))
        next(rows)
        out = {r[0][:7]: float(r[1]) for r in rows if len(r) == 2 and r[1] not in ("", ".")}
        return {**out, "_source": ("FRED (EXUSUK)", FX_PAGE)}
    except Exception as e:
        errors.append(f"FRED: {type(e).__name__}")
    raise RuntimeError("GBP/USD unavailable (" + "; ".join(errors) + ")")


# ---------------------------------------------------------------------------
# Rules for specific forecasts (matched on the start of the claim text)
# ---------------------------------------------------------------------------
# series: key, or (a, b) for a - b.  unit: 'USD/t' | 'GBP/t'.  how: level | all | any
RULES = [
    {"match": "London cocoa futures will be above 6,000 pounds", "series": "cocoa", "unit": "GBP/t", "op": ">",
     "threshold": 6000, "how": "level", "start": "2026-09", "end": "2026-09",
     "says": "London cocoa above £6,000/t at the end of September 2026",
     "caveat": "ICCO/World Bank cocoa price in USD converted at the monthly GBP/USD average, used for London futures."},
    {"match": "London cocoa prices will stay above 5,000 GBP", "series": "cocoa", "unit": "GBP/t", "op": ">",
     "threshold": 5000, "how": "all", "start": "2026-02", "end": "2026-09",
     "says": "London cocoa stays above £5,000/t from the call (February 2026) to the end of September 2026",
     "caveat": "Monthly averages: a dip within a month would not show. USD price converted to GBP."},
    {"match": "London cocoa futures will fall below 4,000 pounds", "series": "cocoa", "unit": "GBP/t", "op": "<",
     "threshold": 4000, "how": "any", "start": "2026-03", "end": "2026-09",
     "says": "London cocoa falls below £4,000/t at some point between the call (March 2026) and September 2026",
     "caveat": "Monthly averages, USD converted to GBP. Cocoa was already below £4,000 when the call took place, so this is a weak hit."},
    {"match": "Crude palm kernel oil will be above 2,100", "series": "palm_kernel_oil", "unit": "USD/t", "op": ">",
     "threshold": 2100, "how": "level", "start": "2026-06", "end": "2026-06",
     "says": "Palm kernel oil above $2,100/t at the end of June 2026",
     "caveat": "World Bank palm kernel oil price (monthly average for June)."},
    {"match": "Coconut oil will trade at a premium of more than 300", "series": ("coconut_oil", "palm_kernel_oil"),
     "unit": "USD/t", "op": ">", "threshold": 300, "how": "all", "start": "2026-07", "end": "2026-09",
     "says": "Coconut oil trades more than $300/t above palm kernel oil through the third quarter of 2026",
     "caveat": "World Bank monthly averages for coconut oil minus palm kernel oil, July to September 2026."},
    {"match": "The palm olein discount to soybean oil will narrow to below 50 US dollars a tonne by the end of Q2",
     "series": ("soybean_oil", "palm_oil"), "unit": "USD/t", "op": "<", "threshold": 50, "how": "level",
     "start": "2026-06", "end": "2026-06",
     "says": "Palm olein's discount to soybean oil narrows below $50/t by the end of Q2 2026",
     "caveat": "Proxy: the World Bank publishes palm oil, not palm olein. Spread = soybean oil minus palm oil, June 2026 average."},
]


def rule_for(claim_text):
    t = (claim_text or "").strip()
    return next((r for r in RULES if t.startswith(r["match"])), None)


def _months(start, end):
    y, m = int(start[:4]), int(start[5:])
    out = []
    while f"{y}-{m:02d}" <= end:
        out.append(f"{y}-{m:02d}")
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def _shift(month, n):
    i = int(month[:4]) * 12 + int(month[5:]) - 1 + n
    return f"{i // 12}-{i % 12 + 1:02d}"


def _series(rule, ps, fx):
    """{'YYYY-MM': value in rule['unit']}"""
    def one(key):
        s = ps[key]
        if key in ("cocoa", "arabica"):                    # published in $/kg
            s = {m: v * 1000 for m, v in s.items()}
        if rule["unit"] == "GBP/t":
            s = {m: v / fx[m] for m, v in s.items() if m in fx}
        return s
    a = rule["series"]
    if isinstance(a, tuple):
        x, y = one(a[0]), one(a[1])
        return {m: x[m] - y[m] for m in x if m in y}
    return one(a)


def _fmt(v, unit):
    return f"{'-' if v < 0 else ''}{'£' if unit == 'GBP/t' else '$'}{abs(v):,.0f}/t"


def evaluate(rule, ps=None, fx=None):
    """Apply the rule. Returns {outcome, tolerance_note, observed, note, evidence}."""
    ps = ps or pink_sheet()
    fx = fx if fx is not None else (usd_per_gbp() if rule["unit"] == "GBP/t" else {})
    s = _series(rule, ps, fx)
    window = [m for m in _months(rule["start"], rule["end"]) if m in s]
    if not window:
        return {"outcome": "expired_no_data", "tolerance_note": "No data published for the window yet",
                "observed": "-", "note": "The source has no figures for these months yet.", "evidence": {}}
    thr, op = rule["threshold"], rule["op"]
    ok = (lambda v: v > thr) if op == ">" else (lambda v: v < thr)
    vals = {m: s[m] for m in window}
    if rule["how"] == "level":
        decisive = vals[window[-1]]
        met = ok(decisive)
    elif rule["how"] == "all":
        decisive = min(vals.values()) if op == ">" else max(vals.values())
        met = all(ok(v) for v in vals.values())
    else:                                                        # any
        decisive = min(vals.values()) if op == "<" else max(vals.values())
        met = any(ok(v) for v in vals.values())
    near = abs(decisive - thr) <= 0.05 * abs(thr)                # spec: within 5% of the threshold
    outcome = "held" if met else ("partially_held" if near else "failed")
    month_of = lambda v: next(m for m, x in vals.items() if x == v)   # noqa: E731
    observed = (f"{_fmt(decisive, rule['unit'])} in {window[-1]}" if rule["how"] == "level" else
                f"{_fmt(decisive, rule['unit'])} ({'lowest' if (op == '>') == (rule['how'] == 'all') else 'highest'} month, {month_of(decisive)})")
    gap = (decisive - thr) / abs(thr)
    tol = (f"Threshold rule: {rule['says']}. Decisive figure {_fmt(decisive, rule['unit'])} vs threshold "
           f"{_fmt(thr, rule['unit'])} ({gap:+.0%}): " + {"held": "threshold met", "partially_held": "missed by less than 5%",
                                                          "failed": "clearly not met"}[outcome])
    first, last = _shift(rule["start"], -12), _shift(rule["end"], 3)
    series_out = [[m, round(v, 1)] for m, v in sorted(s.items()) if first <= m <= last]
    label = " − ".join(LABEL[k] for k in rule["series"]) if isinstance(rule["series"], tuple) else LABEL[rule["series"]]
    return {
        "outcome": outcome, "tolerance_note": tol, "observed": observed,
        "note": f"{rule['says']}. {rule['caveat']} Monthly figures: " +
                ", ".join(f"{m} {_fmt(v, rule['unit'])}" for m, v in vals.items()) + ".",
        "evidence": {
            "source_url": PINK_PAGE + (" · " + fx.get("_source", ("", FX_PAGE))[1] if rule["unit"] == "GBP/t" else ""),
            "source_name": f"World Bank Pink Sheet ({ps.get('_updated') or 'monthly prices'})" + (", GBP/USD from " + fx.get("_source", ("FRED",))[0] if rule["unit"] == "GBP/t" else ""),
            "observed_value": observed, "series_label": f"{label} ({rule['unit']})", "unit": rule["unit"],
            "series": series_out, "threshold": thr, "op": op, "window": [rule["start"], rule["end"]], "how": rule["how"],
        },
    }


def chart(evidence, height=260):
    """Altair line chart of the series with the threshold and the window that was checked."""
    import altair as alt
    import pandas as pd
    df = pd.DataFrame(evidence["series"], columns=["Month", "Value"])
    df["Month"] = pd.to_datetime(df["Month"] + "-01")
    w0, w1 = (pd.to_datetime(evidence["window"][0] + "-01"), pd.to_datetime(evidence["window"][1] + "-01"))
    band = alt.Chart(pd.DataFrame({"a": [w0 - pd.Timedelta(days=15)], "b": [w1 + pd.Timedelta(days=15)]})) \
        .mark_rect(color="#3B6B55", opacity=0.10).encode(x="a:T", x2="b:T")
    line = alt.Chart(df).mark_line(color="#3B6B55", point=alt.OverlayMarkDef(color="#3B6B55", size=40)).encode(
        x=alt.X("Month:T", title=None, axis=alt.Axis(format="%b %y")),
        y=alt.Y("Value:Q", title=evidence.get("series_label"), scale=alt.Scale(zero=False)),
        tooltip=[alt.Tooltip("Month:T", format="%B %Y"), alt.Tooltip("Value:Q", format=",.0f")])
    rule = alt.Chart(pd.DataFrame({"t": [evidence["threshold"]]})).mark_rule(color="#B5483A", strokeDash=[6, 4], size=2).encode(y="t:Q")
    label = alt.Chart(pd.DataFrame({"t": [evidence["threshold"]], "m": [df["Month"].min()],
                                    "text": [f"forecast threshold {evidence['threshold']:,.0f}"]})) \
        .mark_text(align="left", dy=-8, color="#B5483A", fontSize=11).encode(x="m:T", y="t:Q", text="text:N")
    return (band + line + rule + label).properties(height=height)
