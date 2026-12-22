"""Seven days of MOCK Nginx access logs for a fictional telecom website.

    webincident mock          # writes data/access.log.gz and data/changes.json

What the week contains:
  - normal traffic with a daily rhythm: page loads, the API calls each page makes once it
    has loaded, a few 404s and slow responses, and a trickle of harmless JS errors
    (browser extensions, third-party scripts) reported by the error beacon
  - Tue 10 Nov 10:30  GTM version 186 "Update GA4 configuration": harmless
  - Mon 09 Nov 09:00  website release w-2026.11.3: harmless
  - Thu 12 Nov 14:01  GTM version 187 "Add promo banner (Custom HTML)": the tag throws a
                      TypeError on /recharge and /addons. Pages still return 200, but the
                      page script stops, so the follow-on API calls collapse. Rolled back
                      with version 188 at 17:05, about 3 hours later.
  - Sat 14 Nov 21:00  the bill service fails for 20 minutes (502/504 on /api/bill/summary)
                      with no change beforehand: a back-end incident, not a tag problem

IP addresses come from the documentation ranges (192.0.2.0/24, 198.51.100.0/24,
203.0.113.0/24), so no real address appears.
"""

from __future__ import annotations

import gzip
import json
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode

import numpy as np
import pandas as pd

START = datetime(2026, 11, 9)  # Monday, local time (+04:00)
DAYS = 7
SITE = "https://www.example-telecom.com"
TZ = "+0400"
GTM_ID = "GTM-EXMPL1"

PAGE_SHARE = {"/": 0.30, "/recharge": 0.22, "/bill-pay": 0.14, "/shop": 0.14, "/login": 0.12, "/addons": 0.08}
FOLLOW = {  # page -> (api path, method, probability the page makes the call)
    "/": ("/api/home/offers", "GET", 0.93),
    "/recharge": ("/api/recharge/plans", "GET", 0.95),
    "/bill-pay": ("/api/bill/summary", "GET", 0.94),
    "/shop": ("/api/catalog", "GET", 0.92),
    "/addons": ("/api/addons", "GET", 0.93),
    "/login": ("/api/auth/otp", "POST", 0.62),
}
SECOND_STEP = {"/recharge": ("/api/recharge/checkout", "POST", 0.12), "/shop": ("/api/cart", "POST", 0.08)}
UAS = [
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1",
    "Mozilla/5.0 (Linux; Android 15; SM-S928B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36",
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Safari/605.1.15",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:132.0) Gecko/20100101 Firefox/132.0",
]
UA_P = [0.30, 0.25, 0.10, 0.20, 0.08, 0.07]

CHANGES = [
    {"time": "2026-11-09T09:00", "type": "release", "id": "w-2026.11.3", "title": "Website release: footer and FAQ updates", "author": "Web team"},
    {"time": "2026-11-10T10:30", "type": "gtm", "id": "186", "title": "Update GA4 configuration", "author": "Analytics"},
    {"time": "2026-11-12T14:01", "type": "gtm", "id": "187", "title": "Add promo banner (Custom HTML)", "author": "Marketing agency"},
    {"time": "2026-11-12T17:05", "type": "gtm", "id": "188", "title": "Rollback to version 186", "author": "Analytics"},
]  # fmt: skip
BROKEN = (datetime(2026, 11, 12, 14, 2), datetime(2026, 11, 12, 17, 5), {"/recharge", "/addons"})
BACKEND = (datetime(2026, 11, 14, 21, 0), datetime(2026, 11, 14, 21, 20), "/api/bill/summary")

NOISE_ERRORS = [  # (message, source) harmless background errors
    ("ResizeObserver loop completed with undelivered notifications.", f"{SITE}/static/app.js"),
    ("Script error.", ""),
    ("TypeError: Failed to fetch", f"{SITE}/static/app.js"),
    ("ReferenceError: __gCrWeb is not defined", ""),
    ("Uncaught SecurityError: Failed to read the 'localStorage' property", "https://connect.example-ads.net/pixel.js"),
]
BAD_TAG = ("TypeError: Cannot read properties of null (reading 'appendChild')",
           f"https://www.googletagmanager.com/gtm.js?id={GTM_ID}")  # fmt: skip


