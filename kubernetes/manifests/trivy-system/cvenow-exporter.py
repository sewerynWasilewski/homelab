#!/usr/bin/env python3
"""cve.now -> Prometheus metrics, for "new critical CVE" alerts.

Polls the public cve.now API (no key, well under its anonymous limits)
every POLL_SECONDS and serves /metrics. Stateless: "is it new?" is decided
in the alert rule with `unless ... offset`, using the TSDB's own history.

Data source: cve.now (https://cve.now), free for internal security team
use with credit; using it in a product sold to customers needs their paid
plan. Upstream data: NVD, CISA KEV, EPSS, OSV, GitHub Advisory, ...

Metrics (one series per CVE, label vuln_id - same name as in Trivy's
metrics, so alerts can join on it):
  cvenow_cve_flagged{vuln_id, reason}  1 - needs attention now:
      reason="attention": cve.now's curated critical list (a few a week)
      reason="kev":       added to CISA KEV in the last KEV_DAYS days
  cvenow_cve_recent{vuln_id}           1 - every CVSS-critical CVE published
      in the last RECENT_DAYS days (hundreds a week; only for the
      "does it affect us" join with Trivy, never alerted on alone)
  cvenow_cve_details{vuln_id, title, product, severity, kev, url}  1
  cvenow_cve_cvss{vuln_id}, cvenow_cve_epss{vuln_id}
  cvenow_cve_published_timestamp_seconds{vuln_id}
  cvenow_poll_success, cvenow_last_poll_timestamp_seconds,
  cvenow_poll_duration_seconds
"""
import json
import os
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

API = os.environ.get("CVENOW_API", "https://cve.now/api/v1/cves")
API_KEY = os.environ.get("CVENOW_API_KEY", "")  # optional, raises limits
POLL_SECONDS = int(os.environ.get("POLL_SECONDS", "900"))
ATTENTION_DAYS = int(os.environ.get("ATTENTION_DAYS", "7"))
KEV_DAYS = int(os.environ.get("KEV_DAYS", "7"))
RECENT_DAYS = int(os.environ.get("RECENT_DAYS", "7"))
MAX_PAGES = int(os.environ.get("MAX_PAGES", "10"))
PORT = int(os.environ.get("PORT", "9101"))

metrics_text = "# no poll yet\n"
lock = threading.Lock()


def log(msg):
    print(f"{datetime.now().isoformat(timespec='seconds')} {msg}", flush=True)


def fetch(params):
    """All pages of /api/v1/cves for these filters."""
    out, cursor = [], None
    for _ in range(MAX_PAGES):
        q = dict(params, limit="200")
        if cursor:
            q["cursor"] = cursor
        req = urllib.request.Request(f"{API}?{urllib.parse.urlencode(q)}",
                                     headers={"User-Agent": "cvenow-exporter/1.0", "Accept": "application/json"})
        if API_KEY:
            req.add_header("Authorization", f"Bearer {API_KEY}")
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    data = json.load(r)
                break
            except urllib.error.HTTPError as e:
                if e.code == 429 and attempt < 2:
                    time.sleep(int(e.headers.get("Retry-After", "30")))
                    continue
                raise
        out += next((v for v in data.values() if isinstance(v, list)), [])
        cursor = data.get("next_cursor")
        if not cursor:
            break
    return out


def esc(v):
    return str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def ts(s):
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def poll():
    start = time.time()
    attention = fetch({"critical": "true", "date": f"<{ATTENTION_DAYS}d"})
    kev = fetch({"kev": f"<{KEV_DAYS}d"})
    recent = fetch({"severity": "critical", "date": f"<{RECENT_DAYS}d"})

    entries = {}
    for e in attention + kev + recent:
        entries.setdefault(e["id"], e)
    flagged = [(e["id"], "attention") for e in attention] + [(e["id"], "kev") for e in kev]

    lines = [
        "# HELP cvenow_cve_flagged CVE that needs attention now (cve.now curated critical, or newly in CISA KEV).",
        "# TYPE cvenow_cve_flagged gauge",
        *[f'cvenow_cve_flagged{{vuln_id="{esc(i)}",reason="{r}"}} 1' for i, r in sorted(set(flagged))],
        "# HELP cvenow_cve_recent CVSS-critical CVE published recently (for joining with Trivy findings).",
        "# TYPE cvenow_cve_recent gauge",
        *[f'cvenow_cve_recent{{vuln_id="{esc(e["id"])}"}} 1' for e in recent],
        "# TYPE cvenow_cve_details gauge",
        "# TYPE cvenow_cve_cvss gauge",
        "# TYPE cvenow_cve_epss gauge",
        "# TYPE cvenow_cve_published_timestamp_seconds gauge",
    ]
    for i, e in sorted(entries.items()):
        lines.append(
            f'cvenow_cve_details{{vuln_id="{esc(i)}",title="{esc(e.get("title", ""))[:150]}",'
            f'product="{esc(e.get("product") or "")}",severity="{esc(e.get("severity") or "")}",'
            f'kev="{str(bool(e.get("kev"))).lower()}",url="{esc(e.get("url") or f"https://cve.now/{i}")}"}} 1')
        if e.get("cvss") is not None:
            lines.append(f'cvenow_cve_cvss{{vuln_id="{esc(i)}"}} {e["cvss"]}')
        if e.get("epss") is not None:
            lines.append(f'cvenow_cve_epss{{vuln_id="{esc(i)}"}} {e["epss"]}')
        p = ts(e.get("published") or e.get("publishedAt") or "")
        if p:
            lines.append(f'cvenow_cve_published_timestamp_seconds{{vuln_id="{esc(i)}"}} {p:.0f}')
    lines += [
        "# TYPE cvenow_poll_success gauge", "cvenow_poll_success 1",
        "# TYPE cvenow_last_poll_timestamp_seconds gauge", f"cvenow_last_poll_timestamp_seconds {time.time():.0f}",
        "# TYPE cvenow_poll_duration_seconds gauge", f"cvenow_poll_duration_seconds {time.time() - start:.1f}",
    ]
    log(f"poll ok: attention={len(attention)} kev={len(kev)} recent={len(recent)}")
    return "\n".join(lines) + "\n"


def loop():
    global metrics_text
    while True:
        try:
            text = poll()
        except Exception as e:  # keep the last good data, flag the failure
            log(f"poll failed: {e!r}")
            with lock:
                text = "\n".join(l for l in metrics_text.splitlines() if not l.startswith("cvenow_poll_success")) \
                    + "\ncvenow_poll_success 0\n"
        with lock:
            metrics_text = text
        time.sleep(POLL_SECONDS)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path not in ("/metrics", "/healthz"):
            self.send_error(404)
            return
        with lock:
            body = (metrics_text if self.path == "/metrics" else "ok\n").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    threading.Thread(target=loop, daemon=True).start()
    log(f"listening on :{PORT}, polling {API} every {POLL_SECONDS}s")
    ThreadingHTTPServer(("", PORT), Handler).serve_forever()
