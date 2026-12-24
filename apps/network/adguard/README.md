# AdGuard Home (ad-blocking DNS)

DNS service on **192.168.31.212** (MetalLB, UDP+TCP 53). Manifest: `adguard.yaml`. Web UI is not on the LAN IP.

## Resolution path
client -> AdGuard -> primary upstreams (DoH Cloudflare + Quad9, load-balanced) -> only if all fail: `fallback_dns`
(plain 1.1.1.1 / 9.9.9.9 / 8.8.8.8). Blocklists: AdGuard DNS filter, AdAway, HaGeZi Pro (~420k rules).

## Switching the LAN over (NOT done: it is a router/DHCP setting)
Nothing uses this resolver yet. In the router's DHCP settings hand out **DNS 1 = 192.168.31.212, DNS 2 = 1.1.1.1**.
The second entry is the client-side fallback: while the AdGuard pod reschedules (~1 min) clients keep resolving, just
without blocking. Test one device first (`nslookup doubleclick.net 192.168.31.212` must give 0.0.0.0).
Do not put AdGuard on the nodes' own resolver or CoreDNS upstream: the cluster would then depend on a pod it runs.
Internal names (`*.umhomelab.com`) already resolve to 192.168.31.100 through it (checked 2026-11-10).

## Config
The seed in `adguard.yaml` is only copied on first start. After that the config lives on the Longhorn volume
(`conf/AdGuardHome.yaml`) and is edited in the UI. UI: `kubectl -n adguard port-forward deploy/adguard 3000`, or
https://adguard.umhomelab.com (`ingress.yaml`), login `admin` + `kubectl -n adguard get secret adguard-admin -o jsonpath='{.data.password}' | base64 -d`. Not behind Authentik yet (needs a provider).

## Monitoring
Grafana *Homelab / Network*, Gatus group Network, alerts AdGuardDown / AdGuardUpstreamSlow, query log in VictoriaLogs
(`kubernetes.container_name:querylog`). See `apps/monitoring/stack/README.md`.
