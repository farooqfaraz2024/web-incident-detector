# Web Incident Detector

**Find the moments your website breaks for customers, straight from the Nginx/Apache access logs, and name the most likely cause: a Google Tag Manager publish, a website release, or a back-end failure.**

Drop your logs into a local upload page and get an incident report in under a minute: what broke, when, for how long, how many customers were affected, what it cost, and which change caused it.

**[▶ Incident report on demo data](https://farooqfaraz2024.github.io/web-incident-detector/)**

![Report](docs/img/report-top.png)

---

## The problem

A tag published in Google Tag Manager can break a page **in the browser**. A Custom HTML tag throws an error, and the page's own JavaScript stops: the recharge plans never load, the payment button never appears.

**The server still answers `200 OK`.** Server dashboards stay green, uptime monitoring sees nothing, and nobody is alerted. Customers can't complete the journey, and the team only notices when sales drop or complaints arrive. Connecting that drop to a tag published hours earlier is slow, manual detective work.

### What it costs

| While the page is broken | Afterwards |
|---|---|
| Customers can't recharge, pay or buy: **revenue is lost every minute** | Hours spent tracing the root cause across GTM, releases and server logs |
| Support calls and complaints rise | Analytics data for the period is wrong: drops, gaps and false "trends" |
| Marketing traffic lands on a broken page: **paid media is wasted** | Trust in the tag manager falls, and every publish becomes slower and riskier |

## What this tool does

It reads the access logs your web server already writes and watches every important page minute by minute.

| | |
|---|---|
| ⏱ **Detects incidents in minutes** | In the demo, a broken GTM publish is flagged **3 minutes** after it starts |
| 🎯 **Names the cause** | Ranks the GTM publishes and releases before each incident. Says *"GTM version 187, high confidence"* when the evidence points there, or *"server-side failure, not a tag problem"* when it doesn't. |
| 💰 **Quantifies the impact** | Broken page loads, affected pages, duration, and **lost conversions and revenue** |
| 📄 **Produces a shareable report** | One HTML page with timelines, the evidence, and the JavaScript errors that appeared |
| 🔔 **Can alert in near real time** | A scheduled scan posts to Slack or Teams while the incident is still open |

## Why it matters for digital analytics

Digital analytics teams own the tag manager, so a broken tag is *their* incident, even though the symptoms show up in sales, support and engineering. This tool gives the analytics team:

- **Proof, not suspicion.** When a page breaks, you know within minutes whether a GTM publish caused it, and if it didn't, you can show that too. That matters as much: the tool separates tag problems from back-end failures.
- **A safety net for GTM publishing.** Marketing and agencies publish tags frequently. A scan after each publish, or a scheduled one every few minutes, catches a bad version before it costs a full afternoon of revenue.
- **Clean data, explained.** Analysts can mark incident windows in their reports ("the recharge drop on Thursday 14:02–17:03 was GTM v187, not demand"), instead of letting broken data mislead decisions.
- **Faster root cause.** It joins three things that usually live in different places: the access log, the GTM version history and the browser errors. An investigation that can take hours becomes a report you read in a minute.
- **Works with what already exists.** No new vendor, no extra tracking SDK, no customer data sent anywhere. It runs alongside AppDynamics, New Relic or any other monitoring.

It's built to sit beside a tracking-quality workflow: plan the tags ([tracking-plan-as-code](https://github.com/farooqfaraz2024/tracking-plan-as-code)), test them before release ([tagcheck](https://github.com/farooqfaraz2024/tagcheck)), and **catch it when a live tag breaks the site** (this project).

## How it works

Three signals, all read from the access log:

| Signal | What it catches |
|---|---|
| **Follow-on calls.** Every page makes its own API calls once it has loaded in the browser (`/recharge` → `/api/recharge/plans`). | A page that loads (`200`) but is **broken in the browser**: the calls stop |
| **JavaScript errors.** A small [beacon](beacon/js-error-beacon.js) in the page `<head>` reports browser errors as a request to `/collect/js-error`, so they land in the same log, **with the live GTM container version** | *What* broke and *which version* broke it |
| **Server errors.** 5xx responses on each page and its APIs | Back-end failures, which should not be blamed on tags |

```
access logs (.log / .gz) ──► parse in chunks ──► per-minute signals per page
                                                    │  compare with the previous 24 hours
changes file ─────────────────────────────────────► incidents ──► likely cause ──► report / alert
(GTM publishes, website releases)
```

**Root cause:** for each incident, the changes in the hour before it are ranked by timing, by whether the new errors come from `gtm.js`, and by whether the error beacons carry the version that was just published. That last check is the decisive one.

## What the demo week contains

Seven days of mock traffic (about 2 million log lines) for a fictional telecom website. Hidden in it:

| When | What happened | What the tool reports |
|---|---|---|
| Mon 09:00 | Website release | No impact |
| Tue 10:30 | GTM v186: GA4 configuration update | No impact |
| **Thu 14:01** | **GTM v187: a promo banner (Custom HTML) breaks `/recharge` and `/addons`**; rolled back with v188 at 17:05 | **Detected after 3 minutes.** Cause: GTM v187, *high confidence*. Only 6% of page loads still worked (normally 95%); 5,557 JS errors, 99% from gtm.js carrying version 187; **≈ 451 lost recharges, ≈ AED 15,770** |
| **Sat 21:00** | The bill service fails for 20 minutes | **Server-side failure** on `/api/bill/summary`: no change beforehand, so not a tag problem |

![GTM incident](docs/img/incident-gtm.png)
![Back-end incident](docs/img/incident-backend.png)
![Changes and errors](docs/img/changes-errors.png)

---

## Quick start

```bash
git clone https://github.com/farooqfaraz2024/web-incident-detector.git
cd web-incident-detector
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
webincident-app                           # then open http://127.0.0.1:8766
```

Click **Run on demo week** to see the report on the mock data. The first run generates the week, which takes about a minute. The demo button is only for trying the tool: with real logs you never need it.

## Using it on your own website

### One-time setup

**1. Describe your site in `config.yaml`.** You change this file, never the code:

```yaml
site: https://www.your-site.com
timezone_offset: "+0400"          # as written in your log timestamps
log_format: combined              # or combined_rt if your logs end with $request_time
beacon_path: /collect/js-error

pages:                            # each important page → the API call it makes once loaded
  /recharge:  [/api/recharge/plans]
  /bill-pay:  [/api/bill/summary]

impact:                           # turns broken page loads into money on the report
  page: /recharge
  checkout_rate: 0.12             # share of page loads that end in a purchase
  average_value: 35               # average order value
```

The `pages` list matters most: it's how the tool sees a page that returns `200` but is broken in the browser. Chrome DevTools (Network tab) shows which API call each page makes after it loads.

<details>
<summary><b>Detection settings</b> (the defaults are sensible; change them only if you get too many or too few incidents)</summary>

| Setting | Default | Meaning |
|---|---|---|
| `min_page_views` | 15 | Minutes with fewer page views aren't judged (too quiet, e.g. at night) |
| `continuation_drop` | 0.5 | Flag a page when the share of loads that make their API call falls below half of normal |
| `js_error_factor` / `js_error_min_rate` | 8 / 0.05 | Flag when JS errors reach 8× normal *and* affect at least 5% of page views |
| `server_error_factor` / `server_error_min_rate` | 8 / 0.05 | The same for 5xx server errors |
| `confirm_minutes` | 3 | A problem must last 3 minutes in a row to become an incident (no alarms from one bad minute) |
| `merge_gap_minutes` | 3 | Problems less than 3 minutes apart count as one incident |
| `change_window_minutes` | 60 | Look for GTM publishes and releases up to 60 minutes before an incident |

"Normal" is always learned from the **previous 24 hours** of the same page.
</details>

**2. Keep a changes file,** so the report can name the cause. One row per GTM publish or website release, copied from GTM's *Versions* page or your release calendar. CSV is easiest:

```csv
time,type,id,title,author
2026-11-12T14:01,gtm,187,Add promo banner (Custom HTML),Marketing agency
2026-11-09T09:00,release,w-2026.11.3,Footer and FAQ updates,Web team
```

JSON works too (see [`data/changes.json`](data/changes.json)). Without a changes file, incidents are still found, but no cause can be named.

**3. Add the JavaScript error beacon (recommended, about 10 minutes):**

1. **Error beacon:** paste [`beacon/js-error-beacon.js`](beacon/js-error-beacon.js) inline in the `<head>` of every page, **before** the GTM snippet. Don't load it through GTM: a broken container could take the beacon down with it.
2. **GTM version:** add [`beacon/gtm-version-tag.html`](beacon/gtm-version-tag.html) as a Custom HTML tag firing on *Initialization – All Pages*. Every error then carries the live container version.
3. **Web server:** answer `/collect/js-error` with `204` ([`nginx.conf`](beacon/nginx.conf) / [`apache.conf`](beacon/apache.conf)). The error details are already in the access log line.

The beacon is safe by design: at most 5 errors per page view, no cookies or user IDs, the page's query string stripped, e-mail addresses and phone numbers masked, and it never throws an error itself.

Without the beacon, the tool still catches broken pages (the follow-on calls stop) and server errors, but it can't tie an incident to a specific GTM version as confidently.

### Investigating an incident: the upload page

1. Download the access logs from the web servers, covering **the problem period plus at least one day before it**.
2. Run `webincident-app` and open `http://127.0.0.1:8766`.
3. Drop the log files (plain or `.gz`, several at once) and the changes CSV.
4. Click **Find incidents**. The report opens in the browser.

### Catching incidents automatically: scheduled scans

To be alerted *while* a page is broken, run the command line every few minutes (for example from cron) on a machine that can read the logs:

```bash
webincident scan /var/log/nginx/access.log* --changes changes.csv --report private/report.html \
    --alert-webhook https://hooks.slack.com/services/...     # Slack or Teams alert for open incidents
```

---

## Performance and limits

Measured on the demo logs, on a standard cloud machine:

| Logs scanned | Lines | Time | Memory used |
|---|---|---|---|
| Demo week: 455 MB of plain text (21 MB as `.gz`) | 2.0 million | **≈ 20 seconds** | ≈ 0.9 GB |
| The same logs × 3 | 5.9 million | **≈ 55 seconds** | ≈ 1.0 GB |

**Time grows with the number of lines; memory doesn't.** Logs are read in chunks of 400,000 lines and only per-minute totals are kept, so a large file doesn't need a large machine.

| Your logs | Roughly | Expect |
|---|---|---|
| 500 MB of plain `.log` files | 2–2.5 million lines | 20–40 seconds |
| 500 MB of `.gz` files (10–20× compression) | 20–40 million lines | 3–7 minutes, still about 1 GB of memory |

- **The upload page accepts up to 2 GB per scan.** For more, use `webincident scan`, which reads files directly with no upload limit.
- **At least one day of history is needed** before the problem: the tool learns what "normal" looks like from the previous 24 hours.
- **Only scan the period you need:** the problem window plus 1–2 days before it is enough to investigate one incident.
- Supported formats: Nginx/Apache **combined**, and **combined with response time**.

## Privacy

- Everything runs **locally**. Uploads go to a temporary folder that is deleted as soon as the report is made.
- Real access logs contain IP addresses. Keep real logs and reports in `private/`, which is git-ignored, and never commit them.
- The repository contains **mock data only**: a fictional website, with IP addresses from documentation-only ranges.

## Tests

```bash
playwright install chromium       # once, for the beacon test
pytest -q                         # 14 tests
```

The tests cover parsing, detection, root-cause attribution, the report, alerts, CSV and JSON change files, the upload page, and the beacon running in a real Chromium browser. GitHub Actions runs them, plus `ruff`, on every push.

## Project layout

```
config.yaml                 pages and their API calls, log format, thresholds, impact settings
beacon/                     JS error beacon, GTM version tag, Nginx and Apache config
src/webincident/
  parse.py                  fast chunked log parsing (plain or .gz) into per-minute metrics
  detect.py                 signals, baselines, incidents, root-cause ranking, impact, alerts
  report.py, templates/     HTML incident report
  app.py, templates/        upload page (Flask): drop logs, get the report
  mockdata.py               the demo week with planted incidents
  cli.py                    webincident command for scheduled scans and alerts
data/                       changes.json and a 20-minute log excerpt (the full week is generated)
docs/                       report published with GitHub Pages
tests/                      parsing, detection, attribution, report, alerts, upload page, beacon
```

Stack: Python, pandas, NumPy, Flask, JavaScript, Plotly.js, Nginx/Apache, pytest, Playwright, GitHub Actions.

## License

MIT
