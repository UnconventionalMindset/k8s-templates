# Node failover test: Mosquitto, Z2M, Home Assistant, OTBR, Matter (2026-11-10)

Each app was moved to another node with a temporary `nodeSelector` patch (reverted afterwards) and checked.
No node was actually taken down; this tests rescheduling, not a crash. Storage is NFS for all of them.

| App | Moved | Result | Downtime |
|---|---|---|---|
| Mosquitto | hs -> e1 | OK. HA reconnected at once, Z2M after a `connack timeout` | ~30 s MQTT gap |
| Zigbee2MQTT | hs -> e2 | OK. Coordinator resumed, 35 devices joined, LB IP 192.168.31.228 serves | ~45 s |
| Home Assistant | e1 -> e2 -> hs -> e1 | OK. ipvlan `net1` 192.168.31.233 attached on every node, Matter/MQTT/OTBR connect | 1-2 min (image pull on a node that never had it: 1m24 s) |
| OTBR | e2 -> e1 -> e2 | OK. Same dataset/extaddr/channel 15, `router` in ~1 min, neighbours 13 -> 11 -> 12 | ~1 min Thread outage |
| Matter | e2 -> e1 -> e2 | OK. 22/22 nodes online, HA reconnected | ~35 s |

The earlier hs crash loop (`spinel_driver.cpp:87 Init() Failure`) was NOT reproduced on e1 or e2. hs itself was not
retried for OTBR/Matter.

## Changes made
- HA config entries for OTBR and Matter pointed at `192.168.31.192` (e2's IP). Now
  `http://otbr.otbr.svc.cluster.local:8081` and `ws://matter-server.matter.svc.cluster.local:5580/ws`. Backup:
  `/config/.storage/core.config_entries.bak-svc-20261110-135849` (HA volume). An ipvlan pod usually cannot reach its own
  host's IP, so the old URLs would have broken as soon as HA ran on e2.
- Mosquitto: `strategy: Recreate` (default RollingUpdate ran two brokers on the same NFS db during a rollout).
- OTBR: `nodeSelector: e2` -> preferred nodeAffinity for e2 (runs anywhere if e2 is down).
- Matter: `nodeSelector: e2` removed, no affinity to OTBR. Matter and OTBR can run on different nodes (tested Matter
  on e1 and on hs with OTBR on e2: 22/22 nodes online; hs needed ~2.5 min for one slow Thread device). Matter reaches
  Thread through the route OTBR advertises on the LAN (router advertisement with route info, `fd44:c9af:7dda:1::/64 via
  <OTBR node> dev ens18 proto ra`). That needs `accept_ra=2` and `accept_ra_rt_info_max_plen=64` on `ens18` of the
  node Matter runs on; the OTBR container only sets them on its own node (and Kairos defaults to `accept_ra=0`), so Matter
  has a privileged init container (`ipv6-ra-sysctl`, busybox) that sets them on whatever node it lands on.

## Caveats
- If OTBR is down, Matter keeps running but its Thread devices are unreachable until OTBR is back (the route
  expires ~30 min after the last router advertisement). Nothing to restart in Matter afterwards.
- Failover is only as fast as the image is cached. HA's image (673 MB) was pulled on e2/hs for the first time during
  this test; all three nodes have it now.
- Real node death: pods get rescheduled ~30 s after `not-ready` (tolerations), plus start time. Not tested with a
  real node failure.
- Still disabled at every HA start (known, see 2026-11-10-hass-zigbee2mqtt-automation-triggers.md): KitchenOn/Off,
  DiningOn/Off Fp2Sensor, FrontDoorOpened/Closed, WardrobeClosed.
- Z2M `AVAILABILITY_ENABLED`/`LAST_SEEN` env vars were applied at 14:27 (35 devices rejoined in ~40 s).

## Authentik in front of thread. and matter. (2026-11-10, ~15:00)
`thread.umhomelab.com` (OTBR web UI) and `matter.umhomelab.com` (Matter dashboard) had no forward-auth, because no
Authentik provider existed for them (every request 404'd at the outpost). Created in Authentik, copied from the
Home Assistant provider: Proxy Provider `Thread (OTBR)` (pk 50) and `Matter` (pk 51), both `forward_single`, with
applications `thread-otbr` and `matter`, no policy bindings (same as hass / zigbee2mqtt: any logged-in user), both
added to the embedded outpost (13 -> 15 providers). The IngressRoutes now follow the hass pattern: a priority-110
route for `/outpost.goauthentik.io/` straight to `authentik-server`, and the main route with the `authentik`
middleware. Verified: unauthenticated GET / now returns 302 to auth.umhomelab.com (like hass.), outpost callback
path 204. Home Assistant is unaffected: its Matter/OTBR entries use the Services, not these hosts.
Rollback: remove the `middlewares` block and the outpost route from the two IngressRoutes and re-apply.
Still open: the node ports 8081/8082/5580 are reachable on the node LAN IPs without auth (LAN/VPN only); closing
them needs a node-level firewall rule (Kairos config), see above.
