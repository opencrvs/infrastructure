#!/usr/bin/env python3
"""Alertmanager webhook -> OpenCRVS countryconfig /email

Alertmanager can send e-mail itself (monitoring_alert_delivery: smtp). Most OpenCRVS deployments however
send alerts through the countryconfig service, which holds the e-mail provider settings and templates:

    POST <countryconfig>/email   {"subject": ..., "html": ..., "from": ..., "to": ...}

This is the same payload ElastAlert sent with NOTIFICATION_TYPE=post2. The script uses the Python standard
library only and runs from a ConfigMap in the stock python image, so there is no custom image to build.

Environment: TARGET_URL, SENDER_EMAIL_ADDRESS, ALERT_EMAIL (required); DOMAIN, GRAFANA_URL, RUNBOOK_URL (optional)
"""
import html
import json
import os
import sys
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

TARGET_URL = os.environ["TARGET_URL"]
DOMAIN = os.environ.get("DOMAIN", "")
SENDER = os.environ["SENDER_EMAIL_ADDRESS"]
RECIPIENTS = os.environ["ALERT_EMAIL"]
GRAFANA_URL = os.environ.get("GRAFANA_URL", "")
RUNBOOK_URL = os.environ.get("RUNBOOK_URL", "")


def build_message(payload):
    alerts = payload.get("alerts", [])
    status = payload.get("status", "firing").upper()
    names = sorted({a["labels"].get("alertname", "alert") for a in alerts})
    first = alerts[0] if alerts else {"labels": {}, "annotations": {}}
    title = first["annotations"].get("summary") or ", ".join(names)
    extra = " (+%d more)" % (len(alerts) - 1) if len(alerts) > 1 else ""
    # Same shape as the old Kibana subjects: "<domain>: <state>: <rule name>"
    prefix = DOMAIN + ": " if DOMAIN else ""
    subject = "%s%s: %s%s \U0001F6A8" % (prefix, status, title, extra)

    rows = []
    for a in alerts:
        description = a["annotations"].get("description") or a["annotations"].get("summary", "")
        labels = ", ".join(
            "%s=%s" % (k, v) for k, v in sorted(a["labels"].items()) if k not in ("alertname", "severity")
        )
        runbook = a["annotations"].get("runbook", "")
        link = ""
        if RUNBOOK_URL and runbook:
            link = ' <a href="%s#%s">Runbook</a>' % (html.escape(RUNBOOK_URL), html.escape(runbook))
        rows.append(
            "<p><b>%s</b> [%s]<br>%s<br><small>%s</small>%s</p>"
            % (
                html.escape(a["labels"].get("alertname", "")),
                html.escape(a["labels"].get("severity", "")),
                html.escape(description),
                html.escape(labels),
                link,
            )
        )
    footer = ""
    if GRAFANA_URL:
        footer = '<p>Open Grafana: <a href="%s">%s</a></p>' % (html.escape(GRAFANA_URL), html.escape(GRAFANA_URL))
    return {"subject": subject, "html": "".join(rows) + footer, "from": SENDER, "to": RECIPIENTS}


class Handler(BaseHTTPRequestHandler):
    def _reply(self, code, text=""):
        self.send_response(code)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(text.encode())

    def do_GET(self):
        self._reply(200, "ok")  # liveness / readiness

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        try:
            payload = json.loads(self.rfile.read(length))
            body = json.dumps(build_message(payload)).encode()
            req = urllib.request.Request(
                TARGET_URL, data=body, headers={"Content-Type": "application/json"}, method="POST"
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                print("forwarded %s, %d alerts -> HTTP %s" % (payload.get("status"), len(payload.get("alerts", [])), resp.status), flush=True)
            self._reply(200, "sent")
        except urllib.error.HTTPError as e:
            # A non-2xx answer makes Alertmanager retry
            print("countryconfig answered HTTP %s" % e.code, file=sys.stderr, flush=True)
            self._reply(502, "target answered %s" % e.code)
        except Exception as e:  # noqa: BLE001
            print("failed: %r" % (e,), file=sys.stderr, flush=True)
            self._reply(502, "failed")

    def log_message(self, *_):
        pass


if __name__ == "__main__":
    HTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
