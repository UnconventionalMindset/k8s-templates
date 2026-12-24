# Matter QR dashboard: https://qr.umhomelab.com

Private inventory of every Matter device with its **setup code** (QR image + manual pairing code), area icon, name,
product picture and live status. Why it exists: neither Home Assistant nor the Matter server keeps setup codes, and
without a code a device that is removed from the fabric (or stuck, see `troubleshooting/2026-11-10-matter-node-busy.md`)
cannot be set up again.

## What it shows
- One card per Matter node (live from the Matter server): area icon, name, vendor/model, node id, serial, firmware,
  online/offline dot, product picture, and the recorded QR + manual code. Codes are blurred until you press **Show codes**.
- New nodes appear automatically (badge NEW) and are counted by the alerts until you name them and record the code.
- Edit (pencil): name, area, **QR text** (`MT:...`, from any QR scanner app on the sticker) and/or the manual code.
  The QR gives both images; codes are validated (Matter base38, Verhoeff check digit, vendor/product must match the device).

## Alerts (apps/monitoring/stack/rules.yaml, group `matter-qr`; metrics from `/metrics`, not routed by the ingress)
| Alert | Meaning |
|-------|---------|
| MatterDeviceMissingFromQrDashboard | a Matter server node is not in `registry.json` on disk (registry cannot be written) |
| MatterDeviceNotReviewedInQrDashboard | a new device appeared and was not named / recorded within 30 min |
| MatterDeviceWithoutSetupCode | devices without a code for 24 h |
| MatterQrInvalidSetupCode | a recorded code is invalid or belongs to another model |
| MatterDeviceRemovedStillListed (info) | listed devices that left the Matter server |
| MatterQrDashboardSyncStale / MetricsMissing | the cross-check is not running |
Uptime: Gatus checks `Matter QR dashboard` (+ backend) in group Smart home.

## Where things live
| What | Where |
|------|-------|
| code | ConfigMap `matter-qr-app` in ns `matter` (files in this directory) |
| login | Secret `matter-qr-auth` (`password`, `session-key`), not in git |
| state | PVC `matter-qr-data` (`nfs-dynamic`) -> `/data/registry.json` (mode 600), `/data/images/` (product pictures, downloaded from `images.json`). `ssd120/k8s` is snapshotted hourly and backed up daily by Kopia, so the codes are backed up |
| ingress | Traefik IngressRoute for `qr.umhomelab.com`, `/metrics` excluded, wildcard cert |

## Deploy / update
```bash
cd apps/smart/matter-qr
# first time only: login secret (random password + session key, nothing printed)
kubectl -n matter create secret generic matter-qr-auth \
  --from-file=password=<(printf %s "$(openssl rand -base64 24 | tr -d '/+=\n' | cut -c1-24)") \
  --from-file=session-key=<(printf %s "$(openssl rand -hex 32)")
# code + manifests
kubectl -n matter create configmap matter-qr-app --from-file=app.py --from-file=icons.json --from-file=images.json --from-file=seed.json \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -f matter-qr.yaml
kubectl -n matter rollout restart deploy/matter-qr      # after changing the ConfigMap
```
Read the password: `kubectl -n matter get secret matter-qr-auth -o jsonpath='{.data.password}' | base64 -d`.
Change it: recreate the Secret and restart the deployment (sessions are signed with `session-key`; rotating it logs everyone out).

## Notes
- **Security:** own login (constant-time compare, 5 failures/10 min lockout, signed `Secure; HttpOnly; SameSite=Strict` cookie, CSRF token on every
  change, strict CSP, `no-store`). Authentik is not in front because it needs a per-host Proxy Provider (see adguard/ingress.yaml); once one exists
  add the `authentik` middleware + outpost route to the IngressRoute as a second layer.
- **Product pictures:** `images.json` maps `<vendorId>-<productId>` to a URL; the pod downloads them once (server side) and caches them in
  `/data/images/`. To use your own picture, put `<vendorId>-<productId>.png|jpg|webp` there. No picture -> an icon tile (the Feller thermostat).
- **Seed:** `seed.json` holds the node names/areas at the time of creation, used only when `registry.json` does not exist yet.
- **Startup** installs `aiohttp` and `segno` (pinned, pure wheels) with pip into an emptyDir, so the node needs internet access to PyPI.
- Icons are from Material Design Icons (Apache-2.0), embedded in `icons.json`.
