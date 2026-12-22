import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pandas as pd
import pytest

from webincident.config import load_config
from webincident.detect import alert_message, analyse, load_changes, send_alert
from webincident.mockdata import write
from webincident.parse import decode_beacon, parse_lines, read_logs
from webincident.report import build

ROOT = Path(__file__).resolve().parents[1]
CFG = load_config(ROOT / "config.yaml")


@pytest.fixture(scope="session")
def week(tmp_path_factory):
    d = tmp_path_factory.mktemp("logs")
    log, changes, _ = write(d)
    m = read_logs([log], CFG)
    ch = load_changes(changes)
    sig, incidents = analyse(m, CFG, ch)
    return m, sig, incidents, ch


# ---------- parsing ----------
LINES = [
    '203.0.113.7 - - [12/Nov/2026:14:02:11 +0400] "GET /recharge?utm=x HTTP/1.1" 200 48213 "-" "Mozilla/5.0" 0.118',
    '203.0.113.7 - - [12/Nov/2026:14:02:13 +0400] "GET /api/recharge/plans HTTP/2.0" 502 0 "https://www.example-telecom.com/recharge?utm=x" "Mozilla/5.0"',
    "this is not a log line",
    '198.51.100.2 - - [12/Nov/2026:14:02:15 +0400] "GET /collect/js-error?m=TypeError%3A+x&s=https%3A%2F%2Fwww.googletagmanager.com%2Fgtm.js%3Fid%3DGTM-1&p=%2Frecharge&v=187 HTTP/1.1" 204 0 "https://www.example-telecom.com/recharge" "Mozilla/5.0" 0.001',
]


def test_parse_lines_both_formats_and_garbage():
    df = parse_lines(LINES)
    assert len(df) == 3
    assert list(df["path"]) == ["/recharge", "/api/recharge/plans", "/collect/js-error"]
    assert df["rt"].isna().tolist() == [False, True, False]  # combined (no request time) is fine
    assert df["ref_path"].iloc[1] == "/recharge"
    assert str(df["minute"].iloc[0]) == "2026-11-12 14:02:00"  # local time from the log is kept


def test_decode_beacon():
    d = decode_beacon(parse_lines(LINES)["target"].iloc[2])
    assert d["message"] == "TypeError: x" and d["version"] == "187" and d["page"] == "/recharge"
    assert d["source"].startswith("https://www.googletagmanager.com/gtm.js")


def test_read_logs_metrics(tmp_path):
    p = tmp_path / "a.log"
    p.write_text("\n".join(LINES) + "\n")
    m = read_logs([p], CFG)
    assert m.lines == 4 and m.unparsed == 1
    assert m.page_views.loc["2026-11-12 14:02", "/recharge"] == 1
    assert m.follow_ons.loc["2026-11-12 14:02", "/recharge"] == 1
    assert m.server_errors.loc["2026-11-12 14:02", "/recharge"] == 1
    assert len(m.js_errors) == 1


def test_sample_in_repo_is_readable():
    sample = ROOT / "data" / "sample_access.log"
    if not sample.exists():
        pytest.skip("run `webincident mock` first")
    m = read_logs([sample], CFG)
    assert m.unparsed == 0 and m.lines > 1000


# ---------- detection on the mock week ----------
def test_finds_exactly_the_two_planted_incidents(week):
    _, _, incidents, _ = week
    assert len(incidents) == 2
    gtm, backend = incidents
    assert gtm.pages == ["/recharge", "/addons"] and backend.pages == ["/bill-pay"]


def test_gtm_incident_is_detected_fast_and_attributed(week):
    _, _, incidents, _ = week
    inc = incidents[0]
    assert inc.start == pd.Timestamp("2026-11-12 14:02")
    assert inc.impact["detected_after_min"] <= 4
    assert inc.category == "gtm" and inc.confidence == "high" and inc.cause.id == "187"
    assert inc.recovery is not None and inc.recovery.id == "188"
    assert {"continuation", "js"} <= set(inc.signals)
    assert inc.impact["lost_recharges"] > 300
    assert "gtm.js" in inc.top_errors[0]["source"]


def test_backend_incident_is_not_blamed_on_a_tag(week):
    _, _, incidents, _ = week
    inc = incidents[1]
    assert inc.category == "server" and inc.cause is None
    assert "/api/bill/summary" in inc.verdict and inc.signals == ["server"]


def test_harmless_changes_are_not_blamed(week):
    _, _, incidents, changes = week
    blamed = {i.cause.id for i in incidents if i.cause}
    assert blamed == {"187"}
    assert {c.id for c in changes} == {"w-2026.11.3", "186", "187", "188"}


