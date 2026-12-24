# Immich slow thumbnails and duplicate assets: findings (2026-11-10)

Nothing in Immich was modified: all queries were read-only (no asset stacked, trashed or deleted). The only change made
was to the monitoring dashboard and alert (see "Ingress latency review").

## Summary
Thumbnail/video loading was very slow twice (16:41 and 16:49 UTC). The cause is NOT found yet: server CPU, Postgres, DNS,
storage reads, the ingress and TrueNAS were all checked and are healthy (see "Second occurrence"). Separately, 21 photos the
server already has are re-uploaded by the phone each time the app is opened.

- **Slow thumbnails:** about 141 tiny thumbnails all took 5.4 to 7.3 s and finished together, while Immich, Postgres,
  the nodes and the network were idle.
- **Re-uploads:** 239 rejected uploads in the last 6 hours, all for the same 21 existing photos. The server answers
  correctly; the phone does not mark them as backed up.
- **Existing duplicates:** 212 groups of assets share filename and capture time (42 with identical size); Immich's own
  finder flags 1,607 groups, mostly near-duplicates.

## Slow thumbnails and videos (16:41 UTC)
All 141 requests ended at the same moment: they were held and then released together.

| Check | Result |
|---|---|
| Thumbnail requests, 16:41:50 | 141 requests of 6 to 11 KB, p50 5.4 s, max 7.3 s, all finishing together |
| Concurrent uploads | about 40 `POST /api/assets`, some 100+ s, four aborted by the client (HTTP 499) |
| Immich CPU | 0.01 to 0.1 cores |
| Postgres, Redis | quiet |
| Node CPU and I/O wait | normal on all three nodes (hs peaked near 15%) |
| TCP retransmits, NIC drops | negligible |
| NFS retransmits | zero |
| Immich logs | no errors or restarts, only a websocket connect and disconnect |
| Path | Traefik and Immich ran on the same node (hs): no network hop between them |

