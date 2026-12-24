#!/usr/bin/env python3
"""Generate the 'Homelab / Overview' Grafana dashboard as a sidecar ConfigMap.

Usage: python3 apps/monitoring/stack/tools/gen_overview.py apps/monitoring/stack/dashboard-overview.yaml
       kubectl apply -f apps/monitoring/stack/dashboard-overview.yaml
"""
import json, sys
import yaml

OUT = sys.argv[1]
VM = {"type": "prometheus", "uid": "VictoriaMetrics"}
VL = {"type": "victoriametrics-logs-datasource", "uid": "VictoriaLogs"}

panels, pid = [], [0]


def nid():
    pid[0] += 1
    return pid[0]


def row(title, y):
    panels.append({"type": "row", "title": title, "id": nid(), "collapsed": False,
                   "gridPos": {"h": 1, "w": 24, "x": 0, "y": y}, "panels": []})


def stat(title, expr, x, y, w=4, h=4, unit="none", thresholds=None, desc="", decimals=None, link=None):
    p = {"type": "stat", "title": title, "id": nid(), "datasource": VM, "description": desc,
         "gridPos": {"h": h, "w": w, "x": x, "y": y},
         "targets": [{"refId": "A", "datasource": VM, "expr": expr, "instant": True}],
         "options": {"colorMode": "background", "graphMode": "none", "justifyMode": "center",
                     "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                     "textMode": "value"},
         "fieldConfig": {"defaults": {"unit": unit, "color": {"mode": "thresholds"},
                                      "thresholds": {"mode": "absolute", "steps": thresholds or [
                                          {"color": "green", "value": None}]}},
                         "overrides": []}}
    if decimals is not None:
        p["fieldConfig"]["defaults"]["decimals"] = decimals
    if link:
        p["links"] = [{"title": link[0], "url": link[1], "targetBlank": True}]
    panels.append(p)


def ts(title, targets, x, y, w=12, h=8, unit="none", desc="", stack=False, maxv=None):
    p = {"type": "timeseries", "title": title, "id": nid(), "datasource": VM, "description": desc,
         "gridPos": {"h": h, "w": w, "x": x, "y": y},
         "targets": [{"refId": chr(65 + i), "datasource": VM, "expr": e, "legendFormat": l}
                     for i, (e, l) in enumerate(targets)],
         "options": {"legend": {"displayMode": "table", "placement": "right", "calcs": ["lastNotNull", "max"]},
                     "tooltip": {"mode": "multi", "sort": "desc"}},
         "fieldConfig": {"defaults": {"unit": unit, "custom": {"lineWidth": 1, "fillOpacity": 12,
                                                               "gradientMode": "opacity", "showPoints": "never",
                                                               "stacking": {"mode": "normal" if stack else "none"}}},
                         "overrides": []}}
    if maxv is not None:
        p["fieldConfig"]["defaults"]["max"] = maxv
    panels.append(p)


def bargauge(title, expr, legend, x, y, w=8, h=8, unit="percent", maxv=100):
    panels.append({"type": "bargauge", "title": title, "id": nid(), "datasource": VM,
                   "gridPos": {"h": h, "w": w, "x": x, "y": y},
                   "targets": [{"refId": "A", "datasource": VM, "expr": expr, "legendFormat": legend, "instant": True}],
                   "options": {"displayMode": "gradient", "orientation": "horizontal", "showUnfilled": True,
                               "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}},
                   "fieldConfig": {"defaults": {"unit": unit, "min": 0, "max": maxv,
                                                "color": {"mode": "thresholds"},
                                                "thresholds": {"mode": "absolute", "steps": [
                                                    {"color": "green", "value": None},
                                                    {"color": "orange", "value": 80},
                                                    {"color": "red", "value": 90}]}},
                                   "overrides": []}})


def logs_ts(title, expr, x, y, w=12, h=8):
    panels.append({"type": "timeseries", "title": title, "id": nid(), "datasource": VL,
                   "gridPos": {"h": h, "w": w, "x": x, "y": y},
                   "targets": [{"refId": "A", "datasource": VL, "expr": expr, "queryType": "statsRange"}],
                   "options": {"legend": {"displayMode": "table", "placement": "right", "calcs": ["sum"]},
                               "tooltip": {"mode": "multi", "sort": "desc"}},
                   "fieldConfig": {"defaults": {"custom": {"drawStyle": "bars", "fillOpacity": 60,
                                                           "stacking": {"mode": "normal"}}},
                                   "overrides": []}})


def logs(title, expr, x, y, w=12, h=10):
    panels.append({"type": "logs", "title": title, "id": nid(), "datasource": VL,
                   "gridPos": {"h": h, "w": w, "x": x, "y": y},
                   "targets": [{"refId": "A", "datasource": VL, "expr": expr}],
                   "options": {"showTime": True, "wrapLogMessage": True, "sortOrder": "Descending",
                               "enableLogDetails": True, "dedupStrategy": "none"}})


RED_IF_ANY = [{"color": "green", "value": None}, {"color": "red", "value": 1}]

# ---------------------------------------------------------------- services (phone-first: top of the page)
y = 0
panels.append({
    "type": "stat", "title": "Down right now", "id": nid(), "datasource": VM,
    "description": "Gatus checks failing at this moment (all 41 services). Tap a tile for the status page.",
    "gridPos": {"h": 4, "w": 24, "x": 0, "y": y},
    "targets": [{"refId": "A", "datasource": VM, "expr": "gatus_results_endpoint_success == 0",
                 "legendFormat": "{{name}}", "instant": True}],
    "links": [{"title": "Status page", "url": "https://status.umhomelab.com", "targetBlank": True}],
    "options": {"colorMode": "background", "graphMode": "none", "justifyMode": "center", "textMode": "name",
                "wideLayout": True, "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}},
    "fieldConfig": {"defaults": {"noValue": "All services up",
                                 "color": {"mode": "thresholds"},
                                 "thresholds": {"mode": "absolute", "steps": [{"color": "green", "value": None}]},
                                 "mappings": [{"type": "value", "options": {"0": {"text": "DOWN", "color": "red"}}}]},
                    "overrides": []}})
y += 4
history = {
    "type": "state-timeline", "title": "Service history (Gatus)", "id": nid(), "datasource": VM,
    "gridPos": {"h": 24, "w": 24, "x": 0, "y": y + 1},
    "targets": [{"refId": "A", "datasource": VM, "expr": "max by (group, name) (gatus_results_endpoint_success)",
                 "legendFormat": "{{group}} / {{name}}"}],
    "options": {"showValue": "never", "mergeValues": True, "rowHeight": 0.8, "legend": {"showLegend": False}},
    "fieldConfig": {"defaults": {"color": {"mode": "thresholds"},
                                 "thresholds": {"mode": "absolute", "steps": [{"color": "red", "value": None},
                                                                              {"color": "green", "value": 1}]},
                                 "mappings": [{"type": "value", "options": {"0": {"text": "DOWN", "color": "red"},
                                                                           "1": {"text": "UP", "color": "green"}}}]},
                    "overrides": []}}
panels.append({"type": "row", "title": "Service history (tap to expand)", "id": nid(), "collapsed": True,
               "gridPos": {"h": 1, "w": 24, "x": 0, "y": y}, "panels": [history]})
y += 1

# ---------------------------------------------------------------- status
row("Status", y); y += 1
stat("Uptime checks OK", 'sum(gatus_results_endpoint_success) / count(gatus_results_endpoint_success) * 100',
     0, y, unit="percent", decimals=0,
     thresholds=[{"color": "red", "value": None}, {"color": "orange", "value": 90}, {"color": "green", "value": 99.9}],
     desc="Share of Gatus checks currently passing", link=("Status page", "https://status.umhomelab.com"))
stat("Alerts firing", 'count(ALERTS{alertstate="firing", severity=~"warning|critical"}) or vector(0)', 4, y,
     thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}, {"color": "red", "value": 3}],
     desc="Warning + critical alerts currently firing (info alerts excluded)",
     link=("Alerting", "/alerting/list"))
stat("k8s nodes Ready", 'sum(kube_node_status_condition{condition="Ready",status="true"})', 8, y,
     thresholds=[{"color": "red", "value": None}, {"color": "orange", "value": 2}, {"color": "green", "value": 3}])
stat("Pods not healthy", 'sum(kube_pod_status_phase{phase=~"Pending|Failed|Unknown"}) or vector(0)', 12, y,
     thresholds=RED_IF_ANY)
stat("Proxmox nodes up", 'sum(pve_up{id=~"node/.+"})', 16, y,
     thresholds=[{"color": "red", "value": None}, {"color": "orange", "value": 2}, {"color": "green", "value": 3}])
stat("Guests running", 'sum(pve_up{id=~"(qemu|lxc)/.+"})', 20, y)
y += 4

# ---------------------------------------------------------------- hosts
row("Hosts (k8s nodes + Proxmox)", y); y += 1
NODE = ' * on(instance) group_left(nodename) node_uname_info'
ts("CPU busy", [('100 * (1 - avg by (instance) (rate(node_cpu_seconds_total{mode="idle"}[5m])))' + NODE, "{{nodename}}")],
   0, y, w=8, unit="percent", maxv=100)
ts("Memory used", [('100 * (1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)' + NODE, "{{nodename}}")],
   8, y, w=8, unit="percent", maxv=100)
bargauge("Root filesystem used",
         '100 * (1 - node_filesystem_avail_bytes{mountpoint=~"/|/usr/local",fstype!~"tmpfs|overlay"} / node_filesystem_size_bytes{mountpoint=~"/|/usr/local",fstype!~"tmpfs|overlay"})' + NODE,
         "{{nodename}} {{mountpoint}}", 16, y)
y += 8

# ---------------------------------------------------------------- storage
row("Storage (TrueNAS, NFS, Proxmox)", y); y += 1
stat("TrueNAS pools used", 'last_over_time({__name__="truenas.nas.truenas_pool.usage.used"}[1h]) / last_over_time({__name__="truenas.nas.truenas_pool.usage.total"}[1h]) * 100',
     0, y, w=4, h=8, unit="percent", decimals=1,
     thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 80}, {"color": "red", "value": 90}],
     desc="All pools combined (per-pool capacity alerts come from TrueNAS itself)")
