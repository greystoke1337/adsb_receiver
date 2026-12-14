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

# ── Colours (Airbus ECAM convention) ────────────────────────────────────────
# white = titles/labels, green = normal values, cyan = units, amber = caution,
# red = warning, grey = frames/lines, black background.
# Fully saturated primaries: this ILI9486 TN panel has no gamma control and
# washes out any colour that mixes in other channels.
BG     = (  0,   0,   0)
BLACK  = (  0,   0,   0)
WHITE  = (255, 255, 255)
LABEL  = (255, 255, 255)
GREEN  = (  0, 255,   0)
CYAN   = (  0, 255, 255)
AMBER  = (255, 120,   0)
RED    = (255,   0,   0)
GREY   = (120, 120, 120)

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
        return 'XX', AMBER
    if bits & 0x1:
        return 'UNDERVOLT', AMBER        # max ~130 px: value column width
    if bits & 0x4:
        return 'THROTTLED', AMBER
    if bits & 0x10000:
        return 'UV EARLIER', AMBER
    if bits & 0x8:
        return 'TEMP CAP', AMBER
    return 'NORM', GREEN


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
# ECAM-style rows are lists of parts: (text, colour, font_key).
# Values are green, units cyan (smaller font), identifiers green, alerts amber/red.

def V(s, col=None):
    return (s, col or GREEN, 'val')


def U(s):
    return (s, CYAN, 'unit')


def callsign(ac):
    if not ac:
        return '—'
    return ((ac.get('flight') or '').strip() or ac.get('hex', '?')).upper()


def alt_parts(alt):
    """Feet below the 10,000 ft transition altitude (Australia), flight level above."""
    if alt == 'ground':
        return [V('GND')]
    if not isinstance(alt, (int, float)):
        return [V('XX', AMBER)]
    if alt < 10000:
        return [V(f'{int(alt):,}'), U('FT')]
    return [U('FL'), V(f'{int(alt) // 100:03d}')]


def dist_parts(nm):
    return [V(f'{nm:.1f}'), U('NM')]


# ── Drawing helpers ───────────────────────────────────────────────────────────

def text(surface, font, s, colour, pos, bg=BG):
    surface.blit(font.render(s, False, colour, bg), pos)


def draw_parts(surface, fonts, x, y, parts, gap=3):
    """Draw value/unit parts left to right; units sit on the value baseline."""
    for s, col, fk in parts:
        f   = fonts[fk]
        img = f.render(s, False, col, BG)
        dy  = fonts['val'].get_ascent() - f.get_ascent()
        surface.blit(img, (x, y + dy))
        x  += img.get_width() + gap
    return x


def draw_parts_right(surface, fonts, right_x, y, parts, gap=3):
    """Same as draw_parts, but right-aligned so numbers line up in columns."""
    w = sum(fonts[fk].size(s)[0] for s, _, fk in parts) + gap * (len(parts) - 1)
    return draw_parts(surface, fonts, right_x - w, y, parts, gap)


def draw_title(surface, fonts, x, y, s):
    """ECAM page/section title: white, underlined."""
    img = fonts['title'].render(s, False, WHITE, BG)
    surface.blit(img, (x, y))
    h = img.get_height()
    pygame.draw.line(surface, WHITE, (x, y + h), (x + img.get_width() - 1, y + h), 1)


def draw_row(surface, fonts, lx, vx, y, label, parts):
    text(surface, fonts['lbl'], label, LABEL, (lx, y + 2))
    draw_parts(surface, fonts, vx, y, parts)


def draw_header(surface, fonts, alerts):
    pygame.draw.rect(surface, BG, (0, 0, 480, 34))
    text(surface, fonts['hdr'], 'ADS-B RECEIVER', WHITE, (12, 6))

    # Centre: highest-priority alert (red warning beats amber caution)
    if alerts:
        msg, col = sorted(alerts, key=lambda a: a[1] != RED)[0]
        b = fonts['lbl'].render(msg, False, BLACK, col)
        bx = 298 - b.get_width() // 2
        pygame.draw.rect(surface, col, (bx - 5, 7, b.get_width() + 10, 21))
        surface.blit(b, (bx, 9))

    # Right: clock (green value, cyan unit), like the ECAM clock
    lt  = fonts['unit'].render('LT', False, CYAN, BG)
    clk = fonts['hdr'].render(time.strftime('%H:%M'), False, GREEN, BG)
    surface.blit(lt,  (472 - lt.get_width(), 12))
    surface.blit(clk, (472 - lt.get_width() - 4 - clk.get_width(), 6))
    pygame.draw.line(surface, GREY, (0, 34), (480, 34), 1)


# ── Layout constants ──────────────────────────────────────────────────────────
L_LBL, L_VAL = 10, 104   # left col: label x, value x
R_LBL, R_VAL = 252, 308  # right col: label x, value x (short labels leave ~165 px)
DIV_X        = 244       # vertical divider x


# ── Dashboard ─────────────────────────────────────────────────────────────────

def level(v, amber, red):
    return RED if v >= red else AMBER if v >= amber else GREEN


