# ADS-B Receiver — Claude Context

## What this repo is
Status-screen code for a generic 3.5" SPI TFT (ILI9486, 480×320) on the airplanes.live Raspberry Pi 3B+. See `README.md` for the user-facing overview and screenshot.

| File | Purpose |
|------|---------|
| `tft_display.py` | ADS-B receiver display — reads local readsb JSON, runs on the airplanes.live Pi with pygame 1.9.6 / SDL1 |
| `hello_world.py` | Minimal fb0 sanity check |
| `docs/screenshot.png` | Framebuffer capture used in the README |

(`display.py`, the original overhead tracker for a separate Pi with pygame 2.x / SDL2, lives in another repo.)

## Target Pi (airplanes.live)
- **Host**: airplanes.local (192.168.86.24), SSH user `pi` with key auth: `ssh piproxy` (key `~/.ssh/pi_proxy`, see `~/.ssh/config`). Never store the password in this repo.
- **OS**: Raspbian Bullseye, Linux 6.1.21-v7+, armv7l
- **Location**: Russell Lea, Sydney — lat -33.855130, lon 151.141500
- **Python access**: paramiko with key file `~/.ssh/pi_proxy` (sshpass is not installed)
- **SFTP uploads**: write to local temp file, then upload via paramiko SFTP or scp — never use bash heredocs (single quotes in Python source break them)
- **Remote commands from Windows PowerShell 5.1**: it strips embedded double quotes from native-command arguments, so `ssh piproxy "grep -E \"a|b\""` runs `b` as a command. Put multi-line or quoted commands in a script file and pipe it: `Get-Content -Raw x.sh | ssh piproxy "tr -d '\r\357\273\277' | bash -s"` (strips CRLF and BOM).
- **Passwordless sudo** works for `pi`.

## Pi system configuration (2026-12-14, for silent freezes caused by undervoltage)
- Hardware watchdog: `/etc/systemd/system.conf.d/10-watchdog.conf` → `RuntimeWatchdogSec=15`, `RebootWatchdogSec=2min`
- Persistent journal: `/var/log` is tmpfs on this image, so `/etc/fstab` bind-mounts `/var/lib/journal-persist` over `/var/log/journal`; `/etc/systemd/journald.conf.d/10-persistent.conf` sets `Storage=persistent`, `SystemMaxUse=64M`. `journalctl -b -1` now works after a crash.
- `/boot/config.txt`: `arm_freq=1000`, `dtoverlay=disable-bt`, `dtoverlay=vc4-kms-v3d,nohdmi`; `hciuart` and `bluetooth` services disabled. Wi-Fi is the only network link: never disable it.
- Backups of the original files: `/home/pi/config-backup-20261214-205833/`
- Zero-reception watchdog (2026-12-16): `watchdog/` in this repo, installed as `/usr/local/bin/adsb-watchdog.sh` + `adsb-watchdog.timer` (every 5 min). 06:30-22:30 Sydney only; 20 min of 0 valid messages -> restart readsb, still 0 after 15 min -> reboot; max 1 reboot/2 h, 3/24 h; state and log in `/var/lib/adsb-watchdog/`. Test with `DRY_RUN=1 STATE_DIR=/tmp/x NOW=<epoch> STATS_FILE=<fake> UPTIME_SECONDS=<n>`.
- Still under-volting until the power supply is replaced. Brownouts can drop the RTL-SDR off USB (`error -71`, readsb restarts itself) and drop Wi-Fi for a few minutes.

## Display hardware
- Generic 3.5" SPI TFT (lcdwiki.com/3.5inch_RPi_Display), **ILI9486** controller, XPT2046 touch, 480×320
- Device tree overlay: `dtoverlay=tft35a:rotate=90` in `/boot/config.txt`
  - Overlay file: `/boot/overlays/tft35a.dtbo` (from goodtft/LCD-show repo)
  - DC = GPIO 24, RST = GPIO 25 (active low)
- **Framebuffer**: `/dev/fb0` — fbtft (`fb_ili9486`) takes fb0; `vc4-kms-v3d` uses DRM/KMS so TFT driver claims fb0
- **fbcon**: must unbind before writing to fb0: `echo 0 > /sys/class/vtconsole/vtcon1/bind`
  - Also set in systemd service as `ExecStartPre`