ts("TrueNAS disk temperature", [('last_over_time({__name__=~"truenas[.]nas[.]truenas_disk_temp[.].+"}[30m]) < 100',
                                 '{{__name__}}')], 4, y, w=10, unit="celsius",
   desc="Readings >= 100 C are bogus sensor values from two SSDs and are hidden")
ts("NFS: server ops (TrueNAS) & client retransmits (nodes)", [
    ('sum({__name__=~"truenas[.]nas[.]nfsd[.]proc4ops[.].+"})', "server NFSv4 ops/s"),
    ('sum by (instance) (rate(node_nfs_rpc_retransmissions_total[5m]))' + NODE, "retransmits/s {{nodename}}")],
   14, y, w=10)
y += 8
bargauge("Proxmox storage used", '100 * pve_disk_usage_bytes{id=~"storage/.+"} / (pve_disk_size_bytes{id=~"storage/.+"} > 0)',
         "{{id}}", 0, y, w=12)
ts("Observability data volumes free", [
    ('kubelet_volume_stats_available_bytes{persistentvolumeclaim=~"vmsingle-vm|vlsingle-vm"}', "{{persistentvolumeclaim}}")],
   12, y, w=12, unit="bytes", desc="TrueNAS dataset wdredssd2tb/k8s (quota 300G)")
