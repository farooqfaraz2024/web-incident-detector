"""Find incidents in the per-minute metrics and rank their likely causes.

Signals, per page and minute (only minutes with enough page views are judged):
  continuation drop   the share of page loads followed by the page's own API calls falls below
                      half its normal level: the page loads (200) but is broken in the browser
  JS error surge      error beacons per page view rise far above normal
  server errors       5xx responses on the page or its APIs rise far above normal

"Normal" is the level over the previous 24 hours, so a long incident does not quickly become
the new normal. Flagged minutes close together form an incident; incidents on several pages
at the same time are merged.

Root cause: changes (GTM publishes, website releases) in the hour before the incident are
ranked. The strongest evidence is the GTM container version carried by the error beacons:
if the new errors come from gtm.js and carry the version that was just published, that
version is the cause.
"""

from __future__ import annotations

import json
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from webincident.config import Config
from webincident.parse import Metrics

BASELINE_MIN = 1440


@dataclass
class Change:
    time: pd.Timestamp
    type: str  # gtm | release | other
    id: str
    title: str
    author: str = ""

    @property
    def label(self) -> str:
        kind = {"gtm": "GTM version", "release": "Website release"}.get(self.type, "Change")
        return f"{kind} {self.id}: {self.title}"


def load_changes(path: Path | str | None) -> list[Change]:
    """GTM publishes and releases from a JSON list or a CSV file (columns: time,type,id,title,author)."""
    if not path or not Path(path).exists():
        return []
    path = Path(path)
    if path.suffix.lower() == ".csv":
        raw = pd.read_csv(path, dtype=str).fillna("").to_dict(orient="records")
    else:
        raw = json.loads(path.read_text(encoding="utf-8"))
    return sorted(
        (
            Change(pd.Timestamp(c["time"]), c.get("type") or "other", str(c.get("id", "")), c.get("title", ""), c.get("author", ""))
            for c in raw
        ),  # fmt: skip
        key=lambda c: c.time,
    )


@dataclass
class Signals:
    """Per-minute series and baselines, minute x page."""

    page_views: pd.DataFrame
    continuation: pd.DataFrame
    continuation_base: pd.DataFrame
    js: pd.DataFrame
    js_base_rate: pd.DataFrame
    errors: pd.DataFrame
    error_rate: pd.DataFrame
    error_base_rate: pd.DataFrame
    flags: dict[str, pd.DataFrame]  # signal name -> minute x page booleans


def _rolling_ratio(num: pd.DataFrame, den: pd.DataFrame) -> pd.DataFrame:
    n = num.rolling(BASELINE_MIN, min_periods=60).sum().shift(1)
    d = den.rolling(BASELINE_MIN, min_periods=60).sum().shift(1)
    return n / d.where(d > 0)


def signals(m: Metrics, cfg: Config) -> Signals:
    det = cfg.detection
    pv = m.page_views.astype(float)
    fo = m.follow_ons.astype(float)
    cont = fo / pv.where(pv > 0)
    cont_base = _rolling_ratio(fo, pv)
    js = (m.js_errors.groupby(["minute", "page"]).size().unstack(fill_value=0)
          .reindex(index=pv.index, columns=pv.columns, fill_value=0).astype(float))  # fmt: skip
    js_base = _rolling_ratio(js, pv)
    req = m.requests.astype(float)
    err = m.server_errors.astype(float)
    err_rate = err / req.where(req > 0)
    err_base = _rolling_ratio(err, req)

    enough = pv >= det.min_page_views
    flags = {
        "continuation": enough & (cont < det.continuation_drop * cont_base),
        "js": enough & (js / pv.where(pv > 0) >= np.maximum(det.js_error_min_rate, det.js_error_factor * js_base))
        & (js >= 5),
        "server": (req >= det.min_page_views)
        & (err_rate >= np.maximum(det.server_error_min_rate, det.server_error_factor * err_base)) & (err >= 5),
    }  # fmt: skip
    flags = {k: v.fillna(False).astype(bool) for k, v in flags.items()}
    return Signals(pv, cont, cont_base, js, js_base, err, err_rate, err_base, flags)


@dataclass
class Incident:
    start: pd.Timestamp
    end: pd.Timestamp
    detected_at: pd.Timestamp
    pages: list[str]
    signals: list[str]
    verdict: str = ""
    category: str = ""  # gtm | release | server | unknown
    confidence: str = ""
    cause: Change | None = None
    recovery: Change | None = None
    evidence: list[str] = field(default_factory=list)
    impact: dict = field(default_factory=dict)
    top_errors: list[dict] = field(default_factory=list)
    suspects: list[dict] = field(default_factory=list)

    @property
    def minutes(self) -> int:
        return int((self.end - self.start) / pd.Timedelta(minutes=1)) + 1

    def to_dict(self) -> dict:
        d = asdict(self)
        for k in ("start", "end", "detected_at"):
            d[k] = str(getattr(self, k))
        for k in ("cause", "recovery"):
            c = getattr(self, k)
            d[k] = None if c is None else {**asdict(c), "time": str(c.time), "label": c.label}
        return d


