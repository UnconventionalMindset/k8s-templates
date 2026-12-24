# Home Assistant automations after the hass migration, and zigbee2mqtt trigger patterns

Context: `hass` runs in-cluster (`apps/smart/hass/`) behind `hass.umhomelab.com`, with zigbee2mqtt and mosquitto also in-cluster (`apps/smart/zigbee/`, `apps/smart/mosquitto/`). After the migration from the previous standalone setup, some lights "got reassigned wrong" and stopped reacting to their automations. This doc records the actual root cause (not what it looked like at first), and the trigger patterns worth using going forward.

## How to inspect the live instance

The `hass` and `zigbee` pods run on the cluster and their `/config` is on NFS, so you can read everything with `kubectl exec` — no need to go through the UI or guess from YAML in this repo (`apps/smart/hass/hass.yaml` only has the Deployment/Service/IngressRoute, not the actual HA config):

```bash
kubectl get pods -n hass -n zigbee   # pod names change on redeploy
kubectl exec -n hass <hass-pod> -- grep -n -i -A15 'entrance' /config/automations.yaml
kubectl exec -n hass <hass-pod> -- grep -i entrance /config/home-assistant.log | tail -40
```

The registries that matter for "why didn't this fire/target anything" live under `/config/.storage/`:
- `core.area_registry` — areas; the real key is `id` (a slug like `entrance`), **not** `area_id`. Don't be fooled into reading `area_id` off an area object, that key doesn't exist there.
- `core.device_registry` — devices, each with its own `area_id`.
- `core.entity_registry` — entities; each has an `area_id` that, if `None`, means "inherit from the device's `area_id`" (look the device up by `device_id`).

A one-off script to resolve every entity's *effective* area (entity override, falling back to device) run inside the pod:

```bash
kubectl exec -n hass <hass-pod> -- python3 -c "
import json
dr = json.load(open('/config/.storage/core.device_registry'))
devmap = {d['id']: d for d in dr['data']['devices']}
er = json.load(open('/config/.storage/core.entity_registry'))
for e in er['data']['entities']:
    dev = devmap.get(e.get('device_id'))
    dev_area = dev.get('area_id') if dev else None
    eff_area = e.get('area_id') or dev_area
    print(e['entity_id'], '| eff_area=', eff_area)
"
```

## Root cause of the "entrance light doesn't turn on" bug

It was **not** a zigbee2mqtt/trigger problem. `home-assistant.log` showed `automation.entrance` running its actions repeatedly and recently (dozens of times, including minutes before the investigation) — the `binary_sensor.entrance_outdoor_sensor_occupancy` → `on` trigger from zigbee2mqtt was firing correctly every time.

The automation's **action** was the broken part:

```yaml
- action: light.turn_on
  target:
    area_id: entrance
```

This targets the *area* `entrance`, not a specific light. Resolving every `light.*` entity's effective area (script above) showed **zero** lights currently belong to area `entrance` — the migration preserved the two entrance *sensor* devices' area assignment (`Entrance PARASOLL`, `Entrance Outdoor sensor`, both correctly `area_id: entrance`) but dropped or moved the light's area assignment. So `light.turn_on` ran, matched no entities, and did nothing — silently, with no error in the log.

**Lesson: `area_id:` targets in actions are a silent-failure trap.** If a device's area assignment is ever wrong (migration, accidental drag in the UI, etc.), the action just does nothing — no warning, no log entry, nothing to grep for except "the automation ran but nothing happened." Prefer targeting an explicit `entity_id` for anything that matters, and reserve `area_id:` targets for cases where "turn on whatever happens to be in this area" is actually the intent.

## zigbee2mqtt → Home Assistant trigger patterns: what to use, what to avoid

