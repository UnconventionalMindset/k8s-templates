# Zigbee2MQTT bindings and groups: HA-independent lights (parked idea)

Status: **not implemented**, written down on 2026-11-10 for later. Today every Hue dial / button / motion press goes
sensor -> radio -> TCP (SLZB-MR3) -> Z2M -> MQTT -> Home Assistant -> automation -> MQTT -> Z2M -> radio -> light.
That is ~10 hops and works only while the cluster, Mosquitto and HA are all up (and, until the 2026-11-10 fix, only
while the automation had no dead device trigger).

## What bindings give you
A Zigbee *binding* makes the remote talk to the light directly over the mesh. No MQTT, no HA, ~50 ms instead of
~300-800 ms, and it keeps working while the cluster is being upgraded or rebooted. HA still sees the events (Z2M
publishes them), so you can keep automations for the clever parts and bind only the "must always work" ones.

Good candidates in this house (all Hue-to-Hue or Hue-to-Zigbee-light):
- `Office Dial` / `Bedroom Dial` / `Shower Dial` -> the light(s) of that room: on/off, dim (the rotary), colour temp.
- `Corridor Remote` (RWL021) -> corridor lights group.
- Hue motion sensors (`Corridor Motion sensor`, `Passage Motion sensor (*)`) -> a *group* of the hallway lights.
  (Motion sensor binding is on/off only; the "extend delay" counter logic in HA would not apply.)

Not good candidates: anything that mixes protocols (Matter spots, Shelly) or needs conditions (sun, illuminance, counters).

## How (Z2M frontend, `zigbee.umhomelab.com`)
1. **Groups**: Groups -> create e.g. `corridor_lights`, add the Zigbee lights. Groups are also one radio message instead
   of N, so "all lights off" gets faster and more in sync. HA gets a `light.corridor_lights` entity for free.
2. **Bind**: open the remote/sensor device -> *Bind* tab -> source endpoint -> target = the group or the light ->
   tick the clusters (`genOnOff`, `genLevelCtrl`, `lightingColorCtrl`) -> Bind. Battery devices must be **woken**
   (press a button) while you click Bind, otherwise the request times out.
3. After binding, the remote's buttons also act directly on the light. The HA automation for the same button will
   then act **twice** (e.g. a toggle automation + a bound toggle = nothing happens). Disable the HA automation for
   every button you bind, or bind only the buttons HA does not use.
4. Test with one light/remote first, not at night.

## Caveats
- Hue dial (RDM002) bindings only work for the buttons/dial the device sends as ZCL on/off/level commands. Its
  fast/slow/step dial modes in HA (`dial_rotate` + `direction` + `speed`) are a Philips-specific cluster and are
  only seen by Z2M, so brightness *steps* still go through HA unless you bind `genLevelCtrl`.
- A binding is stored in the device. Removing the group/light from Z2M without unbinding leaves orphans.
- Groups and bindings live in Z2M's `configuration.yaml`/`database.db` on the NAS; they survive pod restarts and
  are covered by the NAS backup, but a coordinator replacement needs re-pairing anyway.
- Optional middle step if only HA-restart independence matters: the `zigbee2mqtt-automations` extension
  (see `troubleshooting/2026-11-10-hass-zigbee2mqtt-automation-triggers.md`).
