# ADS-B receiver

A home ADS-B receiver on a Raspberry Pi 3B+ in Sydney, feeding FlightAware, Flightradar24 and airplanes.live, with a 3.5" status screen styled after the Airbus ECAM.

![The 3.5" status screen](docs/screenshot.png)

## Hardware

- Raspberry Pi 3B+ (hostname `airplanes`, reachable as `airplanes.local`)
- Nooelec NESDR SMArt v5 (RTL2832U + R820T) on USB
- Generic 3.5" SPI TFT, 480×320 ([lcdwiki](http://www.lcdwiki.com/3.5inch_RPi_Display)): ILI9486 display controller, ADS7846/XPT2046 resistive touch
- Power: needs a proper 5 V 2.5 A or 3 A supply. With a weak supply the Pi logs constant undervoltage, the SDR drops off USB and Wi-Fi can go down (see [Power and reliability](#power-and-reliability)).

## Software on the Pi

The Pi runs the [airplanes.live](https://airplanes.live) image (Raspbian Bullseye, kernel 6.1, armv7l):

| Service | What it does |
|---|---|
| `readsb` | Decodes ADS-B from the SDR; writes `/run/readsb/*.json` |
| `tar1090` | Web map at `http://airplanes.local/tar1090/` |
| `piaware` | Feeds FlightAware |
| `fr24feed` | Feeds Flightradar24; status page on port 8754 |
| `airplanes-feed`, `airplanes-mlat` | Feed airplanes.live |
| `tft-display` | Runs `tft_display.py` on the 3.5" screen (this repo) |

## The status screen (`tft_display.py`)

One page, refreshed every 2 seconds:

- **HEALTH**: CPU temperature, CPU load, memory, uptime and **POWER** (decoded from `vcgencmd get_throttled`: NORM, UNDERVOLT, THROTTLED, UV EARLIER, TEMP CAP).
- **RECEIVER**: valid messages per minute, signal and noise in dBFS, strong signals and new tracks per minute.
- **AIRCRAFT**: aircraft tracked and with positions, furthest, highest and any emergency squawk (7500/7600/7700).
- **NEAREST**: the four closest aircraft with distance and altitude.
- **FEEDS**: FlightAware, FR24 and airplanes.live, green when connected and amber when down.
- **Header**: local clock, and an alert box for an emergency squawk (red), stale data or undervoltage (amber).

Colour coding follows the Airbus ECAM convention: white underlined section titles, white labels, green values, cyan units, amber cautions, red warnings, and amber `XX` for missing or stale data. Colours are fully saturated because this TN panel has no gamma control and washes out mixed colours.

Altitudes show in feet below 10,000 ft (the Australian transition altitude) and as flight levels above it.

**Night mode**: the screen goes black from 23:00 to 06:00. Tap the screen to toggle it on or off at any time; a tap overrides the schedule until the next switch-over.

### Deploying

```sh
scp tft_display.py piproxy:/tmp/tft_display.py
ssh piproxy "python3 -m py_compile /tmp/tft_display.py && cp /tmp/tft_display.py /home/pi/tft_display.py && sudo systemctl restart tft-display"
ssh piproxy "journalctl -u tft-display -n 20 --no-pager"
```

`piproxy` is an SSH alias for `pi@airplanes.local` with a key (see `~/.ssh/config`).

## Power and reliability

The Pi used to freeze silently. Diagnosis on 2026-12-14: constant undervoltage (`get_throttled=0x50005`/`0xd0005`), the CPU throttled to 600 MHz, and the SDR and Wi-Fi dropping out during brownouts. A better power supply is the real fix. Until then, these settings are in place:

| Change | Where |
|---|---|
| Hardware watchdog: reboots a frozen Pi within 15 s | `/etc/systemd/system.conf.d/10-watchdog.conf` (`RuntimeWatchdogSec=15`) |
| Logs kept across reboots (64 MB cap) | `/var/lib/journal-persist` bind-mounted over `/var/log/journal` in `/etc/fstab`, plus `/etc/systemd/journald.conf.d/10-persistent.conf` |
| CPU capped at 1.0 GHz | `arm_freq=1000` in `/boot/config.txt` |
| Bluetooth off | `dtoverlay=disable-bt`, `hciuart` and `bluetooth` services disabled |
| HDMI off | `dtoverlay=vc4-kms-v3d,nohdmi` |

Wi-Fi stays on because it is the Pi's only network link. Backups of the original config files are in `/home/pi/config-backup-20261214-205833/`.

To check after a crash:

```sh
ssh piproxy "journalctl --list-boots; journalctl -b -1 -n 50 --no-pager; vcgencmd get_throttled"
```

### Zero-reception watchdog (`watchdog/`)

Sometimes the receiver hears nothing at all (antenna, SDR or readsb stuck) while the Pi itself stays up, so the hardware watchdog never fires. `adsb-watchdog.timer` runs `adsb-watchdog.sh` every 5 minutes:

- Only between 06:30 and 22:30 Sydney time. During the 23:00 to 06:00 curfew zero traffic is normal, so it does nothing.
- "Zero" means `last5min.messages_valid` in `/run/readsb/stats.json` is 0, or `stats.json` is missing or more than 3 minutes old.
- After 20 minutes of zero it restarts `readsb`. If reception is still zero 15 minutes later, it reboots the Pi.
- Safeguards: nothing in the first 20 minutes after boot, at most one watchdog reboot per 2 hours and 3 per 24 hours, and every step is logged.

Install or update: copy the `watchdog/` folder to the Pi and run `sudo ./install.sh`. Settings (window, thresholds, caps, `DRY_RUN=1`) can be overridden in `/etc/default/adsb-watchdog`. Check what it did:

```sh
ssh piproxy "sudo cat /var/lib/adsb-watchdog/watchdog.log; journalctl -t adsb-watchdog -n 20 --no-pager"
```

## Repo contents

| Path | Purpose |
|---|---|
| `tft_display.py` | The status screen |
| `watchdog/` | Zero-reception watchdog: script, systemd service and timer, installer |
| `hello_world.py` | Minimal framebuffer sanity check for the TFT |
| `CLAUDE.md` | Detailed technical notes (rendering quirks, layout rules, Pi setup) |
| `memory/` | Working notes from earlier sessions |
| `docs/screenshot.png` | Screen capture from the framebuffer |