There is no newer/different zigbee2mqtt↔HA integration to migrate to — MQTT discovery (what's already in use) is still the current recommended approach. The "clunky" feeling people report is specifically about **device triggers**, not the integration itself:

- **Device triggers** (`trigger: device`, with `device_id`/`entity_id` as opaque hex hashes) — picked from a friendly dropdown in the UI, but stored in YAML as unreadable hashes (see `FrontDoorClosed` in `automations.yaml` for an example already in this config). They also require physically triggering the device once before HA discovers the trigger at all. Community consensus (Home Assistant forums) is to avoid these for zigbee2mqtt entities entirely:
  > "I only use state triggers or mqtt triggers with Zigbee2MQTT, so I never need device id's."
- **Entity state triggers** — plain and readable, e.g. the sensor side of the `Entrance` automation already does this correctly:
  ```yaml
  - trigger: state
    entity_id: binary_sensor.entrance_outdoor_sensor_occupancy
    to: 'on'
  ```
  This is the recommended pattern for `sensor`/`binary_sensor` zigbee2mqtt entities.
- **Event entities** (`event.*`) — the modern (Zigbee2MQTT 2.0+) replacement for triggering off button/remote presses, replacing the older raw MQTT `action` topic approach. Trigger off the `event_type` attribute. Already in use in this config, e.g. the `Gangway` automation's `event.corridor_remote_action` trigger.
- **Raw MQTT topic triggers** (`trigger: mqtt`, `topic: zigbee2mqtt/<device>/action`) — an option if you want to skip HA's entity layer entirely, but entity/event triggers are usually nicer since they show up properly in the HA UI and dev tools.

So: never use the device-trigger picker for a zigbee2mqtt entity. Use a state trigger for sensors/binary_sensors, and an `event.*` trigger for buttons/remotes.

### If you want automations independent of Home Assistant's own uptime

Not needed for the bug above, but worth knowing: **zigbee2mqtt-automations** is a third-party extension (loaded via Z2M's Extensions API) that runs its own trigger/condition/action engine *inside* the zigbee2mqtt process, so critical rules (hallway light, door chime) keep working across HA restarts/upgrades. Tradeoffs: no blueprints, no access to HA's broader entity ecosystem, any state it depends on that's normally supplied by HA goes stale while HA is down, and it's arbitrary JS with full access to Z2M's state/MQTT connection (same trust level as Z2M core). Most people reach for it only for a handful of must-not-fail rules, not as a general replacement for HA automations.

## Checklist for fixing/auditing automations after a migration like this

1. Don't trust "the sensor/trigger must be broken" as the first theory — check `home-assistant.log` for the automation name first (`grep -i '<automation alias>' /config/home-assistant.log`). If it's running its actions, the trigger is fine and the bug is in the action or condition.
2. For any automation using `target: area_id: <area>`, verify at least one entity of the right domain actually resolves to that area (entity override, else device `area_id` — script above). Zero matches = silent no-op.
3. Grep `automations.yaml` for `trigger: device` — for any hit whose domain is a zigbee2mqtt entity, consider converting to a plain entity state trigger or an `event.*` trigger instead.

---

## Follow-up 2026-11-10 (night): device triggers removed, area targets fixed, OTBR instability

### What was actually wrong in `automations.yaml`
- **11 automations were silently disabled** since the migration (`... failed to setup triggers and has been disabled:
  Unknown device ...` in `home-assistant.log`). Four of them are mixed automations that also had a *live* trigger, so
  the whole automation was dead: `BedrToggle`, `HouseOff`, `BedrDialDecrFast`, `BedrDialIncrFast`. They were killed
  by one stale trigger each (device `f7e3db80...`, IEEE `0x187a3efffefa7906`, no longer in Z2M).
- ~30 `trigger: device` entries on Z2M/Shelly/binary_sensor/media_player were converted to `state` triggers on the
  Z2M `event.*` entity (or `binary_sensor`/`media_player` for the non-Z2M ones) plus a condition on the event.
- Backup of the previous file: `/config/automations.yaml.bak-pre-device-trigger-removal-20261110` (in the hass pod,
  on the NFS config volume). Files are *not* reloaded until Developer tools -> YAML -> **Automations** is pressed.

### Z2M event entity mapping (Z2M 2.14, `experimental_event_entities: true`)
The `action` string is split by Z2M's HA extension (`ACTION_PATTERNS` in `dist/extension/homeassistant.js`):

| old device-trigger subtype | `event_type` | extra attributes |
|---|---|---|
| `button_1_press_release`, `button_3_press`, `button_1_hold` | `press_release` / `press` / `hold` | `button: button_1` |
| `on_press`, `off_press` (RWL021) | `press` | `button: on` / `off` |
| `dial_rotate_left_fast` | `dial_rotate` | `direction: left`, `speed: fast` (`slow`, `step`) |
| `press_3` (Kinetic) | `press_3` | none (does not match any pattern) |
| Shelly input `double_push` | `double_push` | none |

Converted shape (one condition per old trigger, ids `t1..tn`):
```yaml
triggers:
- trigger: state
  entity_id: event.office_dial_action
  not_from: [unavailable]
  id: t1
conditions:
- condition: and
  conditions:
  - {condition: trigger, id: [t1]}
  - condition: template
    value_template: "{{ trigger.to_state.attributes.event_type == 'dial_rotate' and trigger.to_state.attributes.direction == 'left' and trigger.to_state.attributes.speed == 'fast' }}"
```

### GOTCHA: event entities fire on restart unless you say `not_from: unavailable`
Event entities restore their last event after a restart / Z2M restart: `unavailable -> <timestamp>` **with the old
`event_type` attributes**, which a plain `trigger: state` on the entity treats as a new button press. The existing
`Office` automation ("any button pressed", `light.toggle`) and `Reduit` therefore toggled lights on every Z2M or HA
restart. All `event.*` state triggers now carry `not_from: [unavailable]`. Do the same for every new one. **Never
restart HA or Z2M with the old file loaded while people sleep.**

### `area_id` targets
Single-room automations (`Office*`, `Reduit`, `Entrance`, `Kids`, `Office Auto`: 14 actions) now list the lights
explicitly (the set the area resolved to at the time). Left as area targets on purpose, because "everything in
these rooms" is the intent: `HouseOff`, `Off`, and the `Red Wheel` blueprint input.

### Not fixed, needs a decision (still disabled with `Unknown device`)
`KitchenOnFp2Sensor`, `KitchenOffFp2Sensor`, `DiningOffFp2Sensor`, `DiningOnFp2Sensor` (Aqara FP2, no longer in HA),
`FrontDoorOpened`, `FrontDoorClosed`, `WardrobeClosed` (front-door contact sensor `7c8111d4...`, no longer in HA).
They also have `light`/`timer` actions but no live trigger. Re-pair/re-add the sensor or delete them.

### Names look swapped
Automations named `Bedr*` are fired by the device named **Office Dial** and drive *Bedroom Ceiling*; `Office*` ones are
fired by **Bedroom Dial** and drive the Office lights. Behaviour was preserved as-is; check which dial hangs in which
room and rename the Z2M friendly names (not the automations) if they are swapped.

### OTBR keeps restarting (Thread)
Root cause in the log: `radio tx timeout` -> `HandleRcpTimeout() ... RadioSpinelNoResponse` -> otbr-agent exits; the
liveness probe then needed ~4 min to notice. About one restart every 25-30 min.
Likely contributor, **please confirm**: Thread and Zigbee run on the **same 802.15.4 channel, 15**
(`advanced.channel: 15` in Z2M; `channel:15` in the OTBR log), on two radios in the same SLZB-MR3 box, with Z2M at
`transmit_power: 20`. The log is full of `ChannelAccessFailure`. Fix: move Thread to channel 25 (pending dataset with a
delay, mains-powered Thread devices follow automatically). Note (2026-11-23): the active border router is now
`otbr-bnutzer`; the command below was written for the old `otbr` deployment, which is at 0 replicas.
```bash
kubectl -n otbr exec deploy/otbr-bnutzer -- sh -c '
ot-ctl dataset init active && ot-ctl dataset channel 25 &&
ot-ctl dataset pendingtimestamp $(date +%s) && ot-ctl dataset delay 300000 &&
ot-ctl dataset commit pending'
```
then watch `ot-ctl channel` / `ot-ctl neighbor table` for ~10 min. Probes in `apps/smart/otbr/otbr.yaml` were tuned so a
crash costs ~1.5 min instead of ~4 min.

### Matter/native Shelly duplicates: disabled (2026-11-10 ~02:05)
The three Shelly 1PM Mini Gen4 that were also commissioned over Matter (`Mirror` shower, `Matter device 3`, `Matter device 4`
in the living room; the native `shelly` integration already provides the same devices with input events and more
sensors) are **disabled** in HA (device `disabled_by: user`, their 27 entities `disabled_by: device`). They are
still commissioned on the Matter fabric, so the QR code / re-enable path remains: Settings -> Devices -> Matter ->
show disabled devices -> Enable. Nothing referenced them. HA's registries are rewritten while HA runs, so this was
done with HA scaled to 0 and a throwaway pod (`runAsUser: 1000`, the NFS files are uid 1000) editing
`.storage/core.device_registry` / `core.entity_registry`. Backups next to the files:
`*.bak-pre-matter-shelly-disable-20261110`.

Z2M may auto-start OTA when a bulb requests it (seen: `Passage Near garden`, Hue, ~25 min, lamp stays in its current
state). That is Z2M's built-in behaviour, not the `mqtt-ota-trigger` pod.