y += 8

# ---------------------------------------------------------------- ingress
row("Ingress (Traefik)", y); y += 1
ts("Requests/s by status class", [
    ('sum by (code_class) (label_replace(rate(traefik_service_requests_total[5m]), "code_class", "${1}xx", "code", "([0-9]).."))',
     "{{code_class}}")], 0, y, unit="reqps", stack=True)
ts("Top services by 5xx/s", [
    ('topk(8, sum by (service) (rate(traefik_service_requests_total{code=~"5.."}[5m])) > 0)', "{{service}}")],
   12, y, unit="reqps")
y += 8

# ---------------------------------------------------------------- logs
row("Logs & events", y); y += 1
logs_ts("Log lines per namespace / host", '* | stats by (kubernetes.pod_namespace, hostname) count() lines', 0, y)
logs_ts("Errors per namespace / host",
        '(level:~"(?i)^(error|err|fatal|crit|critical|alert|emerg)$" or _msg:~"(?i)\\b(error|fatal|panic)\\b") -kubernetes.container_name:event-exporter | stats by (kubernetes.pod_namespace, hostname) count() errors',
        12, y)
y += 8
logs("Kubernetes warning events",
     'kubernetes.container_name:event-exporter | unpack_json | type:Warning | fields _time, involvedObject.namespace, involvedObject.name, reason, message',
     0, y)
logs("Recent errors (all sources)",
     '(level:~"(?i)^(error|err|fatal|crit|critical|alert|emerg)$" or _msg:~"(?i)\\b(error|fatal|panic)\\b") -kubernetes.container_name:event-exporter',
     12, y)

dashboard = {
    "uid": "homelab-overview", "title": "Homelab / Overview", "tags": ["homelab"],
    "timezone": "browser", "refresh": "1m", "schemaVersion": 39, "editable": True,
    "time": {"from": "now-6h", "to": "now"},
    "links": [
        {"title": "Status page", "url": "https://status.umhomelab.com", "type": "link", "targetBlank": True},
        {"title": "Proxmox", "url": "/d/Dp7Cd57Zza", "type": "link"},
        {"title": "Nodes", "url": "/d/rYdddlPWk", "type": "link"},
        {"title": "Explore logs", "url": "/explore", "type": "link"},
    ],
    "panels": panels,
}

cm = {
    "apiVersion": "v1", "kind": "ConfigMap",
    "metadata": {"name": "dashboard-homelab-overview", "namespace": "monitoring",
                 "labels": {"grafana_dashboard": "1"}},
    "data": {"homelab-overview.json": json.dumps(dashboard, indent=1)},
}
with open(OUT, "w") as f:
    f.write("# GENERATED: Homelab / Overview Grafana dashboard (loaded by the Grafana dashboard sidecar).\n"
            "# Source: apps/monitoring/stack/tools/gen_overview.py (edit there and regenerate).\n")
    yaml.safe_dump(cm, f, sort_keys=False, width=200)
print("wrote", OUT, "panels:", len(panels))