def _runs(flag: pd.Series, gap: int, confirm: int) -> list[tuple[pd.Timestamp, pd.Timestamp, pd.Timestamp]]:
    """(start, end, confirmed_at) of runs of flagged minutes, allowing short gaps."""
    times = flag.index[flag.to_numpy()]
    out = []
    if not len(times):
        return out
    start = prev = times[0]
    group = [start]
    for t in times[1:]:
        if (t - prev) <= pd.Timedelta(minutes=gap + 1):
            group.append(t)
        else:
            out.append(group)
            group = [t]
        prev = t
    out.append(group)
    return [(g[0], g[-1], g[confirm - 1] + pd.Timedelta(minutes=1)) for g in out if len(g) >= confirm]


def find_incidents(sig: Signals, cfg: Config) -> list[Incident]:
    det = cfg.detection
    raw = []
    for name, fl in sig.flags.items():
        for page in fl.columns:
            for s, e, c in _runs(fl[page], det.merge_gap_minutes, det.confirm_minutes):
                raw.append((s, e, c, page, name))
    raw.sort()
    merged: list[Incident] = []
    gap = pd.Timedelta(minutes=det.merge_gap_minutes + 1)
    for s, e, c, page, name in raw:
        if merged and s <= merged[-1].end + gap:
            inc = merged[-1]
            inc.end = max(inc.end, e)
            inc.detected_at = min(inc.detected_at, c)
            inc.pages = sorted(set(inc.pages) | {page}, key=list(cfg.pages).index)
            inc.signals = sorted(set(inc.signals) | {name})
        else:
            merged.append(Incident(s, e, c, [page], [name]))
    return merged


SIGNAL_TEXT = {"continuation": "follow-on calls dropped", "js": "JavaScript errors surged", "server": "server errors (5xx)"}


