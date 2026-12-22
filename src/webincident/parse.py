"""Read Nginx/Apache access logs into per-minute metrics.

Supported formats (set log_format in config.yaml):

    combined      $remote_addr - $remote_user [$time_local] "$request" $status $body_bytes_sent
                  "$http_referer" "$http_user_agent"
    combined_rt   the same, followed by $request_time (seconds)

Files can be plain or .gz, and any size: they are read in chunks and only per-minute totals
are kept. JS error beacons (GET /collect/js-error?m=...&s=...) are decoded from the same log.
"""

from __future__ import annotations

import gzip
import io
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pandas as pd

from webincident.config import Config

LINE = (
    r'^(?P<ip>\S+) \S+ \S+ \[(?P<time>[^\]]+)\] "(?P<method>[A-Z]+) (?P<target>\S+)[^"]*" '
    r'(?P<status>\d{3}) (?P<bytes>\S+) "(?P<referer>[^"]*)" "(?P<ua>[^"]*)"(?: (?P<rt>[\d.]+))?'
)


@dataclass
class Metrics:
    """Per-minute totals. Times are local, as written in the log."""

    page_views: pd.DataFrame  # minute x page
    follow_ons: pd.DataFrame  # minute x page: expected follow-on calls made from the page
    requests: pd.DataFrame  # minute x page: all requests for the page and its APIs
    server_errors: pd.DataFrame  # minute x page: 5xx on the page or its APIs
    latency: pd.DataFrame  # minute x page: mean response time of its APIs (seconds)
    js_errors: pd.DataFrame  # one row per beacon: minute, page, message, source, version
    lines: int = 0
    unparsed: int = 0
    first: pd.Timestamp | None = None
    last: pd.Timestamp | None = None
    extra: dict = field(default_factory=dict)


def _open(path: Path) -> io.TextIOBase:
    if path.suffix == ".gz":
        return gzip.open(path, "rt", encoding="utf-8", errors="replace")
    return path.open("r", encoding="utf-8", errors="replace")


def _chunks(paths: Iterable[Path], size: int) -> Iterator[list[str]]:
    buf: list[str] = []
    for p in paths:
        with _open(Path(p)) as f:
            for line in f:
                buf.append(line.rstrip("\n"))
                if len(buf) >= size:
                    yield buf
                    buf = []
    if buf:
        yield buf


def parse_lines(lines: list[str]) -> pd.DataFrame:
    """Parsed fields for a list of log lines; lines that do not match are dropped."""
    df = pd.Series(lines, dtype="string").str.extract(LINE)
    df = df.dropna(subset=["time"])
    if df.empty:
        return df
    df["time"] = pd.to_datetime(df["time"], format="%d/%b/%Y:%H:%M:%S %z", errors="coerce")
    df = df.dropna(subset=["time"])
    df["time"] = df["time"].dt.tz_localize(None)  # keep the local time written in the log
    df["status"] = df["status"].astype(int)
    df["rt"] = pd.to_numeric(df["rt"], errors="coerce")
    df["path"] = df["target"].str.split("?", n=1).str[0]
    df["ref_path"] = df["referer"].str.replace(r"^https?://[^/]+", "", regex=True).str.split("?", n=1).str[0]
    df.loc[df["referer"] == "-", "ref_path"] = pd.NA
    df["minute"] = df["time"].dt.floor("min")
    return df


def decode_beacon(target: str) -> dict:
    q = parse_qs(urlsplit(target).query, keep_blank_values=True)
    get = lambda k: (q.get(k) or [""])[0]  # noqa: E731
    return {"message": get("m")[:300], "source": get("s")[:300], "page": get("p") or "", "version": get("v"),
            "line": get("l"), "kind": get("t") or "error"}  # fmt: skip


def read_logs(paths: Iterable[Path | str], cfg: Config, chunk: int = 400_000) -> Metrics:
    pages = set(cfg.pages)
    api_page = cfg.api_to_page
    parts: dict[str, list[pd.Series]] = {k: [] for k in ("pv", "fo", "req", "err", "lat_sum", "lat_n", "err_path")}
    beacons: list[dict] = []
    total = unparsed = 0
    first = last = None
    for lines in _chunks([Path(p) for p in paths], chunk):
        total += len(lines)
        df = parse_lines(lines)
        unparsed += len(lines) - len(df)
        if df.empty:
            continue
        first = df["time"].min() if first is None else min(first, df["time"].min())
        last = df["time"].max() if last is None else max(last, df["time"].max())

        is_page = df["path"].isin(pages) & (df["method"] == "GET") & (df["status"] < 400)
        parts["pv"].append(df[is_page].groupby(["minute", "path"]).size())
        owner = df["path"].map(api_page)
        expected = owner.notna() & (owner == df["ref_path"])
        parts["fo"].append(df[expected].assign(page=owner).groupby(["minute", "page"]).size())
        group = df["path"].where(df["path"].isin(pages), owner)
        g = df.assign(page=group)[group.notna()]
        parts["req"].append(g.groupby(["minute", "page"]).size())
        parts["err"].append(g[g["status"] >= 500].groupby(["minute", "page"]).size())
        parts["err_path"].append(df[df["status"] >= 500].groupby(["minute", "path", "status"]).size())
        api = g[g["path"] != g["page"]]
        parts["lat_sum"].append(api.groupby(["minute", "page"])["rt"].sum())
        parts["lat_n"].append(api.groupby(["minute", "page"])["rt"].count())

        b = df[df["path"] == cfg.beacon_path]
        for minute, target, ref in zip(b["minute"], b["target"], b["ref_path"], strict=True):
            d = decode_beacon(target)
            d["minute"] = minute
            d["page"] = d["page"] or (ref if isinstance(ref, str) else "")
            beacons.append(d)

    def table(key: str) -> pd.DataFrame:
        if not parts[key]:
            return pd.DataFrame()
        s = pd.concat(parts[key]).groupby(level=[0, 1]).sum()
        return s.unstack(fill_value=0).sort_index()

    pv, fo, req, err = table("pv"), table("fo"), table("req"), table("err")
    lat_n = table("lat_n")
    lat = table("lat_sum") / lat_n.where(lat_n > 0) if not lat_n.empty else pd.DataFrame()
    if first is not None:
        idx = pd.date_range(first.floor("min"), last.floor("min"), freq="min")
        cols = list(cfg.pages)
        pv, fo, req, err = (t.reindex(index=idx, columns=cols, fill_value=0) for t in (pv, fo, req, err))
        lat = lat.reindex(index=idx, columns=cols)
    js = pd.DataFrame(beacons, columns=["minute", "page", "message", "source", "version", "line", "kind"])
    err_paths = (pd.concat(parts["err_path"]).groupby(level=[0, 1, 2]).sum().rename("n").reset_index()
                 if parts["err_path"] else pd.DataFrame(columns=["minute", "path", "status", "n"]))  # fmt: skip
    return Metrics(pv, fo, req, err, lat, js, total, unparsed, first, last, extra={"server_error_paths": err_paths})
