#!/usr/bin/env python3
"""Generate the 'Homelab / Network' Grafana dashboard (traffic analysis + bottlenecks) as a sidecar ConfigMap.

Usage: python3 apps/monitoring/stack/tools/gen_network.py apps/monitoring/stack/dashboard-network.yaml
       kubectl apply -f apps/monitoring/stack/dashboard-network.yaml

Data: Traefik metrics (traefik_router_*), Traefik JSON access log in VictoriaLogs (Duration / OriginDuration /
Overhead, nanoseconds), node-exporter network counters, AdGuard Home exporter + query log (container `querylog`).
"""
import json, sys
import yaml

OUT = sys.argv[1]
VM = {"type": "prometheus", "uid": "VictoriaMetrics"}
VL = {"type": "victoriametrics-logs-datasource", "uid": "VictoriaLogs"}
panels, pid = [], [0]

# router label -> readable app name ("monitoring-grafana-664e9c44fa0a234ff75c@kubernetescrd" -> "monitoring-grafana")
def app(expr_by_router):
    return expr_by_router

APPRE = '(.*?)(?:-[0-9a-f]{18,20})?@.*'
def lr(metric_expr):
    return f'label_replace({metric_expr}, "app", "$1", "router", "{APPRE}")'

# Latency = GET/HEAD only: uploads (POST /api/assets), long-poll/streaming syncs and websockets are slow by design and
# would always top the "slowest" list. Websockets / SSE show status 0 in the access log.
HTTP = 'protocol="http",method=~"GET|HEAD"'
LAT_BUCKET = f'traefik_router_request_duration_seconds_bucket{{{HTTP}}}'
REQS = 'traefik_router_requests_total{protocol="http"}'
REQ5 = 'traefik_router_requests_total{protocol="http",code=~"5.."}'
REQ4 = 'traefik_router_requests_total{protocol="http",code=~"4.."}'
LOG_T = 'kubernetes.container_name:traefik RequestHost:* -DownstreamStatus:0 | unpack_json | RequestMethod:~"GET|HEAD"'


def nid():
    pid[0] += 1
    return pid[0]


def row(title, y):
    panels.append({"type": "row", "title": title, "id": nid(), "collapsed": False,
                   "gridPos": {"h": 1, "w": 24, "x": 0, "y": y}, "panels": []})


