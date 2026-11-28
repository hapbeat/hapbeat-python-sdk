# Hapbeat Python SDK — context for AI coding agents

Single self-contained reference so an AI coding agent can use this SDK correctly
from one file. Import name: `hapbeat`. Distribution name: `hapbeat-python-sdk`.

- last-verified-against: 0.1.0
- Source of truth is the code: public API in `src/hapbeat/__init__.py` + method
  signatures, the wire format in `src/hapbeat/protocol.py`, CLI flags in
  `src/hapbeat/cli.py`. If this file disagrees with the code, the code wins.
- Canonical docs: https://devtools.hapbeat.com/docs/sdk-integration/python-sdk/

## What it is

A thin SDK to drive Hapbeat haptic devices over Wi-Fi UDP. For research
(PsychoPy / Jupyter / ROS), media art, and prototyping. No cloud; works on the
LAN. Core has zero runtime dependencies (stdlib socket only); the OSC bridge is
an optional extra.

## Core model: fire vs editing, linked by event id

- **Fire side** (your code): *when/where* to play — `play` / `stop` / etc.
- **Editing side** (the kit + haptic file): *what/how* — clip_gain, loop,
  command-vs-clip, which WAV, target.
- They are linked only by **event id**. Keep clip gains/targets out of firing
  code; put them in the kit (Studio-authored) and the haptic file.

Two layers on the editing side:
- **kit manifest** (`<kit>-manifest.json`, schema 2.0.0): Studio-generated kit
  content — `clip_gain`, `loop`, `clip`, and which bucket (command vs clip). No
  targeting.
- **haptic file** (`haptics.json`): an app-authored overlay that references a
  kit and adds per-event `target` and a `gain` multiplier.

Strength: the value sent is `clamp(clip_gain × app_gain, 0, 1)`. `clip_gain`
(0..1, default 1) is the material strength from the kit manifest
(`parameters.clip_gain`); `app_gain` is the haptic file's per-event `gain`
times the `gain` passed to `play`. No factor is capped at 1 (a `gain` of 2 on a
`clip_gain` of 0.5 sends 1.0); only the product is. A product that is NaN or infinite sends 0. The call's `gain`
multiplies `clip_gain`, it never replaces it. Without a kit, `clip_gain` is 1.

## Install

```bash
pip install hapbeat-python-sdk          # library + CLI
pip install "hapbeat-python-sdk[osc]"   # + OSC bridge (needs python-osc)
pipx install hapbeat-python-sdk         # CLI/launchpad only, isolated
```
`pipx` exposes the `hapbeat` CLI but does NOT make `import hapbeat` available to
your scripts — for code, use a venv `pip install`.

## Quick start

```python
import hapbeat

with hapbeat.connect(app_name="MyApp") as hb:   # context manager closes cleanly
    hb.play("sample-kit.sine_100hz", gain=0.5)             # app gain (x clip_gain); omit = 1, as authored
    hb.play("sample-kit.sine_100hz", pan=0.8)              # pan -1..+1 (left..right); command or clip
```

## Communication model

- Wi-Fi UDP; no ACK ("late is worse than dropped"). Devices self-filter by
  target, so the SDK's routing can never make the wrong device fire.
- PLAY / STOP / STOP_ALL are **unicast** to devices that answered a recent
  PING; broadcast is the command fallback while none is known. Clip streams
  require an exact PONG-reported endpoint and remain Deferred otherwise;
  STREAM_BEGIN / DATA / END are never broadcast. The stream lease is requested
  by a unicast 16-byte PING only to devices being streamed to (kept 15 s after
  the last stream); the discovery PING is 8 bytes.
  APs delay broadcast frames up to one DTIM beacon (100–300 ms) whenever any
  client on the AP is power-saving. `connect(unicast=False)` forces broadcast
  (better when many devices must fire in lockstep); `device_ttl` sets how long
  a device stays a destination after its last PONG.
- PING / CONNECT_STATUS stay broadcast (discovery). The keep-alive PING is what
  keeps unicast alive — devices reply PONG only to a PING.