**Earlier theory, disproved:** that the upload burst saturated the client link. The second occurrence (16:49 UTC) began
about 40 s after the uploads had finished (uploads 16:48:00 to 16:48:47, first slow request 16:49:27), and the app only
re-uploads when it is opened. The client address in the log (192.168.31.191 = e1) is most likely MetalLB source-NAT
(Traefik's LoadBalancer IP is announced from e1), not a VPN gateway, so the real client IP is not visible in Traefik.

## Second occurrence (16:49 UTC) and what was ruled out
Same shape: a burst of about 100 thumbnail/video requests (mostly old assets) all taking 5.4 to 8 s, tiny responses, ending
together, with `Overhead` near 0 (the time is inside the origin phase). Checked, with the result at the time of the event:

| Suspect | Evidence | Verdict |
|---|---|---|
| Upload saturation | slow requests started 40 s after uploads ended | disproved |
| Immich CPU / Node | 0.01 to 0.1 cores; 150 parallel requests inside the pod answer in 0.1 to 0.36 s | no |
| Ingress / HTTP/2 | 130 parallel requests through Traefik over one HTTP/2 connection: p95 0.5 to 0.9 s | no |
| Postgres | 30 parallel new connections connect in 50 to 200 ms; no slow-query log entries; 58 idle of 100 connections | no |
| DNS in the pod | 60 parallel lookups, max 344 ms over 6 rounds (no 5 s timeouts) | no |
| Thumbnail files / NFS | the 187 exact slow thumbnails read in 80 ms (cold), all on the SSD pool; random cold reads p50 4.5 ms | no |
| TrueNAS disks | no stall matching 16:41:40 or 16:49:20 | no |
| Node pressure (PSI) | no memory or I/O pressure; CPU pressure about 11% on all nodes (VM CPU contention) | not the cause |

Not yet tested: the authenticated thumbnail path (session lookup plus access check) under a real burst, and what Node itself
measures per request. Both need Immich-side data: either an API key to replay a burst, or Immich telemetry
(`IMMICH_TELEMETRY_INCLUDE=all`, restarts the server for about 30 s) to record request durations inside Node.

## Ingress latency review
No application has a real latency problem. The first high numbers on the "Homelab / Network" dashboard were
measurement artifacts.

| Host | Apparent p95 | Real cause |
|---|---|---|
| ntfy, Home Assistant, Vaultwarden | up to 31 min | websockets, counted when they close |
| Grafana | 12 s | one `/api/live/ws` websocket; normal pages answer in 40 to 140 ms |
| Immich | 2.0 to 2.3 s | photo uploads (`POST /api/assets`) and the long-running `/api/sync/stream` |

Traefik and Authentik add 0 to 5 ms per request. With streams excluded, the slowest real p95 over 2 hours: Jellyfin
579 ms, Authentik 404 ms, Homarr 146 ms, Grafana 142 ms, AdGuard 139 ms.

Change made: the latency panels, the access-log panels and the `IngressServiceSlow` alert count only GET/HEAD requests
and drop websocket/stream requests (status 0) (`apps/monitoring/stack/tools/gen_network.py`, `rules.yaml`). Immich upload
speed is not measured by this.

## The 21 re-uploaded photos
The phone re-sent photos Immich already stores, so each attempt was rejected by the unique (owner, checksum) rule
(Postgres `UQ_assets_owner_checksum`). All 21 are healthy: active, not in trash/archive, not external, owned by Jacopo,
with thumbnails. The upload endpoint answers with a duplicate response, so there is nothing to repair server-side; the
phone does not record them as backed up and queues them again.

Files (taken date, size): IMG20260702211738.heic, IMG20260702211731.heic, IMG20260702211725.jpg,
IMG20260702211722.jpg, IMG20260702165556.jpg, IMG20260702165553.jpg, IMG20260702165547.jpg, IMG20260702165543.jpg,
IMG20260703185813.jpg, IMG20260703185806.jpg, IMG20260703185750.jpg, IMG20260703185749.jpg, IMG20260705172448.jpg,
IMG20260705172444.jpg, IMG20260717122404.jpg, IMG20260724002011.jpg, IMG20260724002010.jpg, IMG20260813152630.jpg,
MVIMG_20260923_142957.jpg, IMG20261024160129.jpg, IMG20261024161028.jpg (5.8 to 18 MB each, July to October 2026).
`MVIMG_20260923_142957.jpg` belongs to Jacopo but is stored under Tatjana's library folder.

Fix on the phone: log out of the Immich app and back in to force a fresh sync; if the 21 still appear in the backup
queue, use the app's reset/re-sync option for local backup state. If retries continue, inspect the app's sync requests.

## Existing duplicates in the library
140,564 assets (62 in trash).

| Signal | Count | Meaning |
|---|---|---|
| Immich duplicate finder (visual similarity) | 1,607 groups, 4,274 assets | mostly near-duplicates (burst shots); 1,285 are pairs |
| Same owner, filename and capture time | 212 groups, about 425 assets | likely the same photo/video stored more than once |
| of which identical file size | 42 groups | most likely true duplicates, mostly videos (e.g. `20220820_025249.mp4`, 3 copies of 252,566,325 B) |
| of which different size | 170 groups | re-encoded, edited or a different file with the same name |

The same-name groups contain no trashed assets, and no Immich duplicate group spans more than one owner. The per-group
report (owner, file, time, copies, sizes, asset IDs) is a scratch CSV, not committed:
`/tmp/claude-1000/-home-jac-homelab-k8s-templates/05751eb7-7820-4fa0-9f2e-ef55da714197/scratchpad/immich-duplicates-report.csv`.

## Next steps
1. On the phone: log out and in again, then reset local backup state if the 21 photos keep retrying.
2. Optional, non-destructive: stack the 42 same-size groups (stacks keep every file and can be undone in the UI). Needs an
   Immich API key with stack permission; production data should not be written to the database directly.
3. Review the 170 same-name/different-size groups and the near-duplicates in Immich's duplicate review screen. Any
   trashing is a decision for the library owner.
4. Find the slow-thumbnail cause (see "Second occurrence"): needs Immich-side request timing or an API key to replay a burst.
