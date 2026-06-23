# Tuya Colour Bridge

Adds **RGB colour control** to Home Assistant for Tuya **BLE-mesh** bulbs that only
expose on/off, brightness and white-temperature through the cloud — the colour DP is
simply not in their cloud instruction set, so the official HA Tuya integration can
never set colour on them.

This bridge works around that by driving the **Smart Life app's own command channel**
(via Frida) from a headless Android emulator, exposing a tiny local HTTP API that
Home Assistant calls to set colour.

> ⚠️ This is a pragmatic hack, not a clean integration. It depends on an Android
> emulator running the Smart Life app, logged in, instrumented with Frida. It works,
> but it's a moving part. See *Limitations*.

## Why it's needed
- The bulbs are **BLE-mesh sub-devices** behind a Tuya **Bluetooth gateway**.
- Tuya's **cloud OpenAPI** only exposes `switch_led`, `work_mode`, `bright_value_v2`,
  `temp_value_v2` for them — **no colour DP**. Sending colour returns
  `2008 command or value not support`.
- The Smart Life **app** sets colour by publishing raw **DP 11** over its private
  channel, which the gateway relays to the mesh. That DP never appears in the OpenAPI.
- This bridge reuses the app's own `publishDps`, so colour works exactly like tapping
  the colour wheel in the app — but triggered by Home Assistant.

## Colour encoding (DP 11)
`HHHHSSVV` hex — hue `0–360` (2 bytes, big-endian), saturation `0–100`, value `0–100`.
Example `01186464` = hue 280, sat 100, val 100 (purple). Other DPs: `1` = power (bool),
`2` = work_mode (`white`/`colour`).
(Discovered by hooking `publishDps` in the app with Frida and reading the plaintext
DP map while dragging the colour wheel.)

## How it works
```
Home Assistant ──HTTP──> bridge.py ──Frida RPC──> Smart Life app (emulator)
                                                        │ publishDps {"11": "..."}
                                                        ▼
                                          Tuya cloud ──> BLE gateway ──> mesh bulb
```

## Components
| File | Purpose |
|------|---------|
| `agent.js` | Frida agent injected into Smart Life. RPC: `ping`, `color(dev,h,s,v)`, `power(dev,on)`, `raw(dev,dps)`. Calls `ThingHomeSdk.newDeviceInstance(dev).publishDps(...)`. |
| `bridge.py` | Persistent host process. Boots the emulator headless if down, runs `adb root` + starts `frida-server`, launches + attaches the app, serves the HTTP API. Auto-reattaches on detach. |
| `gen_ha.py` | Generates `ha_tuya_color.yaml` from `config.json`. |
| `config.example.json` | Copy to `config.json` and fill in (gitignored). |
| `launchd/com.tuya.colorbridge.plist` | Template launchd agent to keep `bridge.py` running and start it at login. |

## Requirements
- macOS (instructions assume Homebrew + Android command-line tools), or adapt for Linux.
- Android emulator (AVD) with **root adb** (a Google APIs / userdebug image), Android 13/14.
- The Smart Life app installed and **logged in** on the emulator.
- `frida-server` on the emulator **matching your host frida version** (this repo assumes
  16.x; the on-device binary is named `frida-server16` in `/data/local/tmp/`).
- Host: Python with the matching `frida` / `frida-tools`, `adb` on PATH.
- Home Assistant (the bulbs already added via the normal Tuya integration).

## Setup
1. `cp config.example.json config.json` and edit:
   - `token` — a long random secret (also used by HA).
   - `avd` — your emulator name (`emulator -list-avds`).
   - `emulator_bin` — path to the `emulator` binary.
   - `bulbs` — one entry per bulb: its Tuya `device` id, a `name`, and the existing
     HA `ha_entity` (the cloud light entity).
   - `bridge_url` — how HA reaches this host (in Docker, `host.docker.internal:<port>`).
2. Push `frida-server` to the emulator as `/data/local/tmp/frida-server16` (chmod 755).
3. Generate the HA package: `python3 gen_ha.py`.
4. Install it in HA: enable packages (`homeassistant: packages: !include_dir_named packages`)
   and copy `ha_tuya_color.yaml` to `<config>/packages/tuya_color.yaml`, then restart HA.
5. Run the bridge: `python3 bridge.py` (or install the launchd agent below).
6. Test: `curl -s localhost:<port>/ping` then a `/color` POST (see below).

## HTTP API (token in `X-Token` header)
```
GET  /ping
POST /color  {"device":"<id>","h":120,"s":100,"v":100}
POST /power  {"device":"<id>","on":true}
POST /raw    {"device":"<id>","dps":"{\"11\":\"00786464\"}"}
```

## Home Assistant
- Creates a colour template light per bulb: `light.<name>_color`. Power/brightness
  delegate to the original Tuya cloud entity; **colour** goes through the bridge — so
  on/off and brightness still work even if the bridge/emulator is down.
- Google Home: hide the original Tuya lights (`expose: false`) and expose the colour
  entities under the clean names, then "sync my devices".

## Auto-start (launchd, macOS)
Edit `launchd/com.tuya.colorbridge.plist` (paths + your Python), then:
```bash
cp launchd/com.tuya.colorbridge.plist ~/Library/LaunchAgents/
launchctl load -w ~/Library/LaunchAgents/com.tuya.colorbridge.plist
launchctl kickstart -k gui/$(id -u)/com.tuya.colorbridge   # restart after edits
```

## Viewing the headless emulator
It runs with `-no-window` (no dock icon). To see/tap it (e.g. to re-login):
```bash
scrcpy                                   # mirror it (brew install scrcpy)
adb emu kill && emulator -avd <name>     # or relaunch with a window
```

## Limitations
- ~1–2s latency per colour change (emulator → Tuya cloud → gateway → mesh).
- Current colour isn't read back (the cloud doesn't report it); the picker still sets it.
- Only **one** `frida-server` may run on the emulator (two cause attach timeouts).
- Launch the app with `am start -n <pkg>/com.smart.ThingSplashActivity`, not `monkey`.
- On a cold boot adb may come up non-root; the bridge runs `adb root` before frida.
- If your region needs a VPN/exit-node to reach the Tuya cloud, that must be up too.
- A fully-local alternative (decode the BLE mesh key, broadcast colour from an ESP32)
  removes the emulator/app dependency but is a much larger reverse-engineering project.