- `connect()` binds an **ephemeral** local receive port by default
  (`bind_port=0`) so it coexists with hapbeat-helper / Hapbeat Studio (which own
  UDP 7700). Pass `bind_port=7700` only to receive the device's unsolicited
  broadcasts (a daemon's job).
- A keep-alive (when `app_name` is set) shows the app name on the device OLED.
- The device command port is UDP 7700; device config is TCP 7701 (helper's job).

## command vs clip (same `play(id)`, branches on the manifest)

| manifest bucket | mode | what happens | pre-deploy |
|---|---|---|---|
| `events` | command | SDK sends PLAY; the device plays its installed clip | yes (flash kit in Studio) |
| `stream_events` | clip | SDK reads the WAV from `<kit>/stream-clips/` and streams it over UDP | no |

- Branch is decided by the bound EventMap. No EventMap => everything is command.
- An id in both buckets (Studio "BOTH") => clip wins.
- Rule of thumb: prototype with clip, ship with command.

## EventMap / haptic file

```python
em = hapbeat.EventMap.from_file("haptics.json")   # overlay (kit + per-event target/gain) — recommended
em = hapbeat.EventMap.from_kit("kits/my-kit")     # kit only (clip_gain/clip; no targeting)
em = hapbeat.EventMap.from_manifest(path_or_dict) # a single manifest
em = hapbeat.EventMap.from_dict({"sample-kit.sine_100hz": 0.5})  # per-event gains by hand (command only)
```

`haptics.json`:
```json
{
  "kit": "kits/my-kit",
  "events": {
    "sample-kit.sine_100hz": { "target": "player_1/chest", "gain": 0.8 },
    "rain.loop":  { "target": "*/back" }
  }
}
```
`kit` is resolved relative to the haptic file. Per-event keys: `target`, `gain`
(the app-side multiplier; multiplied with the manifest `clip_gain`, never
written over it), `loop`, `note`.

`EventDef` fields: `event_id`, `clip_gain` (manifest), `gain` (haptic file), `loop`, `device_wiper`, `streaming`,
`clip`, `target`, `note`, `mode` (`"clip"`|`"command"`).

## Project layout (recommended)

```
my-app/
  app.py                         # your code: play(id) only
  haptics.json                   # the haptic file (target/gain over a kit)
  kits/my-kit/
    my-kit-manifest.json         # Studio-generated kit content
    install-clips/               # command clips (flashed to the device via Studio)
    stream-clips/*.wav           # clip-mode WAVs the SDK streams
```
```python
hb = hapbeat.connect(app_name="MyApp", haptics="haptics.json")
hb.play("sample-kit.sine_100hz")     # target/strength come from the haptic file
```

## Target syntax (device-addressing)

Device addresses are always `player_<N>/<position>/group_<M>` (defaults
`player_1` / `group_1`). Matching is **positional** — segment *i* vs segment
*i*, `*` covers one **whole** segment, a short target front-matches:

- `""` — every device
- `player_1` — every device of player 1 · `player_1/pos_neck` — exactly that one
- `*/pos_neck` — that position on every player
- `*/*/group_2` — group 2. **`group_2` alone never matches** (it is compared
  against the player slot).
- `player_1/*` — any position. **`pos_*` is not a wildcard** (compared literally).

Resolution order at play time: call-site `target=` > the event's `target` (haptic
file) > the connection `default_target`. `protocol.address_matches(target,
address)` is the same check the device runs.

## Public API cheat-sheet

`hapbeat.connect(*, port=7700, broadcast_addr="255.255.255.255", app_name="",
device_name="", group=0, default_target="", event_map=None, keepalive=True,
bind_port=0, kit=None, haptics=None, clip_base=None, stream_send_ahead=0.15,
unicast=True, device_ttl=None) -> Hapbeat`

`Hapbeat`:
- `play(event_id, gain=1.0, *, target=None, target_time_us=0, pan=0, playback_rate=1.0) -> bool | StreamPlayback` — `gain` is the app gain (0 or more); `playback_rate` applies to clip events only
- `stop(event_id, *, target=None) -> bool`
- `stop_all(*, target=None) -> bool`
- `ping() -> bool`
- `connect_status(*, connected=True) -> bool`
- `play_clip(event_id, gain=1.0, *, target=None, pan=0, loop=None, playback_rate=1.0) -> StreamPlayback | False`
- `play_clip_file(path, gain=1.0, *, target=None, pan=0, loop=False, playback_rate=1.0) -> StreamPlayback | False`
- `stream_pcm(pcm: bytes, *, sample_rate=16000, channels=1, gain=1.0, pan=0, loop=False, target=None, playback_rate=1.0) -> StreamPlayback`
- `preload_clips()`
- `discover(timeout=1.0) -> list[Device]`, `devices` (property)
- `open()` / `close()` / context manager
`Device`: `ip`, `name`, `address`, `firmware_version`, `last_seen`.

## CLI

`hapbeat scan | play <id> [--gain] | stop <id> | stop-all | ping | osc-bridge | launchpad`
- common: `--port` (UDP, default 7700), `--target`
- `osc-bridge [--listen 7702] [--haptics FILE | --kit DIR]`
- `launchpad [--host 127.0.0.1] [--http-port 7100] [--no-open]`

## OSC bridge

Relays `/hapbeat/*` from any OSC tool (e.g. TouchOSC on a phone) to devices.
Addresses: `/hapbeat/play <id> [target] [target_time_us] [gain] [pan]`,
`/hapbeat/stop <id> [target]`, `/hapbeat/stop-all [target]`, `/hapbeat/ping`.
With `--haptics`, OSC events route command/clip and pick up per-event targets, so
a sender only needs the event id. The bridge listen port (default 7702) is what
the phone targets — not the device's UDP 7700.

## clip streaming model

- PCM16 sources are normalized to **16 kHz stereo**. Multiple sources may run
  concurrently; matching sources are mixed into one wire session per endpoint.
- `StreamPlayback` owns source-local status / deferred reason / gain / pan /
  playback_rate / loop / idempotent stop. `playback_rate` (0.25..4, default 1,
  clamped) resamples the source: frequency and length change together (2 =
  twice the frequency, half the length). The mixer reads at a fractional
  position with linear interpolation; at 1 the output is bit-identical to a
  plain copy. A change applies from the next mix block without a position
  jump. It never applies to a command event (the device plays its installed
  clip). Its `gain` is the call's gain (0 or more, no upper
  limit); the clip's `clip_gain` and the haptic file's `event_gain` are fixed,
  so a later `playback.gain = x` keeps them: the source PCM is scaled by
  `clamp(clip_gain × event_gain × gain, 0, 1)` (a NaN / infinite product is 0). Stopping one source does not stop siblings.
