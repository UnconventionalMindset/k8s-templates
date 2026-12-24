"""Builds the Alertmanager -> ntfy webhook URLs used in values.yaml (receivers ntfy / ntfy-critical / ntfy-memory).

ntfy renders title/message from inline Go templates over the Alertmanager JSON payload.
Usage: python3 ntfy_alert_url.py <priority> <tags> [base] [topic]
       e.g.  default warning  |  urgent rotating_light  |  default bar_chart http://ntfy.monitoring.svc homelab-memory
"""
import sys, urllib.parse
TITLE = ('{{if eq .status "firing"}}{{if eq .commonLabels.severity "critical"}}🚨{{else}}🔴{{end}} '
         '{{if .commonAnnotations.title}}{{.commonAnnotations.title}}{{else}}{{.commonLabels.alertname}}{{end}}'
         '{{else}}✅ Resolved: {{if .commonAnnotations.title}}{{.commonAnnotations.title}}{{else}}{{.commonLabels.alertname}}{{end}}{{end}}')
MESSAGE = ('{{range .alerts}}{{if .annotations.summary}}{{.annotations.summary}}{{else}}{{.labels.alertname}}{{end}}'
           '{{if .annotations.description}}\n{{.annotations.description}}{{end}}\n{{end}}')
def url(priority, tags, base="http://ntfy.monitoring.svc", topic="homelab-alerts"):
    q = urllib.parse.urlencode({"template": "yes", "title": TITLE, "message": MESSAGE,
                                "priority": priority, "tags": tags,
                                "click": "https://grafana.umhomelab.com/alerting/list"})
    return f"{base}/{topic}?{q}"
if __name__ == "__main__":
    print(url(sys.argv[1], sys.argv[2], *sys.argv[3:5]))