def draw_dashboard(surface, fonts, slow):
    temp              = read_cpu_temp()
    cpu_pct           = read_cpu_pct()
    used_mb, total_mb, mem_pct = read_memory()
    days, hours, mins = read_uptime()
    t                 = read_telemetry()
    ac                = read_aircraft()
    power_txt, power_col = slow['power']
    stale             = ac['age'] > STALE_S

    alerts = []
    if ac['emergencies']:
        e = ac['emergencies'][0]
        alerts.append((f"SQK {e.get('squawk', '????')}", RED))
    if stale:
        alerts.append(('DATA STALE', AMBER))
    if power_txt in ('UNDERVOLT', 'THROTTLED'):
        alerts.append((power_txt, AMBER))

    draw_header(surface, fonts, alerts)
    pygame.draw.line(surface, GREY, (DIV_X, 42), (DIV_X, 312), 1)

    # Invalid data is shown as amber XX, as on ECAM
    XX = [V('XX', AMBER)]

    # ── LEFT: HEALTH ─────────────────────────────────────────────────────────
    draw_title(surface, fonts, L_LBL, 42, 'HEALTH')
    draw_row(surface, fonts, L_LBL, L_VAL,  62, 'TEMP',
             [V(f'{temp:.1f}', level(temp, 60, 75)), U('°C')])
    draw_row(surface, fonts, L_LBL, L_VAL,  82, 'CPU',
             [V(f'{cpu_pct:.0f}', level(cpu_pct, 60, 80)), U('%')])
    draw_row(surface, fonts, L_LBL, L_VAL, 102, 'MEMORY',
             [V(f'{used_mb}', level(mem_pct, 70, 85)), U('/'), V(f'{total_mb}'), U('MB')])
    up = [V(f'{days}'), U('D')] if days else []
    draw_row(surface, fonts, L_LBL, L_VAL, 122, 'UPTIME', up + [V(f'{hours}'), U('H'), V(f'{mins:02d}'), U('M')])
    draw_row(surface, fonts, L_LBL, L_VAL, 142, 'POWER', [V(power_txt, power_col)])

    pygame.draw.line(surface, GREY, (L_LBL, 166), (DIV_X - 8, 166), 1)

    # ── LEFT: RECEIVER ───────────────────────────────────────────────────────
    draw_title(surface, fonts, L_LBL, 172, 'RECEIVER')
    draw_row(surface, fonts, L_LBL, L_VAL, 192, 'MSGS',
             XX if stale else [V(f"{t['msgs_min']:,}"), U('/MIN')])
    draw_row(surface, fonts, L_LBL, L_VAL, 212, 'SIGNAL',
             XX if stale else [V(f"{t['signal']:.1f}", AMBER if t['signal'] > -10 else GREEN), U('DBFS')])
    draw_row(surface, fonts, L_LBL, L_VAL, 232, 'NOISE',
             XX if stale else [V(f"{t['noise']:.1f}"), U('DBFS')])
    draw_row(surface, fonts, L_LBL, L_VAL, 252, 'STRONG',
             XX if stale else [V(f"{t['strong']}", AMBER if t['strong'] > 0 else GREEN), U('/MIN')])
    draw_row(surface, fonts, L_LBL, L_VAL, 272, 'NEW TRK',
             XX if stale else [V(f"{t['tracks']}"), U('/MIN')])

    # ── RIGHT: AIRCRAFT ──────────────────────────────────────────────────────
    draw_title(surface, fonts, R_LBL, 42, 'AIRCRAFT')
    draw_row(surface, fonts, R_LBL, R_VAL, 62, 'TOTAL',
             XX if stale else [V(f"{ac['total']}"), U('ACFT'), V(f"{ac['with_pos']}"), U('POS')])

    a = ac['furthest']
    draw_row(surface, fonts, R_LBL, R_VAL, 82, 'FAR',
             [V(callsign(a)[:7] + ' ')] + dist_parts(a['r_dst']) if a else [V('—')])

    a = ac['highest']
    draw_row(surface, fonts, R_LBL, R_VAL, 102, 'HIGH',
             [V(callsign(a)[:7] + ' ')] + alt_parts(a['alt_baro']) if a else [V('—')])

    if ac['emergencies']:
        e = ac['emergencies'][0]
        draw_row(surface, fonts, R_LBL, R_VAL, 122, 'EMRG',
                 [V(callsign(e)[:7], RED), V(str(e.get('squawk', '')), RED)])
    else:
        draw_row(surface, fonts, R_LBL, R_VAL, 122, 'EMRG', [V('NIL')])

    # ── RIGHT: NEAREST list ──────────────────────────────────────────────────
    pygame.draw.line(surface, GREY, (R_LBL, 146), (472, 146), 1)
    draw_title(surface, fonts, R_LBL, 152, 'NEAREST')
    y = 172
    if not ac['nearest']:
        draw_parts(surface, fonts, R_LBL, y, [V('NIL')])
    for a in ac['nearest']:
        # callsign in the 14 pt font so callsign + distance + altitude fit in 222 px
        draw_parts(surface, fonts, R_LBL, y, [(callsign(a)[:7], GREEN, 'lbl')])
        draw_parts_right(surface, fonts, 398, y, dist_parts(a['r_dst']))
        draw_parts_right(surface, fonts, 474, y, alt_parts(a.get('alt_baro')))
        y += 20

    # ── RIGHT: FEEDS (status text colour: green = up, amber = down) ─────────
    pygame.draw.line(surface, GREY, (R_LBL, 256), (472, 256), 1)
    draw_title(surface, fonts, R_LBL, 262, 'FEEDS')
    parts = []
    for label, ok in slow['feeds']:
        parts.append(V(label, GREEN if ok else (AMBER if ok is False else GREY)))
    draw_parts(surface, fonts, R_LBL, 284, parts, gap=16)

    print(f"HEALTH temp={temp:.1f} cpu={cpu_pct:.0f}% mem={mem_pct}% up={hours}h{mins:02d} "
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
    'hdr':   pygame.font.Font(FONT_PATH, 20),
    'title': pygame.font.Font(FONT_PATH, 14),
    'lbl':   pygame.font.Font(FONT_PATH, 14),
    'val':   pygame.font.Font(FONT_PATH, 16),
    'unit':  pygame.font.Font(FONT_PATH, 12),
}

threading.Thread(target=_touch_listener, daemon=True).start()

slow      = {'power': ('XX', AMBER), 'feeds': []}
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
