# Matter node stuck "Busy" and unavailable in Home Assistant (2026-11-10)

## Symptom

One Matter-over-Thread module (the kitchen spots, `light.wireless_module_mtr_2`, Matter node 10, Tridonic
"Wireless module MTR" fw 1.2.2+1) stayed `unavailable` in Home Assistant for about 8.5 hours. It still answered pings
(`ping_node` true, Thread link healthy: LQ 3, about -71 dBm to the border router) but every Matter read, interview and
subscription returned `Received error status Busy (DataReport) (code 156)`. matter-server then backed off
(18 s, 37 s, 1 min ... up to **1 h**) between subscription attempts. Commands (`Identify`, `Toggle`, `On`/`Off`) still worked.
Only this node ever got Busy; the other 21 nodes recovered from the same events.

## Cause (timeline, UTC)

- 13:14 OTBR was unpinned from its node to test failover; the new pod crash-looped (3 min Thread outage).
- 13:15-13:33 Matter server was killed and recreated 6 times (placement/tolerations changes, `strategy: Recreate`).
  Each kill aborted node 10's subscription handshake half-way (`Operation aborted`, `peer-ack-missing`).
- 13:37 first `Busy` from node 10; it then never cleared on its own.

The module kept a stale session/exchange from the killed servers and refused all reads. This is inferred from the
timeline; the module is a firmware 1.2.2+1 device and only this one got stuck.

## What did NOT help

Restarting the Matter server (several times), moving Matter to another node, re-interviewing, pinging, waiting for the retry,
restarting OTBR and rebooting the SLZB. The Thread layer was never the problem. A power cycle of the module's circuit did.

## What fixed it

After the module was power cycled, matter-server noticed the node offline, opened a fresh CASE session, reads worked, but
matter-server still waited out its 1 h retry timer. One clean `kubectl -n matter rollout restart deploy/matter-server`
reset the timer and all 22 nodes subscribed immediately. Do this once, not repeatedly.

## Lessons / rules

- Change **one** of OTBR / Matter at a time, wait until `ot-ctl state` is `router` and Matter shows all nodes subscribed.
  Never restart Matter several times in a row: every kill can leave a device with a half-open subscription.
- If one node says Busy and the rest are fine, the device holds stale state: power cycle that device, then restart
  matter-server once to reset the retry timer. Re-interviews and server restarts alone do not clear it.
- Alert `MatterNodeCannotSubscribe` (logs-alerts.yaml) fires on repeated "Failed to establish subscription".
- **Never override a platform entity's state with pyscript `state.set` without keeping the `restored` attribute.** Home
  Assistant treats a state without `restored` as owned by another source and refuses to re-add the real entity
  (`Platform matter does not generate unique IDs ... already exists - ignoring`). A temporary assumed-state override of
  `light.wireless_module_mtr_2` caused exactly this; fix = delete the state with `state.delete`, then reload the Matter
  config entry.
- While a module is unreadable but accepts commands, `device_command` over the matter-server websocket
  (`ws://matter-server.matter.svc:5580/ws`, OnOff cluster 6: `Toggle`/`On`/`Off`) is a working stop-gap.

## Related findings the same day

- A Zigbee2MQTT device logged `Not supported` at start was never announced to HA (only `restored` placeholders).
  `zigbee2mqtt/bridge/request/device/interview` with `{"id": "<friendly name>"}` re-resolves the definition and
  triggers discovery. It can be published through HA (`mqtt.publish`, e.g. from a one-shot pyscript) without MQTT credentials.
- SLZB-MR3 safe commands (verified from its web UI code): reboot `GET /api2?action=4&cmd=3`; reset one radio
  `action=4&cmd=1&idx=0` (0 = Thread EFR32, 1 = Zigbee CC2674). Never `action=6` (flash).
- OTBR crashes with `Framing error` then `radio tx timeout` / `HandleRcpTimeout` (RCP stops answering over the serial-over-TCP
  bridge). Each crash takes wpan0 down and Matter commands fail with `ENETUNREACH`. Thread TX power resets to 5 dBm on every
  restart and Thread and Zigbee both use channel 15 inside the same SLZB-MR3.