def test_report_builds(week, tmp_path):
    m, sig, incidents, ch = week
    out = build(m, sig, incidents, ch, CFG, tmp_path / "index.html", "test")
    html = out.read_text()
    data = json.loads(html.split('type="application/json">')[1].split("</script>")[0].replace("<\\/", "</"))
    assert len(data["incidents"]) == 2
    status = {c["id"]: c["status"] for c in data["changes"]}
    assert status == {"w-2026.11.3": "ok", "186": "ok", "187": "caused", "188": "recovered"}
    assert len(data["incidents"][0]["series"]["time"]) > 200


def test_alert_webhook(week):
    _, _, incidents, _ = week
    payload = alert_message(incidents[0], CFG.site)
    assert "GTM version 187" in payload["text"] and "/recharge" in payload["text"]
    got = {}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            got["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.handle_request, daemon=True).start()
    assert send_alert(f"http://127.0.0.1:{srv.server_port}/hook", payload) == 200
    assert got["body"] == payload


# ---------- the beacon in a real browser ----------
def test_beacon_reports_errors_with_masking():
    sync = pytest.importorskip("playwright.sync_api")
    beacon = (ROOT / "beacon" / "js-error-beacon.js").read_text()
    page_html = f"""<!doctype html><html><head><script>window.__gtmVersion = "187";</script>
      <script>{beacon}</script></head><body>
      <script>setTimeout(function () {{ throw new TypeError("Cannot read properties of null for sara.k@mail.example call 050 123 4567"); }}, 0);</script>
      <script>for (let i = 0; i < 8; i++) setTimeout(function () {{ throw new Error("boom " + i); }}, 10);</script>
      <script>Promise.reject(new Error("promise failed"));</script></body></html>"""
    hits = []
    try:
        with sync.sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page()
            page.route("https://www.example-telecom.com/recharge*", lambda r: r.fulfill(body=page_html, content_type="text/html"))
            page.route("**/collect/js-error*", lambda r: (hits.append(r.request.url), r.fulfill(status=204)))
            page.goto("https://www.example-telecom.com/recharge?email=x@y.z")
            page.wait_for_timeout(800)
            browser.close()
    except Exception as exc:
        pytest.skip(f"browser not available: {exc}")
    params = [{k: v[0] for k, v in parse_qs(urlsplit(u).query, keep_blank_values=True).items()} for u in hits]
    assert 1 <= len(params) <= 5  # capped per page view
    first = params[0]
    assert first["p"] == "/recharge" and first["v"] == "187" and first["t"] == "error"
    assert "sara.k" not in first["m"] and "123 4567" not in first["m"] and "[email]" in first["m"]
    assert all("email=" not in u for u in hits)  # the page's query string is never sent


# ---------- upload page ----------
def test_changes_can_be_csv(tmp_path):
    f = tmp_path / "changes.csv"
    f.write_text("time,type,id,title,author\n2026-11-12T14:01,gtm,187,Add promo banner,Agency\n2026-11-09T09:00,release,w-1,Footer,\n")
    ch = load_changes(f)
    assert [c.id for c in ch] == ["w-1", "187"]          # sorted by time
    assert ch[1].type == "gtm" and ch[0].author == ""


def test_upload_page_finds_the_gtm_incident(week, tmp_path, monkeypatch):
    from webincident import app as webapp

    m, _, incidents, _ = week
    monkeypatch.setattr(webapp, "DEFAULT_CONFIG", ROOT / "config.yaml")
    client = webapp.app.test_client()
    assert b"Find incidents" in client.get("/").data

    log, changes, _ = write(tmp_path)
    with open(log, "rb") as lf, open(changes, "rb") as cf:
        r = client.post("/scan", data={"logs": (lf, "access.log.gz"), "changes": (cf, "changes.json")},
                        content_type="multipart/form-data")
    assert r.status_code == 200
    html = r.data.decode()
    assert "Scan other logs" in html
    payload = json.loads(html.split('<script id="payload" type="application/json">')[1].split("</script>")[0])
    assert len(payload["incidents"]) == len(incidents) == 2
    assert "187" in payload["incidents"][0]["verdict"]


def test_upload_page_rejects_files_that_are_not_logs(tmp_path):
    from webincident import app as webapp

    client = webapp.app.test_client()
    f = tmp_path / "notes.log"
    f.write_text("hello\nworld\n")
    with open(f, "rb") as fh:
        r = client.post("/scan", data={"logs": (fh, "notes.log")}, content_type="multipart/form-data")
    assert r.status_code == 400 and b"No readable log lines" in r.data
    with open(f, "rb") as fh:
        r = client.post("/scan", data={"logs": (fh, "photo.png")}, content_type="multipart/form-data")
    assert r.status_code == 400 and b"look like log files" in r.data