def _gtm_version(ts: np.ndarray) -> np.ndarray:
    out = np.full(len(ts), "185", dtype=object)
    for c in CHANGES:
        if c["type"] == "gtm":
            out[ts >= np.datetime64(c["time"])] = c["id"]
    return out


def _diurnal(minutes: np.ndarray) -> np.ndarray:
    h = (minutes % 1440) / 60
    shape = 0.25 + 0.55 * np.exp(-((h - 13) ** 2) / 8) + 1.0 * np.exp(-((h - 21.5) ** 2) / 6)
    shape = np.where(h < 6, 0.12 + 0.08 * h / 6, shape)
    dow = (minutes // 1440) % 7  # 0 = Monday
    return shape * np.where(dow >= 5, 1.15, 1.0)


def generate(seed: int = 3, avg_page_views_per_min: float = 100) -> tuple[pd.DataFrame, list[dict]]:
    rng = np.random.default_rng(seed)
    n_min = DAYS * 1440
    minutes = np.arange(n_min)
    base = _diurnal(minutes)
    base = base / base.mean() * avg_page_views_per_min
    t0 = np.datetime64(START)
    rows = []

    broken_from, broken_to, broken_pages = (np.datetime64(BROKEN[0]), np.datetime64(BROKEN[1]), BROKEN[2])
    be_from, be_to, be_path = np.datetime64(BACKEND[0]), np.datetime64(BACKEND[1]), BACKEND[2]

    for page, share in PAGE_SHARE.items():
        lam = base * share
        minute_start = t0 + minutes.astype("timedelta64[m]")
        in_broken = (minute_start >= broken_from) & (minute_start < broken_to) & (page in broken_pages)
        lam = np.where(in_broken, lam * 1.15, lam)  # customers reload a page that does not work
        counts = rng.poisson(lam)
        n = int(counts.sum())
        ts = np.repeat(minute_start, counts) + rng.integers(0, 60, n).astype("timedelta64[s]")
        ua = rng.choice(len(UAS), n, p=UA_P)
        ip = rng.integers(0, 3 * 254, n)
        broken = (ts >= broken_from) & (ts < broken_to) & (page in broken_pages)
        status = np.where(rng.random(n) < 0.04, 304, 200)
        rows.append(pd.DataFrame({"ts": ts, "method": "GET", "path": page, "status": status, "ref": "-",
                                  "ua": ua, "ip": ip, "rt": rng.lognormal(-2.3, 0.4, n), "kind": "page"}))  # fmt: skip

        api, method, p = FOLLOW[page]
        makes = rng.random(n) < p
        makes &= ~(broken & (rng.random(n) < 0.95))  # page script stopped
        k = int(makes.sum())
        a_ts = ts[makes] + rng.integers(1, 6, k).astype("timedelta64[s]")
        a_rt = rng.lognormal(-1.8, 0.45, k)
        a_status = np.where(rng.random(k) < 0.001, 500, 200)
        if api == be_path:
            hit = (a_ts >= be_from) & (a_ts < be_to)
            fail = hit & (rng.random(k) < 0.7)
            a_status = np.where(fail, np.where(rng.random(k) < 0.6, 502, 504), a_status)
            a_rt = np.where(fail & (a_status == 504), 30.0, a_rt)
        rows.append(pd.DataFrame({"ts": a_ts, "method": method, "path": api, "status": a_status, "ref": SITE + page,
                                  "ua": ua[makes], "ip": ip[makes], "rt": a_rt, "kind": "api"}))  # fmt: skip
        if page in SECOND_STEP:
            api2, m2, p2 = SECOND_STEP[page]
            sub = rng.random(k) < p2
            rows.append(pd.DataFrame({"ts": a_ts[sub] + rng.integers(20, 120, int(sub.sum())).astype("timedelta64[s]"),
                                      "method": m2, "path": api2, "status": 200, "ref": SITE + page, "ua": ua[makes][sub],
                                      "ip": ip[makes][sub], "rt": rng.lognormal(-1.2, 0.4, int(sub.sum())), "kind": "api"}))  # fmt: skip

        # JS error beacons: harmless background noise, plus the broken tag
        noise = rng.random(n) < 0.004
        bad = broken & (rng.random(n) < 0.9)
        for mask, chooser in ((noise, "noise"), (bad, "bad")):
            m = int(mask.sum())
            if not m:
                continue
            b_ts = ts[mask] + rng.integers(1, 4, m).astype("timedelta64[s]")
            versions = _gtm_version(ts[mask])  # the version live when the page loaded
            if chooser == "noise":
                pick = rng.integers(0, len(NOISE_ERRORS), m)
                msgs = [NOISE_ERRORS[i] for i in pick]
                lines = rng.integers(1, 4000, m)
            else:
                msgs = [BAD_TAG] * m
                lines = np.full(m, 1)
            qs = [urlencode({"m": msg, "s": src, "l": int(ln), "c": int(rng.integers(1, 300)), "p": page, "v": v,
                             "t": "error"}) for (msg, src), ln, v in zip(msgs, lines, versions, strict=True)]  # fmt: skip
            rows.append(pd.DataFrame({"ts": b_ts, "method": "GET", "path": [f"/collect/js-error?{q}" for q in qs],
                                      "status": 204, "ref": SITE + page, "ua": ua[mask], "ip": ip[mask],
                                      "rt": 0.001, "kind": "beacon"}))  # fmt: skip

    # background noise: 404s and bots
    n404 = int(n_min * 0.6)
    rows.append(pd.DataFrame({
        "ts": t0 + rng.integers(0, n_min * 60, n404).astype("timedelta64[s]"), "method": "GET",
        "path": rng.choice(["/wp-login.php", "/.env", "/old-offers", "/favicon.ico.bak", "/promo2024"], n404),
        "status": 404, "ref": "-", "ua": rng.choice(len(UAS), n404), "ip": rng.integers(0, 762, n404),
        "rt": rng.lognormal(-3, 0.3, n404), "kind": "noise"}))  # fmt: skip

    df = pd.concat(rows, ignore_index=True).sort_values("ts", kind="stable").reset_index(drop=True)
    return df, CHANGES


def _format(df: pd.DataFrame) -> pd.Series:
    nets = np.array(["192.0.2.", "198.51.100.", "203.0.113."])
    ip = nets[df["ip"].to_numpy() // 254] + (df["ip"].to_numpy() % 254 + 1).astype(str)
    ts = pd.to_datetime(df["ts"]).dt.strftime(f"%d/%b/%Y:%H:%M:%S {TZ}")
    ua = np.array(UAS, dtype=object)[df["ua"].to_numpy()]
    size = np.where(df["kind"] == "page", 48213, np.where(df["kind"] == "api", 2210, 0))
    return (
        pd.Series(ip) + " - - [" + ts + '] "' + df["method"] + " " + df["path"] + ' HTTP/1.1" '
        + df["status"].astype(str) + " " + pd.Series(size).astype(str) + ' "' + df["ref"] + '" "' + pd.Series(ua)
        + '" ' + df["rt"].round(3).astype(str)
    )  # fmt: skip


def write(out_dir: Path = Path("data"), seed: int = 3) -> tuple[Path, Path, int]:
    df, changes = generate(seed)
    out_dir.mkdir(parents=True, exist_ok=True)
    log = out_dir / "access.log.gz"
    lines = _format(df)
    with gzip.open(log, "wt", encoding="utf-8", compresslevel=6) as f:
        f.write("\n".join(lines.tolist()) + "\n")
    ch = out_dir / "changes.json"
    ch.write_text(json.dumps(changes, indent=2), encoding="utf-8")
    return log, ch, len(lines)


def write_sample(log: Path, out: Path, start: str = "12/Nov/2026:13:50", end: str = "12/Nov/2026:14:10") -> int:
    """A small excerpt around the incident, small enough to keep in the repository."""
    n = 0
    with gzip.open(log, "rt", encoding="utf-8") as f, out.open("w", encoding="utf-8") as o:
        for line in f:
            stamp = line.split("[", 1)[1][:17]
            if start <= stamp <= end and stamp.startswith(start[:11]):
                o.write(line)
                n += 1
    return n


def last_timestamp(df: pd.DataFrame) -> datetime:
    return pd.Timestamp(df["ts"].max()).to_pydatetime() + timedelta(seconds=1)
