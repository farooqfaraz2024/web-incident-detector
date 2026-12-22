"""webincident command line.

webincident mock                                   generate 7 days of mock logs (data/)
webincident scan data/access.log.gz                find incidents, write docs/index.html
webincident scan /var/log/nginx/access.log* --changes changes.json --alert-webhook URL
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from webincident.config import load_config


def cmd_mock(args) -> int:
    from webincident.mockdata import write, write_sample

    log, ch, n = write(args.out)
    print(f"{n:,} log lines -> {log}\nchanges -> {ch}")
    k = write_sample(log, args.out / "sample_access.log")
    print(f"{k:,} lines around the GTM incident -> {args.out / 'sample_access.log'}")
    return 0


def cmd_scan(args) -> int:
    from webincident.detect import SIGNAL_TEXT, alert_message, analyse, load_changes, send_alert
    from webincident.parse import read_logs
    from webincident.report import build

    cfg = load_config(args.config)
    m = read_logs(args.logs, cfg)
    if m.first is None:
        sys.exit("No readable log lines. Check log_format in config.yaml.")
    changes = load_changes(args.changes)
    sig, incidents = analyse(m, cfg, changes)
    print(f"{m.lines:,} lines read ({m.unparsed:,} unreadable), {m.first} – {m.last}, {len(changes)} changes")
    if not incidents:
        print("No incidents found.")
    for i, inc in enumerate(incidents, 1):
        print(f"\nIncident {i}: {', '.join(inc.pages)}  {inc.start:%a %d %b %H:%M} – {inc.end:%H:%M} "
              f"({inc.minutes} min), detected after {inc.impact['detected_after_min']} min")  # fmt: skip
        print(f"  Signals: {', '.join(SIGNAL_TEXT[s] for s in inc.signals)}")
        print(f"  Likely cause ({inc.confidence}): {inc.verdict}")
        for e in inc.evidence:
            print(f"  - {e}")
    if args.report:
        print(f"\nReport: {build(m, sig, incidents, changes, cfg, args.report, args.source)}")
    if args.alert_webhook:
        recent = [i for i in incidents if (m.last - i.end).total_seconds() <= args.alert_recent * 60]
        for inc in recent:
            status = send_alert(args.alert_webhook, alert_message(inc, cfg.site))
            print(f"Alert sent for incident at {inc.start:%H:%M} (HTTP {status})")
    return 1 if (args.fail_on_incident and incidents) else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="webincident", description="Find web incidents in Nginx/Apache access logs")
    ap.add_argument("--config", type=Path, default=Path("config.yaml"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("mock", help="generate mock logs")
    s.add_argument("--out", type=Path, default=Path("data"))
    s.set_defaults(fn=cmd_mock)
    s = sub.add_parser("scan", help="find incidents in access logs")
    s.add_argument("logs", nargs="+", type=Path, help="access log files (.log or .gz)")
    s.add_argument("--changes", type=Path, default=Path("data/changes.json"), help="GTM publishes and releases (JSON)")
    s.add_argument("--report", type=Path, default=Path("docs/index.html"))
    s.add_argument("--source", default="Mock data · fictional website", help="label shown on the report")
    s.add_argument("--alert-webhook", help="Slack/Teams incoming webhook for incidents still open")
    s.add_argument("--alert-recent", type=int, default=15, help="alert only for incidents active in the last N minutes")
    s.add_argument("--fail-on-incident", action="store_true", help="exit 1 if any incident is found")
    s.set_defaults(fn=cmd_scan)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
