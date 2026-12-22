"""Local upload page: drop access logs (and optionally a changes file), get the incident report.

Run:   webincident-app        (or: python -m webincident.app)
Open:  http://127.0.0.1:8766
Uploads go to a temporary folder that is deleted as soon as the report is made.
"""

from __future__ import annotations

import dataclasses
import tempfile
from pathlib import Path

from flask import Flask, render_template, request
from werkzeug.utils import secure_filename

from webincident.config import load_config
from webincident.detect import analyse, load_changes
from webincident.parse import read_logs
from webincident.report import render

_PROJECT = Path(__file__).resolve().parents[2]
ROOT = _PROJECT if (_PROJECT / "config.yaml").exists() else Path.cwd()
DEFAULT_CONFIG = ROOT / "config.yaml"
DEMO_DIR = ROOT / "data"
LOG_TYPES = {".log", ".gz", ".txt", ""}

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024**3  # 2 GB of logs per scan

BACK_BAR = (
    '<div style="font:14px -apple-system,Segoe UI,sans-serif;padding:10px 20px;background:#0b1f3a">'
    '<a href="/" style="color:#7fe3ec;text-decoration:none">← Scan other logs</a></div>'
)


class ScanError(ValueError):
    """The upload can't be scanned; the message is shown on the page."""


def _page(error: str | None = None, status: int = 200):
    try:
        fmt = load_config(DEFAULT_CONFIG).log_format
    except (OSError, ValueError):
        fmt = "combined_rt"
    return render_template("upload.html", error=error, default_format=fmt), status


def _save(storage, folder: Path, fallback: str) -> Path:
    path = folder / (secure_filename(storage.filename) or fallback)
    storage.save(path)
    return path


def _demo_files() -> tuple[list[Path], Path]:
    """The mock week. Generated once (about 20 seconds), then reused."""
    log, changes = DEMO_DIR / "access.log.gz", DEMO_DIR / "changes.json"
    if not log.exists():
        from webincident.mockdata import write

        write(DEMO_DIR)
    return [log], changes


def scan(logs: list[Path], changes_path: Path | None, config_path: Path, log_format: str, label: str) -> str:
    try:
        cfg = load_config(config_path)
    except (OSError, ValueError, TypeError) as exc:
        raise ScanError(f"The settings file can't be read: {exc}") from exc
    if log_format:
        cfg = dataclasses.replace(cfg, log_format=log_format)

    m = read_logs(logs, cfg)
    if m.first is None:
        raise ScanError("No readable log lines. Check that these are Nginx/Apache access logs, and try the other log format.")
    try:
        changes = load_changes(changes_path)
    except (ValueError, KeyError) as exc:
        raise ScanError(f"The changes file can't be read: {exc}") from exc

    sig, incidents = analyse(m, cfg, changes)
    html = render(m, sig, incidents, changes, cfg, label)
    return html.replace("<body>", "<body>" + BACK_BAR, 1)


@app.get("/")
def index():
    return _page()


@app.post("/scan")
def scan_route():
    log_format = request.form.get("log_format", "")
    if request.form.get("demo"):
        logs, changes = _demo_files()
        return scan(logs, changes, DEFAULT_CONFIG, log_format, "Mock data · fictional website")

    uploads = [f for f in request.files.getlist("logs") if f and f.filename]
    if not uploads:
        return _page("Choose at least one access log file.", 400)
    bad = [f.filename for f in uploads if Path(f.filename).suffix.lower() not in LOG_TYPES]
    if bad:
        return _page(f"These don't look like log files: {', '.join(bad)}", 400)

    try:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            logs = [_save(f, folder, f"access_{i}.log") for i, f in enumerate(uploads)]
            ch = request.files.get("changes")
            changes = _save(ch, folder, "changes.json") if ch and ch.filename else None
            cf = request.files.get("config")
            config = _save(cf, folder, "config.yaml") if cf and cf.filename else DEFAULT_CONFIG
            label = ", ".join(f.filename for f in uploads)
            return scan(logs, changes, config, log_format, label)
    except ScanError as exc:
        return _page(str(exc), 400)


def main() -> None:
    print("Open http://127.0.0.1:8766 in your browser (Ctrl+C to stop)")
    app.run(host="127.0.0.1", port=8766, debug=False)


if __name__ == "__main__":
    main()
