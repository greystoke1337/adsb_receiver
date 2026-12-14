import os, sys, time, json, signal, threading, subprocess, urllib.request
import pygame
import numpy as np

try:
    import evdev
    _EVDEV_AVAILABLE = True
except ImportError:
    _EVDEV_AVAILABLE = False

os.environ['SDL_VIDEODRIVER'] = 'dummy'
os.environ['SDL_NOMOUSE']     = '1'

# ── Settings ─────────────────────────────────────────────────────────────────
REFRESH_S      = 2      # redraw interval
SLOW_REFRESH_S = 10     # power / feeder status poll interval
STALE_S        = 15     # aircraft.json older than this = data stale
NIGHT_START    = 23     # screen goes black at this hour (local time)
NIGHT_END      = 6      # ...and comes back at this hour
NEAREST_N      = 4      # rows in the nearest-aircraft list
TOUCH_NAME     = 'ADS7846'

# ── Colours ──────────────────────────────────────────────────────────────────
BG       = (  4,   8,  20)
HDR_BG   = (  0,  25,  70)
WHITE    = (200, 220, 255)
CYAN     = (  0, 185, 255)
LABEL    = (110, 160, 225)   # brighter than the old BLUE label colour
BLUE_DIM = ( 18,  45, 100)
GREEN    = ( 40, 200,  90)
AMBER    = (255, 160,   0)
RED      = (230,  50,  50)
BLACK    = (  0,   0,   0)

FONT_PATH = '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf'

# ── CPU% state ────────────────────────────────────────────────────────────────
_prev_cpu_idle  = None
_prev_cpu_total = None

# ── Data readers ──────────────────────────────────────────────────────────────

def read_cpu_temp():
    with open('/sys/class/thermal/thermal_zone0/temp') as f:
        return int(f.read().strip()) / 1000.0


def read_cpu_pct():
    global _prev_cpu_idle, _prev_cpu_total
    with open('/proc/stat') as f:
        fields = list(map(int, f.readline().split()[1:]))
    idle  = fields[3]
    total = sum(fields)
    if _prev_cpu_total is None:
        _prev_cpu_idle, _prev_cpu_total = idle, total
        return 0.0
    d_idle  = idle  - _prev_cpu_idle
    d_total = total - _prev_cpu_total
    _prev_cpu_idle, _prev_cpu_total = idle, total
    if d_total == 0:
        return 0.0
    return max(0.0, min(100.0, (1.0 - d_idle / d_total) * 100.0))


def read_memory():
    info = {}
    with open('/proc/meminfo') as f:
        for line in f:
            k, v = line.split(':', 1)
            info[k.strip()] = int(v.split()[0])
    total_mb = info['MemTotal'] // 1024
    used_mb  = (info['MemTotal'] - info['MemAvailable']) // 1024
    pct      = used_mb * 100 // total_mb if total_mb else 0
    return used_mb, total_mb, pct


