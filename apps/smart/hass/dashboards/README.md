# Home dashboard

Adaptive Home Assistant dashboard (one YAML file, works on phone and desktop). It lives on the
HA config volume as `/config/dashboards/home.yaml`; the copy here is the version-controlled source.

## How it is wired
`/config/configuration.yaml` registers it as a YAML-mode dashboard (sidebar entry **Home**, `/dashboard-home`):

```yaml
lovelace:
  dashboards:
    dashboard-home:
      mode: yaml
      title: Home
      icon: mdi:home-heart
      show_in_sidebar: true
      filename: dashboards/home.yaml
```

Registering/removing the entry needs an HA restart. **Editing `home.yaml` does not**: refresh the browser.

## Deploy a change
`kubectl exec -i` stdin silently truncates files this size (it produced an empty file), so send it as an argument:

```bash
P=$(kubectl get pod -n hass -l app=hass -o jsonpath='{.items[0].metadata.name}')
B=$(base64 -w0 apps/smart/hass/dashboards/home.yaml)
kubectl exec -n hass $P -- sh -c "echo '$B' | base64 -d > /config/dashboards/home.yaml"
```

## Views
Home (rooms, climate, media, appliances) · Rooms (every light, per room) · Energy (Shelly Pro 3EM, plugs, relays) ·
System (low batteries / updates / unavailable via auto-entities, Zigbee2MQTT link).

Cards used: core `tile`, `heading`, `conditional`, `weather-forecast`, plus the already-installed
Mushroom, mini-graph-card and auto-entities. No new HACS plugins.

## Adding the Reolink front-door camera
Once the Reolink integration is added, find the camera entity (usually `camera.<name>_fluent` or `_clear`) and
replace `camera.front_door_fluent` in `home.yaml` (2 places: the section `visibility` and the `picture-entity`).
The "Front door" section then appears automatically on the Home view.

## Known gaps
- Room tiles toggle lights by `area_id`. If a light's area is wrong the tap does nothing (see
  `troubleshooting/2026-11-10-hass-zigbee2mqtt-automation-triggers.md`); the tile's "N on" count uses the same area, so it shows it.
- Several automations are disabled for `Unknown device` (FrontDoorOpened/Closed, *Fp2Sensor, WardrobeClosed). Unrelated to this dashboard.