def explain(inc: Incident, sig: Signals, m: Metrics, changes: list[Change], cfg: Config) -> Incident:
    det = cfg.detection
    win = slice(inc.start, inc.end)
    pages = inc.pages

    # --- evidence: follow-on drop
    pv = sig.page_views.loc[win, pages]
    cont_now = (sig.continuation.loc[win, pages] * pv).sum() / pv.sum().replace(0, np.nan)
    base = sig.continuation_base.loc[inc.start, pages]
    for p in pages:
        if "continuation" in inc.signals and pd.notna(base.get(p)) and pd.notna(cont_now.get(p)):
            inc.evidence.append(f"{p}: {cont_now[p]:.0%} of page loads made their API call, normally {base[p]:.0%}. "
                                "The page returns 200 but stops working in the browser.")  # fmt: skip

    # --- evidence: JS errors
    js = m.js_errors[(m.js_errors["minute"] >= inc.start) & (m.js_errors["minute"] <= inc.end)
                     & m.js_errors["page"].isin(pages)]  # fmt: skip
    expected_js = float((sig.js_base_rate.loc[inc.start, pages].fillna(0) * pv.sum()).sum())
    gtm_share, top_version = 0.0, None
    if len(js):
        new = js.copy()
        new["is_gtm"] = new["source"].str.contains("googletagmanager.com|gtm.js", regex=True)
        gtm_share = float(new["is_gtm"].mean())
        top_version = new.loc[new["is_gtm"], "version"].mode().iloc[0] if new["is_gtm"].any() else None
        top = new.groupby(["message", "source"]).size().sort_values(ascending=False).head(3)
        inc.top_errors = [{"message": msg, "source": src, "count": int(n)} for (msg, src), n in top.items()]
        if "js" in inc.signals:
            inc.evidence.append(f"{len(js):,} JavaScript errors reported, about {expected_js:,.0f} expected; "
                                f"{gtm_share:.0%} come from Google Tag Manager (gtm.js)"
                                + (f" and carry container version {top_version}." if top_version else "."))  # fmt: skip

    # --- evidence: server errors
    errs = m.extra["server_error_paths"]
    errs = errs[(errs["minute"] >= inc.start) & (errs["minute"] <= inc.end)]
    if "server" in inc.signals and len(errs):
        by_path = errs.groupby("path")["n"].sum().sort_values(ascending=False)
        codes = errs.groupby("status")["n"].sum().sort_values(ascending=False)
        inc.evidence.append(f"{int(by_path.sum()):,} server errors, mostly on {by_path.index[0]} "
                            f"({', '.join(f'{c}: {n}' for c, n in codes.items())}).")  # fmt: skip

    # --- suspects: changes before the incident
    lo = inc.start - pd.Timedelta(minutes=det.change_window_minutes)
    hi = inc.start + pd.Timedelta(minutes=2)
    suspects = [c for c in changes if lo <= c.time <= hi]
    scored = []
    for c in suspects:
        mins = (inc.start - c.time) / pd.Timedelta(minutes=1)
        score = 0.35 * max(0.0, 1 - max(mins, 0) / det.change_window_minutes) + 0.05
        why = [f"{abs(mins):.0f} min before the incident started"]
        if c.type == "gtm" and "js" in inc.signals and gtm_share >= 0.5:
            score += 0.25
            why.append("new errors come from GTM")
            if top_version == c.id:
                score += 0.35
                why.append(f"error beacons carry version {c.id}")
        if c.type == "release" and "continuation" in inc.signals and gtm_share < 0.5:
            score += 0.2
            why.append("page broke without GTM errors")
        if "server" in inc.signals and "js" not in inc.signals and c.type == "gtm":
            score -= 0.2
            why.append("server errors are not caused by tags")
        scored.append((score, c, why))
    scored.sort(key=lambda x: -x[0])
    inc.suspects = [{"change": c.label, "time": str(c.time), "score": round(s, 2), "why": why} for s, c, why in scored]

    # --- verdict
    server_only = "server" in inc.signals and "js" not in inc.signals and gtm_share < 0.5
    if scored and scored[0][0] >= 0.6:
        s, c, _ = scored[0]
        inc.cause, inc.category = c, c.type
        inc.confidence = "high" if s >= 0.8 else "medium"
        when = (inc.start - c.time) / pd.Timedelta(minutes=1)
        inc.verdict = (f"{c.label}, published {c.time:%a %d %b %H:%M} by {c.author or 'unknown'}, "
                       f"{when:.0f} min before the pages broke.")  # fmt: skip
    elif server_only:
        inc.category, inc.confidence = "server", "high" if not suspects else "medium"
        top_path = errs.groupby("path")["n"].sum().idxmax() if len(errs) else "the back end"
        inc.verdict = (f"Server-side failure on {top_path}. No GTM or website change in the "
                       f"{det.change_window_minutes} minutes before: check the service behind it.")  # fmt: skip
    elif scored:
        s, c, _ = scored[0]
        inc.cause, inc.category, inc.confidence = c, c.type, "low"
        inc.verdict = f"Possibly {c.label} ({c.time:%H:%M}); the evidence is weak, so check other causes too."
    else:
        inc.category, inc.confidence = "unknown", "low"
        inc.verdict = "No recent change found. Check third-party scripts, the CDN and back-end services."

    # --- recovery
    near_end = [c for c in changes if inc.end - pd.Timedelta(minutes=5) <= c.time <= inc.end + pd.Timedelta(minutes=5)]
    if near_end:
        inc.recovery = near_end[0]

    # --- impact
    lost = (sig.continuation_base.loc[win, pages].ffill() * pv) - pv * sig.continuation.loc[win, pages].fillna(0)
    lost_by_page = lost.clip(lower=0).sum()
    inc.impact = {
        "page_views_affected": int(pv.sum().sum()),
        "broken_page_loads": int(lost_by_page.sum()) if "continuation" in inc.signals else 0,
        "server_errors": int(sig.errors.loc[win, pages].sum().sum()),
        "detected_after_min": int((inc.detected_at - inc.start) / pd.Timedelta(minutes=1)),
        "duration_min": inc.minutes,
    }
    ip = cfg.impact
    if ip.page in pages and "continuation" in inc.signals:
        lost_rech = float(lost_by_page.get(ip.page, 0)) * ip.checkout_rate
        inc.impact.update(lost_recharges=int(round(lost_rech)), lost_value=int(round(lost_rech * ip.average_value)))
    return inc


def analyse(m: Metrics, cfg: Config, changes: list[Change]) -> tuple[Signals, list[Incident]]:
    sig = signals(m, cfg)
    incidents = [explain(i, sig, m, changes, cfg) for i in find_incidents(sig, cfg)]
    return sig, incidents


def alert_message(inc: Incident, site: str = "") -> dict:
    """A Slack/Teams-compatible webhook payload ({"text": ...})."""
    pages = ", ".join(inc.pages)
    lines = [f":rotating_light: Web incident on {site} {pages} since {inc.start:%H:%M} ({inc.start:%d %b})",
             f"Signals: {', '.join(SIGNAL_TEXT[s] for s in inc.signals)}",
             f"Likely cause ({inc.confidence}): {inc.verdict}"]  # fmt: skip
    lines += [f"• {e}" for e in inc.evidence[:3]]
    return {"text": "\n".join(lines)}


def send_alert(webhook: str, payload: dict, timeout: float = 10) -> int:
    req = urllib.request.Request(webhook, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - webhook URL comes from the operator
        return r.status
