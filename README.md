# FilaMan Moonraker Component

*[Deutsche Version](README.de.md)*

Native Moonraker component for FilaMan.

## Contents

- [Features](#features)
- [TODO](#todo)
- [Native Spoolman clients](#native-spoolman-clients)
- [Installing on the Snapmaker U1](#installing-on-the-snapmaker-u1)
- [Configuration](#configuration)
- [Endpoints](#endpoints)
- [Remote methods](#remote-methods)

## Features

- [x] Tracks active and per-extruder spools via Moonraker endpoints and remote methods
- [x] Collects extrusion length from Klipper toolhead updates
- [x] Converts length (mm) to weight (g) using spool filament metadata
- [x] Reports usage once to native FilaMan endpoint `/api/v1/spools/{id}/consumptions`
- [x] Uses PLA fallback density (`1.24 g/cm3`) when filament density is missing
- [x] Watches Klipper filament sensors and releases the spool when a toolhead runs empty
- [x] Exposes Spoolman endpoints, notifications, discovery, and history for native clients
- [x] Preserves FilaMan HTTP API access and Moonraker WebSocket notifications
- [x] Synchronizes per-tool `Tn.spool_id` macro variables with extruder assignments

## TODO

- [ ] Verify panel rendering and interaction in installed Mainsail and HelixScreen clients
- [ ] Exercise Snapmaker U1 printer synchronization on hardware after compatibility changes
- [ ] Recheck compatibility filament deletion after the backend plugin's HTTP 500 is fixed
- [ ] Resolve intermittent missing events on the backend's direct WebSocket channels

## Native Spoolman clients

The user tested Fluidd on Elpis on November 24, 2026 and reported that it looks
good. Mainsail and HelixScreen panel interaction remains unverified.

Stock Mainsail, Fluidd, HelixScreen, and other Spoolman-aware Moonraker clients can
use the Spoolman integration provided by `[filaman]`. Enable FilaMan's
[Spoolman API plugin](https://github.com/Fire-Devils/filaman-spoolmanapi-plugin)
on the FilaMan server. Configure **only `[filaman]`** in Moonraker; a separate
`[spoolman]` section is rejected to prevent competing integrations.

The component advertises `spoolman` in `/server/info` and publishes a virtual
`config.spoolman.server` in `/server/config`. By default that URL is the FilaMan
base URL plus `/spoolman`. Its proxy forwards Spoolman requests to
`<that URL>/api/v1/`, including queries, CRUD requests, and proxy v1/v2 responses.
It preserves upstream errors instead of falling back to incompatible native data.
Operations not implemented by the server plugin retain its HTTP error, including
501 for extra-field definition writes and backups; this component does not add
those backend features.

Clients that open a direct backend WebSocket connect to the FilaMan plugin's
`/spoolman/api/v1/` channels. The published URL must therefore be reachable from
the client devices as well as Moonraker. HTTPS browser sessions need an HTTPS
backend with WebSocket forwarding. The plugin's IP allowlist must permit both
Moonraker and clients that connect directly. The FilaMan API key stays on
Moonraker; it is not sent to the Spoolman compatibility API.

FilaMan-to-Moonraker requests continue to use `/server/filaman/*` and Moonraker's
WebSocket JSON-RPC API. Assignments and consumption tracking are shared with the
Spoolman endpoints. Ordinary Spoolman assignment requests target the active
extruder; FilaMan's explicit `extruder` parameter remains available.

For independent tools, the component subscribes to `gcode_macro T0.spool_id`,
`gcode_macro T1.spool_id`, etc. Mainsail tool selections and equivalent macro
updates are imported into `extruder_spools`, including tools that are not active.
Assignments through either API update the matching macro, without selecting a
tool or moving it. When `[save_variables]` exists, the component also updates
Mainsail's `tN__spool_id` saved variable so an old saved value cannot undo a new
FilaMan assignment at the next restart. Frontend `lane_data` metadata is left
to the frontend.

Mapping uses the `extruder` reported by `tool Tn` when available, otherwise the
usual T0 → `extruder`, TN → `extruderN` convention on multi-extruder printers
whose numbered spool macros fit the available extruders. Macros without `spool_id`,
unknown extruders, and ambiguous mappings are skipped. Positive macro values
are imported on startup; an unset macro is restored from a persisted FilaMan
assignment. Later macro clears clear the assignment as well. Status exposes
`tool_macro_extruders` and `tool_spool_errors` for diagnosis.

On FilaMan's Moonraker driver, use `toolhead_only`, `slot_count: 1`, empty
`slot_targets`, and empty slot-sensor overrides for an independent toolchanger.
The real extruders are discovered separately; `slot_count` above one creates
fallback virtual trays, not additional tools. Driver 0.2.6 also reports the
toolhead group in `ams_units` so FilaMan keeps those cards active.

For software-only live tests on `kinematics: none`,
`tests/fixtures/filaman_virtual_tools.py` adds an `extruder1` status object with
no pins, heaters, or motion queue. Its matching `.cfg` defines T0/T1 spool
variables without tool-selection commands. Install the module in Klipper's
`klippy/extras`, include the configuration, and restart Klipper and Moonraker.
Run `scripts/tool_sync_smoke_test.py` in Moonraker's Python environment to test
both directions and restart recovery using temporary spools. The test sends
variable updates and a Klipper restart, restores assignments, and removes the
temporary spools. It rejects printers outside that explicit virtual fixture.

`GET /server/filaman/status` exposes `filaman_connected` and `spoolman_connected`
separately. If native FilaMan access works but its compatibility API is missing or
blocked, native tracking continues and `spoolman_error` explains the failure.
Assigned spools are checked for deletion during the HTTP availability poll
(normally every 30 seconds).

The native active-spool notification remains `notify_active_spool_set`.
FilaMan also exposes `notify_filaman_active_spool_set`; this avoids emitting the
same native notification twice for a single assignment. Explicit JSON `null`
and an omitted `spool_id` both clear the assignment.

Run local checks with `py -3.14 -m unittest discover -s tests -v`. For live
protocol checks, run `scripts/smoke_test.py` on the Moonraker host using its
Python environment and `--origin https://<frontend-host>`. Adding `--write-test`
creates temporary inventory and tests assignments, consumption, notifications,
and deletion; it restores the active spool and cleans up the temporary records.
It sends no G-code. Some backend plugin versions return HTTP 500 for filament
deletion; the script reports that limitation and uses native FilaMan deletion
to clean up only its own temporary records.
Live checks have also observed missing backend WebSocket events despite successful
connections. The smoke test reports those as failures and still cleans up its
records. Direct backend event delivery needs separate investigation; protocol
checks do not substitute for testing the installed frontend panels.

## Installing on the Snapmaker U1

Out of the box the U1 allows no SSH access, and files you add do not survive a reboot. Two
preparation steps are therefore required before installing this component: the custom
firmware and debug mode.

### 1. Flash the paxx12 custom firmware

The component requires the
[SnapmakerU1 Extended Firmware](https://github.com/paxx12-snapmaker-u1/SnapmakerU1-Extended-Firmware),
which enables SSH access. Copy the `.bin` onto a FAT32-formatted USB drive and install it
on the printer via **About → Firmware version → Local Update**; the
[installation guide](https://snapmakeru1-extended-firmware.pages.dev/install.html)
covers this in detail.

The printer is then reachable over SSH (port 22, user `root` or `lava`, password
`snapmaker`):

```bash
ssh lava@<printer-ip>
```

> This is root access with a default password. Only use it on a trusted network, and
> change the password after the first login.

### 2. Enable debug mode

Without debug mode the filesystem is reset on every reboot — the component you copied
would be gone the next time the printer starts. Debug mode is enabled by an empty `.debug`
file:

```bash
touch /oem/.debug
reboot
```

> Switching to debug mode resets the Wi-Fi settings. The printer has to be reconnected to
> your Wi-Fi once afterwards.

### 3. Upload the component

Copy `filaman.py` into Moonraker's components directory over SSH:

```bash
scp filaman.py lava@<printer-ip>:/home/lava/moonraker/moonraker/components/
```

Then add the `[filaman]` section to `moonraker.conf` (see
[Configuration](#configuration)) and restart Moonraker. Whether the component loaded is
reported in `moonraker.log` and by `GET /server/filaman/status`.

### 4. Choose a frontend

Use the native Spoolman panel in a frontend that supports it; no FilaMan frontend
fork is required. The separate FilaMan card in
[ManuelW77/fluidd](https://github.com/ManuelW77/fluidd) remains optional.

## Configuration

Add this section to `moonraker.conf`:

```ini
[filaman]
server: http://192.168.1.50:8000
api_key: uak.123.xxxxxxxxxxxxxxxxxxxxx
sync_rate: 5
default_density_g_cm3: 1.24
default_diameter_mm: 1.75
```

### Options

- `server` (required): Base URL of your FilaMan instance
- `spoolman_server` (optional): Public base URL of FilaMan's Spoolman API plugin;
  defaults to `<FilaMan base URL>/spoolman`. Set this when the compatibility API
  uses a different reverse-proxy mount. Use the base URL, without `/api/v1`.
- `api_key` (recommended): FilaMan API key token (`uak.<id>.<secret>`), see
  [Where to get the API key](#where-to-get-the-api-key)
- `sync_rate` (optional): Report interval in seconds, default `5`
- `default_density_g_cm3` (optional): fallback density, default `1.24`
- `default_diameter_mm` (optional): fallback filament diameter, default `1.75`
- `track_filament_sensors` (optional): watch Klipper filament sensors, default `True`
- `clear_spool_on_runout` (optional): release the spool when the sensor reports no
  filament, default `True`
- `runout_debounce` (optional): seconds the sensor must stay empty before the spool is
  released, default `1.0`
- `filament_sensors` (optional): explicit extruder → sensor mapping, see below
- `respond_to_filament_requests` (optional): answer `filament_detect.state` requests from
  the printer, default `True`
- `repush_on_startup` (optional): re-send all assigned spools to the printer once after
  Klipper becomes ready, default `True`
- `repush_delay` (optional): seconds to wait before that re-push, default `10.0`

### Where to get the API key

The `api_key` is issued by **FilaMan**, not by Moonraker or Klipper. Create it in your
FilaMan instance under **Admin → user settings → API Keys**. A valid key looks like
`uak.<id>.<secret>`.

> **Not the device tokens.** The *Device tokens* in the admin panel are a different
> credential and will not authenticate this component — requests keep failing without an
> obvious error. This is the most common setup mistake.

If the key is wrong or missing, `GET /server/filaman/status` reports the problem in
`last_error` and `filaman_connected` stays `false`. The resolved API URL is logged to
`moonraker.log` on startup.

### Keeping credentials in moonraker.secrets

`server` and `api_key` accept Moonraker's secret placeholders:

```ini
# moonraker.conf
[secrets]

[filaman]
server: {secrets.filaman.server}
api_key: {secrets.filaman.api_key}
```

```ini
# moonraker.secrets
[filaman]
server: http://192.168.1.50:8000
api_key: uak.1.xxxxxxxxxxxxxxxxxxxxx
```

`server`, `api_key`, and `spoolman_server` are expanded only when the value references a
template — a plain key containing a literal `{` is passed through untouched. A
placeholder pointing at a missing entry aborts startup with a config error naming the
option, instead of silently leaving the printer disconnected.

## Filament removal detection

When a sensor reports `filament_detected: false`, the spool assigned to that extruder is
released after `runout_debounce` seconds: usage tracking stops, the FilaMan card shows no
spool, and the printer channel is cleared via `filament_detect/set`.

Every sensor has to belong to an extruder for this to work. Each sensor is assigned
either automatically or manually.

### Occupancy at startup

A `filament_motion_sensor` reports `filament_detected: false` until its encoder has seen
movement — `RunoutHelper` starts out `False` and the initial pin state is never reported.
Right after a power cycle, `false` therefore means *not measured yet*, not *empty*. The
component treats a sensor's `false` at startup as **unknown** and never releases a spool
on it; only a `true`, or a later change during operation, counts.

Where the printer exposes `print_task_config.filament_exist` (Snapmaker U1), that array is
used as the authoritative occupancy instead — it is what the printer's own display shows,
so a toolhead emptied while the printer was off is still detected and released. Without
that object, occupancy simply stays unknown until the sensor reports something.

An entry only counts while the printer is not probing that channel, though: when
`filament_detect.state[channel]` reads *detecting*, the matching `filament_exist` entry has
not been filled in yet and is treated as **unknown**. After a power cycle that probe is
regularly still running by the time Klipper reports ready, and taking the empty entry at
face value would have released every assignment before the printer ever asked.

Unknown never blocks anything: spools are still re-pushed to the printer, and only a
*confirmed* empty channel is skipped. `GET /server/filaman/status` exposes the merged
`filament_present` (`true` / `false` / `null`) plus the raw `sensor_present` and
`printer_present` maps.

### Automatic assignment

On every Klipper restart the component lists all `filament_switch_sensor` and
`filament_motion_sensor` objects — the same sensors fluidd lists under *Runout sensors* —
and derives an extruder from each sensor name. The first matching rule wins,
case-insensitively:

| Rule | Matches | Example |
| --- | --- | --- |
| Leading `e` + number | `^e(\d+)` | `e0_filament` → `extruder` |
| `extruder` + number | `extruder(\d+)` | `extruder1_runout` → `extruder1` |
| Leading `T` + number | `^t(\d+)` | `T2_sensor` → `extruder2` |
| Trailing number | `(\d+)\D*$` | `filament_sensor_1` → `extruder1` |

Index `0` maps to `extruder`, every other index `N` to `extruderN`. A sensor without any
number is only assigned on a printer that has exactly one extruder.

Two safeguards keep a wrong guess from doing damage: a sensor is ignored when the derived
extruder does not exist on the printer, and when an extruder already has a sensor the
later one is ignored with a warning. So an ambiguous name on a multi-extruder printer is
skipped rather than attached to the wrong toolhead.

### Manual assignment

If the naming on your printer does not fit those rules, map the sensors yourself with
`filament_sensors`. It takes one `extruder = sensor` line per toolhead and overrides the
automatic rules:

```ini
[filaman]
filament_sensors:
    extruder = e0_filament
    extruder1 = e1_filament
    extruder2 = e2_filament
    extruder3 = e3_filament
```

The sensor may be written as the bare name (`e0_filament`) or as the full Klipper object
name (`filament_motion_sensor e0_filament`). Sensors you do not list still go through the
automatic rules, so partial mappings are fine. Set `track_filament_sensors: False` to
switch the whole feature off.

### Checking the result

Whichever way the mapping was produced, it is logged to `moonraker.log` on startup:

```
FilaMan tracking filament sensors: e0_filament -> extruder, e1_filament -> extruder1
```

Sensors that could not be assigned are logged too. The same mapping is returned by
`GET /server/filaman/status` as `filament_sensors`, alongside the current per-extruder
state in `filament_present`. Changes are pushed as the
`filaman:filament_presence_changed` notification.

## Keeping the printer in sync

Printers exposing a `filament_detect` object (Snapmaker U1) lose their filament info on
power cycle. Two mechanisms restore it:

- **On request:** the component subscribes to `filament_detect.state`. A value of `1` for
  a channel means the printer is asking for filament info, and the component answers with
  the spool assigned to that extruder (channel 0 → `extruder`, channel 1 → `extruder1`, …).
  Channels without a FilaMan assignment are deliberately left alone, so a parallel RFID
  read is never overwritten with an empty payload.
- **On startup:** `repush_delay` seconds after Klipper becomes ready, every assigned spool
  is sent to the printer once. Extruders whose sensor reports no filament are skipped. The
  delay is needed because the printer keeps running its own filament detection while
  booting and overwrites anything that arrives before that has finished. Raise it if the
  default is not enough on your machine.
  Deliberately a single push — each push clears the channel before setting it again, so a
  second one would only make an already correct channel flicker.

Both can be turned off via `respond_to_filament_requests` and `repush_on_startup`. The
last seen state array is exposed as `filament_detect_state` by
`GET /server/filaman/status`.

- **On request:** `POST /server/filaman/repush` repeats the same startup repush
  immediately, for when the printer still shows a channel as unknown and you would
  rather not restart Moonraker to trigger it again.

## Endpoints

Primary endpoints:

- `GET|POST /server/filaman/spool_id`
- `GET /server/filaman/spool_ids`
- `GET /server/filaman/status`
- `POST /server/filaman/proxy`
- `POST /server/filaman/repush`

Spoolman-compatible endpoints are always registered:

- `GET|POST /server/spoolman/spool_id`
- `GET /server/spoolman/spool_ids`
- `GET /server/spoolman/status`
- `POST /server/spoolman/proxy`
- `POST /server/spoolman/repush`

## Remote methods

- `filaman_set_active_spool`
- `spoolman_set_active_spool` (always enabled alias)

## GCode macro examples

The remote methods above are callable from Klipper, which lets you assign a spool from
GCode instead of the web UI — from a slicer's start GCode, a printer touchscreen button,
or a `SET_ACTIVE_SPOOL ID=42` console command. Add these to `printer.cfg`:

```ini
[gcode_macro SET_ACTIVE_SPOOL]
gcode:
  {% if params.ID %}
    {% set id = params.ID|int %}
    {action_call_remote_method("filaman_set_active_spool", spool_id=id)}
  {% else %}
    {action_respond_info("Parameter 'ID' is required")}
  {% endif %}

[gcode_macro CLEAR_ACTIVE_SPOOL]
gcode:
  {action_call_remote_method("filaman_set_active_spool", spool_id=None)}
```

Both act on the **currently active extruder** only. On a multi-extruder printer you
therefore have to select the toolhead first (`T1`, then `SET_ACTIVE_SPOOL ID=42`), or
address an extruder directly over HTTP, which needs no tool change:

```
POST /server/filaman/spool_id?extruder=extruder1&spool_id=42
```

The macros are entirely optional — assigning spools from the FilaMan card in fluidd uses
the same endpoints.
