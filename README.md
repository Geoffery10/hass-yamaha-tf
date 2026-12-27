# Yamaha TF Console for Home Assistant

Local-push Home Assistant integration for Yamaha TF series mixing consoles, speaking
Yamaha RCP directly over TCP. No Companion, no MQTT broker, no cloud.

Written and verified against a **Yamaha TF1 running firmware V4.01**.

## What you get

- One **switch** per input channel (1-16) and stereo input (1-4): channel on/off, or the
  send on/off for the selected bus.
- One **number** slider per channel: fader level in dB, -80 to +10, 0.5 dB steps.
- One **select**: the **mix target**. `Main` drives the channel faders themselves; picking
  `Aux 1`-`Aux 20` drives that channel's send to that bus, exactly like the desk's own mix
  selector. The choice survives a restart.

State is push, not poll: the console emits `NOTIFY` for every change made by any client, so
the entities follow a fader being ridden by hand on the desk within a network round-trip.

## Deliberately not exposed

- Scene store. Never. The desk warns that storing overwrites without confirmation.
- Master, matrix, DCA and mix-bus masters.
- Anything beyond the 16 local input channels and the 4 stereo ins.

Fader levels are raw integers in dB x 100, where `-32768` is -inf. The slider floor of
-80 dB is treated as silence and writes `-32768`, so dragging a strip fully down leaves no
residual audio.

## Verified protocol notes

| Purpose | Command |
|---|---|
| Read | `get MIXER:Current/InCh/Fader/Level <ch> 0` |
| Write | `set MIXER:Current/InCh/Fader/On <ch> 0 0` |
| Bus send | `set MIXER:Current/InCh/ToMix/Level <ch> <bus> -500` |

Replies are `OK <echo>`, or `OKm <echo>` when the value was clamped to the parameter range.
Changes made elsewhere arrive as `NOTIFY set <param> <x> <y> <value> "display"`. Rejections
are `ERROR <command> <reason>`, for example `ERROR get WrongFormat`.

## Install

1. HACS -> three-dot menu -> Custom repositories -> add this repo, category Integration.
2. Download it, then restart Home Assistant.
3. Settings -> Devices & Services -> Add Integration -> Yamaha TF Console.
4. Host: the console's LAN address. Port: 49280.

## Safety

These are live writes against a desk people operate during a live event. Test every change with
someone at the console and confirm by ear, not by what the entity reports. Prefer building
the controls behind a separate dashboard rather than on the main one, and never test for the
first time during a service.

## Live meters

Subscribe via HA WebSocket `yamaha_tf/meters` with `entities` set to a list
of TF number entity IDs. Events are partial maps from entity ID to arrays of
raw level bytes. Inputs use PreHPF (stereo PreEQ), master and FX use PostOn
in L/R order. Full readers also receive `<master entity ID>:aux` with AUX 1–20
PostOn. Do not interpret the values as dB or clip flags. The first viewer starts
each bank at a 100 ms interval, renews every 7 seconds before the console’s
10-second timeout, and the last unsubscribe stops it. No meter
samples go into entity state or Recorder. For a read-only console test run
`python tools/input_meters.py HOST`.