def read_uptime():
    with open('/proc/uptime') as f:
        secs = float(f.read().split()[0])
    days  = int(secs // 86400)
    hours = int((secs % 86400) // 3600)
    mins  = int((secs % 3600) // 60)
    return days, hours, mins


def read_power():
    """Decode `vcgencmd get_throttled` -> (text, colour)."""
    try:
        out = subprocess.run(['vcgencmd', 'get_throttled'], capture_output=True,
                             text=True, timeout=3).stdout
        bits = int(out.strip().split('=')[1], 16)
    except Exception:
        return 'UNKNOWN', LABEL
    if bits & 0x1:
        return 'UNDERVOLT', RED          # max ~120 px: value column is 130 px wide
    if bits & 0x4:
        return 'THROTTLED', RED
    if bits & 0x10000:
        return 'UV EARLIER', AMBER
    if bits & 0x8:
        return 'TEMP CAP', AMBER
    return 'OK', CYAN


def read_feeds():
    """Returns [(label, ok_bool_or_None)] for FlightAware, FR24, airplanes.live."""
    feeds = []
    try:
        with open('/run/piaware/status.json') as f:
            s = json.load(f)
        feeds.append(('FA', s.get('adept', {}).get('status') == 'green'))
    except Exception:
        feeds.append(('FA', None))
    try:
        with urllib.request.urlopen('http://127.0.0.1:8754/monitor.json', timeout=2) as r:
            m = json.load(r)
        feeds.append(('FR24', m.get('feed_status') == 'connected'))
    except Exception:
        feeds.append(('FR24', None))
    try:
        r = subprocess.run(['systemctl', 'is-active', 'airplanes-feed'],
                           capture_output=True, text=True, timeout=3)
        feeds.append(('APL', r.stdout.strip() == 'active'))
    except Exception:
        feeds.append(('APL', None))
    return feeds


def read_telemetry():
    try:
        with open('/run/readsb/stats.json') as f:
            s = json.load(f)
        lm  = s.get('last1min', {})
        loc = lm.get('local', {})
        return {
            'msgs_min': lm.get('messages_valid', 0),
            'signal':   loc.get('signal', 0.0),
            'noise':    loc.get('noise', 0.0),
            'strong':   loc.get('strong_signals', 0),
            'tracks':   lm.get('tracks', {}).get('all', 0),
        }
    except Exception:
        return {'msgs_min': 0, 'signal': 0.0, 'noise': 0.0, 'strong': 0, 'tracks': 0}


def read_aircraft():
    try:
        with open('/run/readsb/aircraft.json') as f:
            data = json.load(f)
        age      = time.time() - float(data.get('now', 0))
        aircraft = data.get('aircraft', [])
        with_pos = [a for a in aircraft if 'lat' in a and 'lon' in a and 'r_dst' in a]

        furthest = max(with_pos, key=lambda a: a.get('r_dst', 0), default=None)
        nearest  = sorted(with_pos, key=lambda a: a.get('r_dst', 0))[:NEAREST_N]

        with_alt = [a for a in aircraft if isinstance(a.get('alt_baro'), (int, float))]
        highest  = max(with_alt, key=lambda a: a.get('alt_baro', 0), default=None)

        EMRG_SQUAWKS = {'7500', '7600', '7700'}
        emergencies = [
            a for a in aircraft
            if a.get('emergency', 'none') not in ('none', '', None)
            or str(a.get('squawk', '')) in EMRG_SQUAWKS
        ]

        return {
            'age':         age,
            'total':       len(aircraft),
            'with_pos':    len(with_pos),
            'furthest':    furthest,
            'highest':     highest,
            'nearest':     nearest,
            'emergencies': emergencies,
        }
    except Exception:
        return {
            'age': float('inf'), 'total': 0, 'with_pos': 0,
            'furthest': None, 'highest': None, 'nearest': [],
            'emergencies': [],
        }


# ── Formatting ────────────────────────────────────────────────────────────────

def callsign(ac):
    if not ac:
        return '—'
    return (ac.get('flight') or '').strip() or ac.get('hex', '?')


def fmt_alt(alt):
    """Feet below the 10,000 ft transition altitude (Australia), flight level above."""
    if alt == 'ground':
        return 'GND'
    if not isinstance(alt, (int, float)):
        return '—'
    if alt < 10000:
        return f'{int(alt):,}ft'
    return f'FL{int(alt) // 100:03d}'


# ── Drawing helpers ───────────────────────────────────────────────────────────

def text(surface, font, s, colour, pos, bg=BG):
    surface.blit(font.render(s, False, colour, bg), pos)


def draw_header(surface, fonts, stale, power_txt, power_col):
    alert = power_col == RED
    bg    = (90, 10, 10) if alert else HDR_BG
    pygame.draw.rect(surface, bg, (0, 0, 480, 36))
    text(surface, fonts['hdr'], 'ADS-B RECEIVER', WHITE, (14, 7), bg)

    # Centre badge: worst current problem
    if stale:
        badge, bcol = 'DATA STALE', RED if not alert else WHITE
    elif alert:
        badge, bcol = power_txt, AMBER
    else:
        badge, bcol = None, None
    if badge:
        b = fonts['lbl'].render(badge, False, bcol, bg)
        surface.blit(b, (300 - b.get_width() // 2, 11))

    # Live dot + clock on the right
    clock = fonts['hdr'].render(time.strftime('%H:%M'), False, WHITE, bg)
    surface.blit(clock, (466 - clock.get_width(), 7))
    pygame.draw.circle(surface, RED if stale else GREEN,
                       (466 - clock.get_width() - 14, 18), 6)
    pygame.draw.line(surface, CYAN, (0, 36), (480, 36), 1)


def draw_sec(surface, fonts, x, y, s):
    text(surface, fonts['sec'], s, LABEL, (x, y))


def draw_row(surface, fonts, lx, vx, y, label, value, vc=CYAN):
    text(surface, fonts['lbl'], label, LABEL, (lx, y + 2))
    text(surface, fonts['val'], value, vc, (vx, y))


# ── Layout constants ──────────────────────────────────────────────────────────
L_LBL, L_VAL = 10, 112   # left col: label x, value x
R_LBL, R_VAL = 252, 312  # right col: label x, value x (short labels leave ~165 px)
DIV_X        = 244       # vertical divider x


# ── Dashboard ─────────────────────────────────────────────────────────────────

def draw_dashboard(surface, fonts, slow):
    temp              = read_cpu_temp()
    cpu_pct           = read_cpu_pct()
    used_mb, total_mb, mem_pct = read_memory()
    days, hours, mins = read_uptime()
    t                 = read_telemetry()
    ac                = read_aircraft()
    power_txt, power_col = slow['power']
    stale             = ac['age'] > STALE_S

    temp_col = RED   if temp    >= 75 else AMBER if temp    >= 60 else CYAN
    cpu_col  = RED   if cpu_pct >= 80 else AMBER if cpu_pct >= 60 else CYAN
    mem_col  = RED   if mem_pct >= 85 else AMBER if mem_pct >= 70 else CYAN
    sig_col  = AMBER if t['signal'] > -10 else CYAN

    uptime_str = f'{days}d {hours}h {mins}m' if days else f'{hours}h {mins}m'

    draw_header(surface, fonts, stale, power_txt, power_col)
    pygame.draw.line(surface, BLUE_DIM, (DIV_X, 42), (DIV_X, 312), 1)

    # ── LEFT: HEALTH ─────────────────────────────────────────────────────────
    draw_sec(surface, fonts, L_LBL, 42, 'HEALTH')
    draw_row(surface, fonts, L_LBL, L_VAL,  60, 'TEMP',   f'{temp:.1f}°C',       temp_col)
    draw_row(surface, fonts, L_LBL, L_VAL,  80, 'CPU',    f'{cpu_pct:.0f}%',          cpu_col)
    draw_row(surface, fonts, L_LBL, L_VAL, 100, 'MEMORY', f'{used_mb}/{total_mb} MB', mem_col)
    draw_row(surface, fonts, L_LBL, L_VAL, 120, 'UPTIME', uptime_str)
    draw_row(surface, fonts, L_LBL, L_VAL, 140, 'POWER',  power_txt, power_col)

    pygame.draw.line(surface, BLUE_DIM, (L_LBL, 164), (DIV_X - 8, 164), 1)

    # ── LEFT: RECEIVER ───────────────────────────────────────────────────────
    draw_sec(surface, fonts, L_LBL, 170, 'RECEIVER')
    draw_row(surface, fonts, L_LBL, L_VAL, 188, 'MSGS/MIN', f"{t['msgs_min']:,}",
             RED if stale else CYAN)
    draw_row(surface, fonts, L_LBL, L_VAL, 208, 'SIGNAL',   f"{t['signal']:.1f} dBFS", sig_col)
    draw_row(surface, fonts, L_LBL, L_VAL, 228, 'NOISE',    f"{t['noise']:.1f} dBFS")
    draw_row(surface, fonts, L_LBL, L_VAL, 248, 'STRONG',   f"{t['strong']} signals",
             RED if t['strong'] > 0 else CYAN)
    draw_row(surface, fonts, L_LBL, L_VAL, 268, 'NEW/MIN',  f"{t['tracks']} tracks")

    # ── RIGHT: AIRCRAFT ──────────────────────────────────────────────────────
    draw_sec(surface, fonts, R_LBL, 42, 'AIRCRAFT')
    draw_row(surface, fonts, R_LBL, R_VAL, 60, 'TOTAL',
             f"{ac['total']}  ({ac['with_pos']} pos)")

    a = ac['furthest']
    draw_row(surface, fonts, R_LBL, R_VAL, 80, 'FAR',
             f"{callsign(a)[:7]} {a['r_dst']:.1f}nm" if a else '—')

    a = ac['highest']
    draw_row(surface, fonts, R_LBL, R_VAL, 100, 'HIGH',
             f"{callsign(a)[:7]} {fmt_alt(a['alt_baro'])}" if a else '—')

    if ac['emergencies']:
        e = ac['emergencies'][0]
        draw_row(surface, fonts, R_LBL, R_VAL, 120, 'EMRG',
                 f"{callsign(e)[:7]} {e.get('squawk', '')}!", RED)
    else:
        draw_row(surface, fonts, R_LBL, R_VAL, 120, 'EMRG', '—')

    # ── RIGHT: NEAREST list ──────────────────────────────────────────────────
    pygame.draw.line(surface, BLUE_DIM, (R_LBL, 144), (472, 144), 1)
    draw_sec(surface, fonts, R_LBL, 150, 'NEAREST')
    y = 168
    if not ac['nearest']:
        text(surface, fonts['val'], '—', CYAN, (R_LBL, y))
    for a in ac['nearest']:
        text(surface, fonts['val'], callsign(a)[:8],            CYAN,  (R_LBL, y))
        text(surface, fonts['lbl'], f"{a['r_dst']:.1f}nm",      WHITE, (R_LBL + 100, y + 2))
        text(surface, fonts['lbl'], fmt_alt(a.get('alt_baro')), WHITE, (R_LBL + 160, y + 2))
        y += 20

    # ── RIGHT: FEEDS ─────────────────────────────────────────────────────────
    pygame.draw.line(surface, BLUE_DIM, (R_LBL, 256), (472, 256), 1)
    draw_sec(surface, fonts, R_LBL, 262, 'FEEDS')
    x = R_LBL
    for label, ok in slow['feeds']:
        col = GREEN if ok else (RED if ok is False else LABEL)
        pygame.draw.circle(surface, col, (x + 6, 292), 6)
        lab = fonts['lbl'].render(label, False, WHITE, BG)
        surface.blit(lab, (x + 16, 284))
        x += 16 + lab.get_width() + 18

    print(f"HEALTH temp={temp:.1f} cpu={cpu_pct:.0f}% mem={mem_pct}% up={uptime_str} "
          f"power={power_txt} | RECV msgs={t['msgs_min']} sig={t['signal']:.1f} "
          f"strong={t['strong']} age={ac['age']:.0f}s | AC total={ac['total']} "
          f"pos={ac['with_pos']} emrg={len(ac['emergencies'])} | "
          f"feeds={','.join(f'{l}:{o}' for l, o in slow['feeds'])}",
          flush=True)


# ── Framebuffer flush (only rows that changed) ────────────────────────────────

_prev_frame = None


def to_rgb565(surface):
    arr = pygame.surfarray.array3d(surface).transpose(1, 0, 2)
    arr = np.rot90(arr, 2)   # 180° flip: tft35a:rotate=90 is physically upside-down
    r   = arr[:, :, 0].astype(np.uint16)
    g   = arr[:, :, 1].astype(np.uint16)
    b   = arr[:, :, 2].astype(np.uint16)
    return (((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)).astype('<u2')


def flush(surface, fb):
    """Write only the changed row span; fbtft pushes just those pages over SPI."""
    global _prev_frame
    frame = to_rgb565(surface)
    if _prev_frame is not None:
        changed = np.flatnonzero((frame != _prev_frame).any(axis=1))
        if changed.size == 0:
            return
        top, bottom = int(changed[0]), int(changed[-1]) + 1
    else:
        top, bottom = 0, frame.shape[0]
    fb.seek(top * frame.shape[1] * 2)
    fb.write(np.ascontiguousarray(frame[top:bottom]).tobytes())
    fb.flush()
    _prev_frame = frame


# ── Screen on/off: night mode + tap to toggle ─────────────────────────────────
# Note: this board's backlight is hard-wired on. GPIO 24 is the display's DC
# line (owned by fb_ili9486), so "off" means drawing a black frame and pausing.

def is_night():
    h = time.localtime().tm_hour
    if NIGHT_START > NIGHT_END:
        return h >= NIGHT_START or h < NIGHT_END
    return NIGHT_START <= h < NIGHT_END


_override       = None   # None = follow schedule; True/False = tap override
_override_night = None   # schedule state when the override was set
_last_tap_time  = 0.0
_TAP_DEBOUNCE   = 0.5


def screen_wanted():
    global _override
    night = is_night()
    if _override is not None and night != _override_night:
        _override = None             # schedule flipped: drop the manual override
    if _override is not None:
        return _override
    return not night


def _find_touch():
    for path in evdev.list_devices():
        dev = evdev.InputDevice(path)
        if TOUCH_NAME.lower() in dev.name.lower():
            return dev
    return None


def _touch_listener():
    global _override, _override_night, _last_tap_time
    if not _EVDEV_AVAILABLE:
        print("evdev not available, touch disabled", file=sys.stderr, flush=True)
        return
    dev = _find_touch()
    if dev is None:
        print(f"Touch: no input device named like {TOUCH_NAME!r}", file=sys.stderr, flush=True)
        return
    print(f"Touch: listening on {dev.path} ({dev.name})", file=sys.stderr, flush=True)
    for event in dev.read_loop():
        if (event.type == evdev.ecodes.EV_KEY and
                event.code == evdev.ecodes.BTN_TOUCH and event.value == 1):
            now = time.time()
            if now - _last_tap_time >= _TAP_DEBOUNCE:
                _last_tap_time  = now
                new_state       = not screen_wanted()
                _override       = new_state
                _override_night = is_night()
                print(f"Touch: display {'ON' if new_state else 'OFF'}", file=sys.stderr, flush=True)


# ── Main ──────────────────────────────────────────────────────────────────────

pygame.init()
screen = pygame.display.set_mode((480, 320))

# SDL1's signal "parachute" swallows SIGTERM, which made `systemctl stop` hang
# for 90 s until SIGKILL. Exit cleanly instead.
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
signal.signal(signal.SIGINT,  lambda *_: sys.exit(0))

fonts = {
    'hdr': pygame.font.Font(FONT_PATH, 20),
    'sec': pygame.font.Font(FONT_PATH, 13),
    'lbl': pygame.font.Font(FONT_PATH, 14),
    'val': pygame.font.Font(FONT_PATH, 16),
}

threading.Thread(target=_touch_listener, daemon=True).start()

slow      = {'power': ('UNKNOWN', LABEL), 'feeds': []}
last_slow = 0.0
was_on    = None

with open('/dev/fb0', 'r+b') as fb:
    while True:
        on = screen_wanted()
        if on:
            now = time.time()
            if now - last_slow >= SLOW_REFRESH_S:
                slow['power'] = read_power()
                slow['feeds'] = read_feeds()
                last_slow     = now
            screen.fill(BG)
            draw_dashboard(screen, fonts, slow)
            flush(screen, fb)
        elif was_on is not False:
            screen.fill(BLACK)
            flush(screen, fb)
        was_on = on
        # Poll faster while off so a tap wakes the screen quickly
        time.sleep(REFRESH_S if on else 0.25)