def stat(title, expr, x, y, w=4, h=4, unit="none", steps=None, desc="", ds=VM):
    panels.append({"type": "stat", "title": title, "id": nid(), "datasource": ds, "description": desc,
                   "gridPos": {"h": h, "w": w, "x": x, "y": y},
                   "targets": [{"refId": "A", "datasource": ds, "expr": expr, "instant": True}],
                   "options": {"colorMode": "background", "graphMode": "none", "justifyMode": "center",
                               "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                               "textMode": "value"},
                   "fieldConfig": {"defaults": {"unit": unit, "color": {"mode": "thresholds"},
                                                "thresholds": {"mode": "absolute",
                                                               "steps": steps or [{"color": "green", "value": None}]}},
                                   "overrides": []}})


def ts(title, targets, x, y, w=12, h=8, unit="none", desc="", stack=False, ds=VM, thresholds=None):
    d = {"unit": unit, "custom": {"lineWidth": 1, "fillOpacity": 12, "gradientMode": "opacity",
                                  "showPoints": "never", "stacking": {"mode": "normal" if stack else "none"}}}
    if thresholds:
        d["thresholds"] = {"mode": "absolute", "steps": thresholds}
        d["custom"]["thresholdsStyle"] = {"mode": "line"}
    panels.append({"type": "timeseries", "title": title, "id": nid(), "datasource": ds, "description": desc,
                   "gridPos": {"h": h, "w": w, "x": x, "y": y},
                   "targets": [dict({"refId": chr(65 + i), "datasource": ds, "expr": e, "legendFormat": l},
                                    **({"queryType": "statsRange"} if ds is VL else {}))
                               for i, (e, l) in enumerate(targets)],
                   "options": {"legend": {"displayMode": "table", "placement": "right",
                                          "calcs": ["lastNotNull", "max"]},
                               "tooltip": {"mode": "multi", "sort": "desc"}},
                   "fieldConfig": {"defaults": d, "overrides": []}})


def table(title, expr, x, y, w=12, h=9, unit="none", col="Value", desc="", ds=VM, renames=None, hide=None,
          steps=None, logs_stats=False):
    tgt = {"refId": "A", "datasource": ds, "expr": expr, "instant": True, "format": "table"}
    if ds is VL:
        tgt = {"refId": "A", "datasource": ds, "expr": expr, "queryType": "stats"}
    tr = [{"id": "organize", "options": {"excludeByName": {k: True for k in (hide or ["Time"])},
                                         "renameByName": renames or {}}}]
    panels.append({"type": "table", "title": title, "id": nid(), "datasource": ds, "description": desc,
                   "gridPos": {"h": h, "w": w, "x": x, "y": y}, "targets": [tgt], "transformations": tr,
                   "options": {"showHeader": True, "sortBy": [{"displayName": col, "desc": True}],
                               "cellHeight": "sm"},
                   "fieldConfig": {"defaults": {"custom": {"align": "auto"}},
                                   "overrides": [{"matcher": {"id": "byName", "options": col},
                                                  "properties": [{"id": "unit", "value": unit},
                                                                 {"id": "custom.cellOptions",
                                                                  "value": {"type": "color-background"}},
                                                                 {"id": "thresholds", "value": {
                                                                     "mode": "absolute",
                                                                     "steps": steps or [{"color": "green", "value": None}]}},
                                                                 {"id": "color", "value": {"mode": "thresholds"}}]}]}})


def logs(title, expr, x, y, w=12, h=10):
    panels.append({"type": "logs", "title": title, "id": nid(), "datasource": VL,
                   "gridPos": {"h": h, "w": w, "x": x, "y": y},
                   "targets": [{"refId": "A", "datasource": VL, "expr": expr}],
                   "options": {"showTime": True, "wrapLogMessage": True, "sortOrder": "Descending",
                               "enableLogDetails": True, "dedupStrategy": "none"}})


SLOW = [{"color": "green", "value": None}, {"color": "orange", "value": 1}, {"color": "red", "value": 5}]
ERR = [{"color": "green", "value": None}, {"color": "orange", "value": 0.01}, {"color": "red", "value": 0.05}]
NS_SLOW = [{"color": "green", "value": None}, {"color": "orange", "value": 1e9}, {"color": "red", "value": 5e9}]

# ---------------------------------------------------------------- headline
y = 0
stat("Requests / s", 'sum(rate(traefik_entrypoint_requests_total[5m]))', 0, y, unit="reqps", desc="All entrypoints.")
stat("5xx share", 'sum(rate(traefik_entrypoint_requests_total{code=~"5.."}[15m])) / sum(rate(traefik_entrypoint_requests_total[15m]))',
     4, y, unit="percentunit", steps=ERR, desc="Share of responses that are server errors, last 15 min.")
stat("p95 latency (all)", f'histogram_quantile(0.95, sum by (le) (rate({LAT_BUCKET}[15m])))', 8, y, unit="s",
     steps=SLOW, desc="HTTP only (websocket/stream sessions are excluded: they are counted when they close).")
stat("DNS queries (stats window)", 'adguard_queries', 12, y, desc="AdGuard counters over its statistics interval (7 days).")
stat("DNS blocked", 'adguard_queries_blocked / adguard_queries', 16, y, unit="percentunit",
     desc="Share of DNS queries answered with a block.")
stat("DNS avg answer time", 'adguard_avg_processing_time_seconds', 20, y, unit="s",
     steps=[{"color": "green", "value": None}, {"color": "orange", "value": 0.1}, {"color": "red", "value": 0.5}])

# ---------------------------------------------------------------- ingress bottlenecks
y += 4
row("Where is it slow? (Traefik, per application)", y); y += 1
table("Slowest applications (p95, last hour) - the bottleneck list",
      f'topk(15, histogram_quantile(0.95, sum by (le, app) (rate({lr(LAT_BUCKET)}[1h]))) '
      f'and on (app) (sum by (app) (rate({lr(REQS)}[1h])) > 0.002))',
      0, y, w=8, h=10, unit="s", col="Value #A",
      desc="Highest p95 first. Red above 5 s. Apps with almost no traffic are left out.",
      renames={"app": "Application", "Value": "p95"}, steps=SLOW, hide=["Time"])
ts("p95 latency over time (top 8 apps)",
   [(f'topk(8, histogram_quantile(0.95, sum by (le, app) (rate({lr(LAT_BUCKET)}[5m]))))', "{{app}}")],
   8, y, w=16, h=10, unit="s", thresholds=[{"color": "red", "value": 5}])
y += 10
ts("Requests per second by application", [(f'topk(10, sum by (app) (rate({lr(REQS)}[5m])))', "{{app}}")],
   0, y, unit="reqps", stack=True)
ts("Error rate by application (4xx grey area / 5xx)",
   [(f'topk(8, sum by (app) (rate({lr(REQ5)}[5m])))', "5xx {{app}}"),
    (f'topk(5, sum by (app) (rate({lr(REQ4)}[5m])))', "4xx {{app}}")],
   12, y, unit="reqps", desc="5xx = backend broken or unreachable. 4xx spikes = broken client/links or scans.")
y += 8

# ---------------------------------------------------------------- origin vs overhead (access log)
row("Backend vs Traefik/Authentik/network (access log)", y); y += 1
table("Per host: requests, p95 total, p95 backend, p95 overhead (last hour)",
      LOG_T + ' | stats by (RequestHost) count() requests, quantile(0.95, Duration) p95_total, '
              'quantile(0.95, OriginDuration) p95_backend, quantile(0.95, Overhead) p95_overhead '
              '| sort by (p95_total) desc | limit 20',
      0, y, w=14, h=10, ds=VL, unit="ns", col="p95_total", steps=NS_SLOW, hide=["Time"],
      desc="Duration = whole request. OriginDuration = time the backend needed. Overhead = the rest "
           "(Traefik, forward-auth to Authentik, TLS, queueing). High backend = slow app; high overhead = ingress/auth/network.")
ts("Average backend time vs overhead",
   [(LOG_T + ' | stats avg(OriginDuration) backend, avg(Overhead) overhead', "{{__name__}}")],
   14, y, w=10, h=10, ds=VL, unit="ns")
y += 10
ts("Slow requests (> 1 s) per host",
   [(LOG_T + ' | Duration:>1000000000 | stats by (RequestHost) count() slow', "{{RequestHost}}")],
   0, y, ds=VL, stack=True, desc="Number of requests that took longer than one second.")
ts("5xx responses per host",
   [(LOG_T + ' | DownstreamStatus:>=500 | stats by (RequestHost) count() n', "{{RequestHost}}")],
   12, y, ds=VL, stack=True)
y += 8
logs("Slowest recent requests (> 2 s)",
     LOG_T + ' | Duration:>2000000000 | fields _time, RequestHost, RequestMethod, RequestPath, DownstreamStatus, '
             'Duration, OriginDuration, Overhead, ClientHost | sort by (_time) desc', 0, y, w=24, h=10)
y += 10

# ---------------------------------------------------------------- node network
row("Node network (below the ingress)", y); y += 1
DEV = 'device!~"lo|veth.*|cni.*|flannel.*|cali.*|kube.*|docker.*|lxc.*"'
ts("Throughput per node (in / out)",
   [(f'sum by (instance) (rate(node_network_receive_bytes_total{{{DEV}}}[5m]))', "in {{instance}}"),
    (f'-sum by (instance) (rate(node_network_transmit_bytes_total{{{DEV}}}[5m]))', "out {{instance}}")],
   0, y, unit="Bps", desc="Out is drawn negative. A link near its limit (1 Gbit/s = 125 MB/s) is a bottleneck.")
ts("Errors and drops per node",
   [(f'sum by (instance) (rate(node_network_receive_errs_total{{{DEV}}}[5m]) + rate(node_network_transmit_errs_total{{{DEV}}}[5m]))', "errors {{instance}}"),
    (f'sum by (instance) (rate(node_network_receive_drop_total{{{DEV}}}[5m]) + rate(node_network_transmit_drop_total{{{DEV}}}[5m]))', "drops {{instance}}")],
   12, y, unit="pps")
y += 8
ts("TCP retransmit ratio per node",
   [('rate(node_netstat_Tcp_RetransSegs[5m]) / rate(node_netstat_Tcp_OutSegs[5m])', "{{instance}}")],
   0, y, unit="percentunit", thresholds=[{"color": "red", "value": 0.03}],
   desc="Above ~3 % the link loses packets (bad cable/Wi-Fi, saturated switch, overloaded host).")
ts("Conntrack usage and TCP states",
   [('node_nf_conntrack_entries / node_nf_conntrack_entries_limit', "conntrack {{instance}}"),
    ('node_sockstat_TCP_tw / 10000', "time_wait/10k {{instance}}")],
   12, y, unit="percentunit", thresholds=[{"color": "red", "value": 0.8}])
y += 8

# ---------------------------------------------------------------- DNS
row("DNS and ad blocking (AdGuard Home)", y); y += 1
ts("Queries per minute: total vs blocked (query log)",
   [('kubernetes.container_name:querylog | unpack_json | stats count() queries', "queries"),
    ('kubernetes.container_name:querylog | unpack_json | Result.IsFiltered:true | stats count() blocked', "blocked")],
   0, y, ds=VL)
ts("Answer time by upstream (average, ms)",
   [('sum by (upstream) (rate(adguard_processing_time_milliseconds_sum[15m])) / sum by (upstream) (rate(adguard_processing_time_milliseconds_count[15m]))', "{{upstream}}")],
   12, y, unit="ms", desc="Rising values mean the primary DoH upstreams are slow; plain fallback servers are used when they fail.")
y += 8
table("Top blocked domains", 'topk(15, adguard_top_blocked_domains)', 0, y, w=8, col="Value",
      renames={"domain": "Domain"}, hide=["Time", "server", "__name__"])
table("Top clients", 'topk(15, adguard_top_clients)', 8, y, w=8, col="Value",
      renames={"client": "Client"}, hide=["Time", "server", "__name__"])
table("Slowest domains to resolve (p95, last hour)",
      'kubernetes.container_name:querylog | unpack_json | stats by (QH) count() n, quantile(0.95, Elapsed) p95 | filter n:>2 | sort by (p95) desc | limit 15',
      16, y, w=8, ds=VL, unit="ns", col="p95", hide=["Time"],
      steps=[{"color": "green", "value": None}, {"color": "orange", "value": 2e8}, {"color": "red", "value": 1e9}])
y += 9
logs("Blocked queries (live)",
     'kubernetes.container_name:querylog | unpack_json | Result.IsFiltered:true | fields _time, QH, QT, IP, Result.Rules', 0, y, w=24, h=8)

dashboard = {
    "uid": "homelab-network", "title": "Homelab / Network", "tags": ["homelab"],
    "timezone": "browser", "refresh": "1m", "schemaVersion": 39, "editable": True,
    "time": {"from": "now-6h", "to": "now"},
    "links": [{"title": "Overview", "url": "/d/homelab-overview", "type": "link"},
              {"title": "Alerts", "url": "/alerting/list", "type": "link"}],
    "panels": panels,
}
cm = {"apiVersion": "v1", "kind": "ConfigMap",
      "metadata": {"name": "dashboard-homelab-network", "namespace": "monitoring", "labels": {"grafana_dashboard": "1"}},
      "data": {"homelab-network.json": json.dumps(dashboard, indent=1)}}
with open(OUT, "w") as f:
    f.write("# GENERATED: Homelab / Network Grafana dashboard (loaded by the Grafana dashboard sidecar).\n"
            "# Source: apps/monitoring/stack/tools/gen_network.py (edit there and regenerate).\n")
    yaml.safe_dump(cm, f, sort_keys=False, width=200)
print("wrote", OUT, "panels:", len(panels))
