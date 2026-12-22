"""Build the HTML incident report (one file; data inside; Plotly.js from a CDN)."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pandas as pd

from webincident.config import Config
from webincident.detect import Change, Incident, Signals
from webincident.parse import Metrics

TEMPLATE = Path(__file__).with_name("templates") / "report.html"


def _iso(idx) -> list[str]:
    return [t.strftime("%Y-%m-%d %H:%M") for t in idx]


def _num(s: pd.Series, nd: int = 4) -> list:
    return [None if pd.isna(v) else round(float(v), nd) for v in s]


def incident_series(inc: Incident, sig: Signals, pad: int = 60) -> dict:
    lo = inc.start - pd.Timedelta(minutes=pad)
    hi = inc.end + pd.Timedelta(minutes=pad)
    w = slice(lo, hi)
    out = {"time": _iso(sig.page_views.loc[w].index), "pages": {}}
    for p in inc.pages:
        out["pages"][p] = {
            "page_views": _num(sig.page_views.loc[w, p], 0),
            "continuation": _num(sig.continuation.loc[w, p]),
            "baseline": _num(sig.continuation_base.loc[w, p]),
            "js": _num(sig.js.loc[w, p], 0),
            "server": _num(sig.errors.loc[w, p], 0),
        }
    return out


def week_series(sig: Signals, step: str = "30min") -> dict:
    pv = sig.page_views.resample(step).sum()
    fo = (sig.continuation.fillna(0) * sig.page_views).resample(step).sum()
    cont = fo / pv.where(pv >= 30)
    js = sig.js.resample(step).sum()
    err = sig.errors.resample(step).sum()
    return {
        "time": _iso(pv.index),
        "page_views": _num(pv.sum(axis=1), 0),
        "continuation": {p: _num(cont[p], 3) for p in cont.columns},
        "js": _num(js.sum(axis=1), 0),
        "server": _num(err.sum(axis=1), 0),
    }


def change_table(changes: list[Change], incidents: list[Incident], window_min: int) -> list[dict]:
    rows = []
    for c in changes:
        caused = next((i for i in incidents if i.cause is c and i.confidence in ("high", "medium")), None)
        fixed = next((i for i in incidents if i.recovery is c), None)
        near = next((i for i in incidents if pd.Timedelta(0) <= i.start - c.time <= pd.Timedelta(minutes=window_min)), None)
        status = "caused" if caused else "recovered" if fixed else "near" if near else "ok"
        rows.append({"time": str(c.time), "type": c.type, "id": c.id, "title": c.title, "author": c.author, "status": status})
    return rows


def top_errors(m: Metrics, n: int = 12) -> list[dict]:
    js = m.js_errors
    if js.empty:
        return []
    g = js.groupby(["message", "source"])
    out = g.size().rename("count").to_frame()
    out["pages"] = g["page"].agg(lambda s: sorted(set(s)))
    out["versions"] = g["version"].agg(lambda s: sorted(set(filter(None, s))))
    out["first"] = g["minute"].min().astype(str)
    out["last"] = g["minute"].max().astype(str)
    out = out.sort_values("count", ascending=False).head(n).reset_index()
    return out.to_dict(orient="records")


def render(m: Metrics, sig: Signals, incidents: list[Incident], changes: list[Change], cfg: Config,
           source_label: str = "") -> str:  # fmt: skip
    """The report as one HTML string (used by the upload page and by build)."""
    payload = {
        "generated": datetime.now().strftime("%d %b %Y %H:%M"),
        "site": cfg.site,
        "source": source_label,
        "period": [str(m.first), str(m.last)],
        "lines": m.lines,
        "unparsed": m.unparsed,
        "pages": list(cfg.pages),
        "week": week_series(sig),
        "incidents": [{**i.to_dict(), "series": incident_series(i, sig)} for i in incidents],
        "changes": change_table(changes, incidents, cfg.detection.change_window_minutes),
        "errors": top_errors(m),
        "detection": vars(cfg.detection),
    }
    data = json.dumps(payload, separators=(",", ":"), default=str).replace("</", "<\\/")
    return TEMPLATE.read_text(encoding="utf-8").replace("__DATA__", data)


def build(m: Metrics, sig: Signals, incidents: list[Incident], changes: list[Change], cfg: Config, out: Path,
          source_label: str = "") -> Path:  # fmt: skip
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(m, sig, incidents, changes, cfg, source_label), encoding="utf-8")
    return out