## Rendering approach (do not change without good reason)
```python
os.environ['SDL_VIDEODRIVER'] = 'dummy'   # SDL1/pygame 1.9.6 — NOT 'offscreen' (SDL2 only)
os.environ['SDL_NOMOUSE']     = '1'
```

Font rendering — **antialias must be False**, explicit background color required:
```python
font = pygame.font.Font('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf', 48)
text = font.render('Hello World', False, (255, 255, 255), (0, 0, 0))  # antialias=False
```

Framebuffer flush — transpose + 180° software flip (tft35a:rotate=90 is physically upside-down):
```python
arr    = pygame.surfarray.array3d(screen).transpose(1, 0, 2)
arr    = np.rot90(arr, 2)  # 180° flip to correct orientation
r      = arr[:, :, 0].astype(np.uint16)
g      = arr[:, :, 1].astype(np.uint16)
b      = arr[:, :, 2].astype(np.uint16)
rgb565 = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)
fb.seek(0)
fb.write(rgb565.astype('<u2').tobytes())   # little-endian — critical
fb.flush()
```

Before writing to fb0, unbind fbcon: `echo 0 > /sys/class/vtconsole/vtcon1/bind`

`display.py` uses `SDL_VIDEODRIVER=offscreen` and `/dev/fb1` — different Pi with pygame 2.x / SDL2.

## Data sources (tft_display.py)
| File | Content |
|------|---------|
| `/run/readsb/aircraft.json` | Live aircraft list, updated every ~1s by readsb |
| `/run/readsb/receiver.json` | Receiver lat/lon (auto-loads at startup) |
| `/run/readsb/stats.json` | Message counts, signal/noise, strong signal warnings |

## Screen layout and behaviour (tft_display.py)
- Single page, two columns. Left: HEALTH (temp, CPU, memory, uptime, POWER from `vcgencmd get_throttled`) and RECEIVER. Right: AIRCRAFT summary, NEAREST list (4), FEEDS text (FlightAware via `/run/piaware/status.json`, FR24 via `http://127.0.0.1:8754/monitor.json`, airplanes.live via `systemctl is-active airplanes-feed`). Power and feeds are polled every 10 s.
- Header: green clock with cyan `LT`, plus a filled alert box in the centre: red `SQK 7700` etc. for emergencies, amber `DATA STALE` if `aircraft.json` is older than 15 s, amber `UNDERVOLT`/`THROTTLED` for current power problems.
- Altitudes: feet below 10,000 ft (Australian transition altitude), flight levels above.
- Colours follow Airbus ECAM: black background, white underlined section titles, white labels, green values, cyan units (12 pt), amber caution, red warning, amber `XX` for invalid/stale data, grey lines. Rows are lists of `V()`/`U()` parts drawn by `draw_parts`. Use fully saturated colours only (e.g. `(0,255,0)`): the TN panel has no gamma control (no `fb0/gamma` sysfs) and mixed colours look washed out.
- Right-column value area is ~165 px at 16 pt; keep labels short (FAR/HIGH) and values under that width. Nearest list: 14 pt callsign, distance right-aligned at x=398, altitude at x=474.
- Flush writes only the changed row span to `/dev/fb0` (less SPI traffic).
- Night mode: black screen 23:00 to 06:00 local. Tap toggles the screen; a tap override lasts until the next schedule change.
- Touch: ADS7846, found by name via evdev (event number changes between boots; it is not event2).
- Backlight is hard-wired on. GPIO 24 is the display DC line, never drive it from userspace.
- SDL1 swallows SIGTERM, so the script installs its own SIGTERM handler; without it `systemctl restart` hangs 90 s.

## Systemd service
`/etc/systemd/system/tft-display.service` — `User=root`, `ExecStartPre=/bin/sleep 3`, `Restart=on-failure`

## Deploying changes
1. Edit `tft_display.py` locally in this repo
2. Upload via paramiko SFTP or `scp tft_display.py piproxy:/home/pi/tft_display.py` (run `python3 -m py_compile` on it first)
3. `sudo systemctl restart tft-display.service`
4. Check: `sudo journalctl -u tft-display.service -n 30`

## Taking a screenshot
Copy the framebuffer (`sudo head -c 307200 /dev/fb0 > /tmp/fb.raw`), then on the Pi decode it with numpy: little-endian RGB565, shape (320, 480), `np.rot90(..., 2)` to undo the software flip, and save with `pygame.image.save`. The Windows PC has no numpy, so convert on the Pi and copy the PNG back with scp.