- Unknown targets are `Deferred(NoResolvedEndpoint)` until discovery resolves
  them. No STREAM packet uses broadcast.
- Other `deferred_reason` values: `UNKNOWN_CLASS` (device has not answered the
  lease request yet), `LEASE_UNAVAILABLE` (lease being renewed),
  `SUPERSEDED` (another app streamed to that device later). Highest wins:
  Superseded > LeaseUnavailable > UnknownClass > NoResolvedEndpoint.
- `hb.stream_endpoints()` → `StreamEndpointInfo(address, ip, stream_class,
  lease_state)`; `add_stream_endpoint_listener(cb)` is called on changes.
  `Device.stream_class` is `EndpointClass.GEN1 / GEN2 / UNKNOWN`; `Device.caps`
  is the device's `DeviceCaps` (None until answered, `DeviceCaps.NONE` for
  firmware without capability reports).
- A superseded device is handed back automatically (`lease_reissued`) once the
  other app stops. `hb.reacquire_stream_ownership()` takes it back at once —
  call it only on an explicit user request, never in a loop.

## Best practices

- Put clip_gain in the kit/EventMap and target in the haptic file; keep them out
  of firing code so play(id) stays a one-liner.
- Set `app_name` so the device OLED shows who is connected.
- Use the context manager (or call `close()`); it tells the device the app left.
- `preload_clips()` to avoid first-play file-read latency for clip events.

## Pitfalls / FAQ

- `pipx install` gives the CLI but not `import hapbeat` — use a venv for code.
- Nothing buzzes but `hapbeat scan` finds the device => the event id is not in the
  deployed kit (the #1 cause), or `target` does not match your device (try `""`).
- command events need the kit flashed to the device in Studio (the SDK never reads
  `install-clips/`); clip events work with no deploy.
- `gain` is the app gain, a multiplier on the kit's `clip_gain` (not an absolute
  value); only the product `clip_gain × gain` is capped at 1.
- Multi-homed PC: broadcast may exit the wrong NIC; ensure the Hapbeat LAN's NIC
  has the route.
- An id in both `events` and `stream_events` => clip wins.

## Not implemented

Live push/microphone capture and mDNS discovery are not built. Finite/looping
PCM sources, realtime gain/pan, endpoint mixing, and multi-target streaming are
implemented. Discovery is broadcast PING/PONG only.

## Examples to copy from

`examples/` are single-file/folder templates. Start with `minimal.py`, then
`clip_project/` (project layout + command/clip), then `osc_remote/` (haptic file
+ OSC). See `examples/README.md`.

## More detail

When this single file is not enough, an agent can fetch:

- **Complete reference in one text file (recommended next step):** https://devtools.hapbeat.com/_llms-txt/python-sdk.txt
- **Concepts** (shared by every SDK): event id <-> kit https://devtools.hapbeat.com/docs/concepts/event-id-and-kit/ - command vs clip https://devtools.hapbeat.com/docs/concepts/fire-vs-clip/ - targeting https://devtools.hapbeat.com/docs/concepts/group-player-addressing/
- Human docs: https://devtools.hapbeat.com/docs/sdk-integration/python-sdk/ - Portal: https://devtools.hapbeat.com/
