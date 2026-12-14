---
name: readsb JSON Data Fields
description: Key fields in readsb aircraft.json and stats.json, confirmed on the airplanes.live Pi
type: reference
---

## aircraft.json (`/run/readsb/aircraft.json`)

Each entry in `aircraft[]`:
- `flight` — callsign (may have trailing spaces, use `.strip()`)
- `hex` — ICAO hex address
- `alt_baro` — barometric altitude in feet (int or "ground")
- `lat`, `lon` — position (only present if position known)
- `r_dst` — **distance from receiver in nautical miles, pre-computed by readsb** — no haversine needed
- `r_dir` — bearing from receiver in degrees
- `gs` — ground speed in knots
- `squawk` — squawk code as string (e.g. "7700")
- `emergency` — string: "none", "general", "nordo", "unlawful", etc.
- `rssi` — signal strength dBFS

Emergency detection: `emergency != "none"` OR `squawk in {'7500', '7600', '7700'}`

## stats.json (`/run/readsb/stats.json`)

Under `last1min`:
- `messages_valid` — total valid messages in the last 60s window
- `tracks.all` — aircraft currently tracked
- `local.signal` — average signal level dBFS
- `local.noise` — noise floor dBFS
- `local.strong_signals` — count of signals > -3dBFS (saturation warning)
- `local.samples_processed` — total SDR samples processed

## receiver.json (`/run/readsb/receiver.json`)

- `lat`, `lon` — receiver position (matches CLAUDE.md: -33.855130, 151.141500)
