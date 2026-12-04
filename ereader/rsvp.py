# rsvp.py - RSVP Reader for Waveshare RP2350-Touch-LCD-3.49
# Runs on the official Waveshare MicroPython firmware for this board (native
# waveshare_lcd/waveshare_sd/waveshare_touch modules) — NOT the Picoware
# firmware this project originally targeted, which lacked a usable native
# LCD driver and has no SD module by this name. See CLAUDE.md.
#
# Text handling, timing and the book stream live in rsvp_engine.py (ported
# from the RSVP Nano reading engine); this file is the UI on top of it.
#
# Reading:  tap left = slower, tap right = faster (5 wpm steps),
#           tap center = pause on the current word (or at the end of the
#           sentence with Settings -> Pause: Sentence end), hold = page view,
#           swipe left = back to the start of the sentence (and pause),
#           swipe right = skip 10 words ahead.
# Paused on a word: tap center = resume, tap left/right = speed,
#           swipe left/right = sentence back / 10 words ahead, hold = page view.
# Paused (page view, the paragraph around the current word):
#           tap a word = move there, tap it again (or the footer) = resume,
#           swipe up = next page, swipe down = previous page (like scrolling
#           a phone), swipe left/right = chapters,
#           hold 1.5s = back to the book menu.

import rsvp_lcd as lcd
from rsvp_lcd import (land_fill, land_fill_rect, land_draw_text,
                      LAND_W, LAND_H, _draw_text_big_land)
import rsvp_engine as eng
import waveshare_touch as wt
import waveshare_sd as sd
import waveshare_battery as bat
import time, gc

W = LAND_W   # 640
H = LAND_H   # 172

BG      = lcd.BLACK
FG      = lcd.WHITE
ACCENT  = lcd.CYAN
DIM     = lcd.DARKGREY

# 150-500 wpm in 5 wpm steps (user request, 2026-10-15). Reading speed is
# persisted as the wpm value itself, not an index into this list, so the
# range/step can change again without breaking saved positions.
SPEEDS  = list(range(150, 501, 5))
DEF_WPM = 150

def _wpm_index(wpm):
    if wpm <= SPEEDS[0]:
        return 0
    if wpm >= SPEEDS[-1]:
        return len(SPEEDS) - 1
    return (wpm - SPEEDS[0] + 2) // 5

def _step_wpm(wpm, delta):
    return SPEEDS[max(0, min(len(SPEEDS) - 1, _wpm_index(wpm) + delta))]

# Reading position is saved every this-many words. Was 50 -- lowered since
# this board has no reliable graceful-shutdown path (see CLAUDE.md's power
# notes) and abrupt power loss mid-book was losing up to 49 words of
# progress. A tiny file write is cheap; the resilience trade-off is worth
# it even though it means more frequent SD writes.
_SAVE_EVERY_N_WORDS = 10

_SWIPE_JUMP_WORDS = 10  # words skipped per swipe-right while reading

# ------------------------------------------------------------------ #
# SD (using the native waveshare_sd module)                            #
# ------------------------------------------------------------------ #
def _list_books():
    try:
        if not sd.is_initialized():
            return []
        entries = sd.read_directory("books")
        if entries is None:
            return []
        files = [e["filename"] for e in entries
                 if not e.get("is_directory")
                 and not e["filename"].startswith(".")]
        names = [f for f in files if f.endswith(".txt")]
        # An .epub is listed until it has been converted to a .txt of the
        # same name (see _prepare_epub); after that only the .txt shows.
        for f in files:
            if not f.lower().endswith(".epub"):
                continue
            t = _epub_txt(f)
            if t in names and sd.exists(_conv_marker(t)):
                names.remove(t)   # an interrupted conversion: redo it
            if t not in names:
                names.append(f)
        return sorted(names)
    except:
        return []

def _epub_txt(epub_file):
    return epub_file[:-5] + ".txt"

def _conv_marker(txt_file):
    """Exists while books/<txt_file> is being converted from an EPUB."""
    return "positions/" + txt_file[:-4] + ".converting"

def _pos_path(book_file):
    return "positions/" + book_file.replace(".txt", ".pos")

def _idx_path(book_file):
    return "positions/" + book_file.replace(".txt", ".idx")

def _read_text(path):
    """A whole metadata file as text, read in eng.SAFE_READ-sized pieces:
    sd.read() copies every request into a C stack buffer of that size, so a
    single large read is a stack-overflow risk (see CLAUDE.md)."""
    size = sd.get_file_size(path)
    parts = []
    off = 0
    while off < size:
        chunk = sd.read(path, off, min(eng.SAFE_READ, size - off))
        if not chunk:
            break
        parts.append(chunk)
        off += len(chunk)
    return eng.decode_book_bytes(b"".join(parts))

# .pos format (one value per line):
#   word_idx, wpm, book file size, "ckpt_word ckpt_offset als pb", carried text
# The last three lines are a Book checkpoint at or before word_idx, so
# resuming starts reading at that chunk instead of walking from byte 0. Old
# 2-line files (word_idx, speed INDEX into the former 100-3000 step-25 list)
# still load: values < 100 are converted from that old index.
def _save_pos(book_file, word_idx, wpm, book=None):
    try:
        text = str(word_idx) + "\n" + str(wpm) + "\n"
        if book is not None:
            ck = book.ckpts[book._ckpt_pos(word_idx)]
            text += (str(book.size) + "\n" + "%d %d %d %d" % (ck[0], ck[1], int(ck[2]), int(ck[3]))
                     + "\n" + ck[4] + "\n")
        # waveshare_sd.write() doesn't accept keyword arguments at all
        # (confirmed on hardware: "function doesn't take keyword arguments")
        # -- overwrite must be passed positionally, not as overwrite=True.
        ok = sd.write(_pos_path(book_file), text, True)
        print("_save_pos:", _pos_path(book_file), "word_idx =", word_idx,
              "-> sd.write returned", ok)
    except Exception as e:
        print("_save_pos: FAILED:", e)

def _load_pos(book_file):
    """(word_idx, wpm, file_size or None, checkpoint or None)."""
    path = _pos_path(book_file)
    try:
        if not sd.exists(path):
            return 0, DEF_WPM, None, None
        # Split on "\n" only, never strip: the carried text can end in a
        # space that matters.
        lines = _read_text(path).split("\n")
        word_idx = int(lines[0])
        v = int(lines[1]) if len(lines) > 1 and lines[1] else DEF_WPM
        wpm = v if v >= 100 else 100 + 25 * v
        wpm = max(SPEEDS[0], min(SPEEDS[-1], wpm))
        size = None
        ck = None
        if len(lines) > 4 and lines[2] and lines[3]:
            size = int(lines[2])
            p = lines[3].split()
            ck = (int(p[0]), int(p[1]), p[2] == "1", p[3] == "1", lines[4])
        print("_load_pos:", path, "-> word_idx =", word_idx, "wpm =", wpm)
        return word_idx, wpm, size, ck
    except Exception as e:
        print("_load_pos: FAILED or no saved position:", e)
        return 0, DEF_WPM, None, None

def _clear_pos(book_file):
    try: sd.remove(_pos_path(book_file))
    except: pass

# ------------------------------------------------------------------ #
# Settings — persisted one value per line in settings.txt, same       #
# backward/forward-tolerant pattern as position files.                 #
# ------------------------------------------------------------------ #
THEMES = [
    ("Blue",   0x3D7F),
    ("Purple", 0x901A),
    ("Pink",   0xFB56),
    ("Green",  0x364E),
]
DEVICE_NAMES = [
"Baba-Yaga", "La Paca", "Fata Morgana", "Don Roberto"]
# Fonts here are style variations on the single built-in 8x8 font (see
# rsvp_lcd.py) — there's no real alternate-typeface bitmap data available
# on this device, so "font" means normal / bold / wide / outline strokes,
# not a different letterform.
FONT_STYLES = [
    ("Normal",  lcd.FONT_NORMAL),
    ("Bold",    lcd.FONT_BOLD),
    ("Wide",    lcd.FONT_WIDE),
    ("Outline", lcd.FONT_OUTLINE),
]
# Scaled: bonus pauses scale with the base word time (this app's original
# behaviour). Fixed: each bonus adds % x 200ms regardless of speed (RSVP
# Nano's model) -- identical at 300 wpm, longer pauses below/above it.
TIMINGS       = ("Scaled", "Fixed")
# Instant is first, i.e. the default: "Sentence end" kept reading several
# words after the tap, which felt like the tap hadn't worked.
PAUSE_MODES   = ("Instant", "Sentence end")
CONTEXT_MODES = ("Off", "On")

_SETTINGS_PATH = "settings.txt"
_N_SETTINGS = 6

def _load_settings():
    vals = [0] * _N_SETTINGS
    try:
        data = sd.read(_SETTINGS_PATH)
        print("_load_settings: raw data =", data)
        if data is None:
            return vals
        text = data.decode("utf-8", "ignore") if isinstance(data, bytes) else data
        lines = text.strip().split("\n")
        for k in range(min(len(lines), _N_SETTINGS)):
            vals[k] = int(lines[k])
        print("_load_settings: parsed", vals)
    except Exception as e:
        print("_load_settings: FAILED:", e)
    return vals

def _save_settings():
    try:
        vals = (THEME_IDX, NAME_IDX, FONT_IDX, TIMING_IDX, PAUSE_IDX, CONTEXT_IDX)
        text = "".join(str(v) + "\n" for v in vals)
        # waveshare_sd.write() doesn't accept keyword arguments at all
        # (confirmed on hardware: "function doesn't take keyword arguments")
        # -- overwrite must be passed positionally, not as overwrite=True.
        ok = sd.write(_SETTINGS_PATH, text, True)
        print("_save_settings: wrote", repr(text), "-> sd.write returned", ok,
              "exists after write =", sd.exists(_SETTINGS_PATH))
    except Exception as e:
        print("_save_settings: FAILED:", e)

THEME_IDX   = 0
NAME_IDX    = 0
FONT_IDX    = 0
TIMING_IDX  = 0
PAUSE_IDX   = 0
CONTEXT_IDX = 0

def _apply_settings():
    global ACCENT
    ACCENT = THEMES[THEME_IDX % len(THEMES)][1]

def _device_name():
    return DEVICE_NAMES[NAME_IDX % len(DEVICE_NAMES)]

def _font_style():
    return FONT_STYLES[FONT_IDX % len(FONT_STYLES)][1]

def _setting_rows():
    return [
        "Theme:   " + THEMES[THEME_IDX % len(THEMES)][0],
        "Name:    " + DEVICE_NAMES[NAME_IDX % len(DEVICE_NAMES)],
        "Font:    " + FONT_STYLES[FONT_IDX % len(FONT_STYLES)][0],
        "Timing:  " + TIMINGS[TIMING_IDX % len(TIMINGS)],
        "Pause:   " + PAUSE_MODES[PAUSE_IDX % len(PAUSE_MODES)],
        "Context: " + CONTEXT_MODES[CONTEXT_IDX % len(CONTEXT_MODES)],
    ]

def _cycle_setting(row):
    global THEME_IDX, NAME_IDX, FONT_IDX, TIMING_IDX, PAUSE_IDX, CONTEXT_IDX
    if row == 0:
        THEME_IDX = (THEME_IDX + 1) % len(THEMES)
        _apply_settings()
    elif row == 1:
        NAME_IDX = (NAME_IDX + 1) % len(DEVICE_NAMES)
    elif row == 2:
        FONT_IDX = (FONT_IDX + 1) % len(FONT_STYLES)
    elif row == 3:
        TIMING_IDX = (TIMING_IDX + 1) % len(TIMINGS)
    elif row == 4:
        PAUSE_IDX = (PAUSE_IDX + 1) % len(PAUSE_MODES)
    else:
        CONTEXT_IDX = (CONTEXT_IDX + 1) % len(CONTEXT_MODES)

# ------------------------------------------------------------------ #
# Touch (using the native waveshare_touch module)                      #
#                                                                       #
# waveshare_touch's own example wrapper (Waveshare/RP2350-Touch-LCD-   #
# 3.49/examples/MicroPython/test/touch.py) documents this controller   #
# as running in "gesture mode with interrupt handling" (a GPIO 11      #
# falling-edge IRQ signaling new data), which briefly looked like a    #
# plausible explanation for taps having no effect in-app. NOT adopted: #
# a live REPL test (2026-07-30) confirmed plain synchronous polling of #
# get_touch_point() already correctly reflects both touch and idle     #
# (172, 0) states across many real press/release cycles with no IRQ    #
# involved at all — direct evidence the interrupt isn't required for   #
# basic detection, and switching to an IRQ-only cache risks a WORSE    #
# bug if this controller doesn't also pulse on release (touch state    #
# would then get stuck forever).                                       #
# ------------------------------------------------------------------ #
# Swipe distance threshold (landscape-x pixels, out of W=640) that
# distinguishes a deliberate swipe from an ordinary tap's finger wobble.
# Confirmed working on hardware 2026-08-01.
SWIPE_THRESHOLD = 80
# Vertical swipe (landscape-y, out of H=172): at least this far, and beating
# the horizontal movement by 12px (RSVP Nano's thresholds). Untuned here.
VSWIPE_THRESHOLD = 40

# Landscape y was never used before the page view (only x/thirds were), so
# its direction is UNVERIFIED on hardware. The display maps landscape y to
# physical column LCD_WIDTH-1-ly; if the touch panel reports the same
# physical axis, landscape y is 171-px, which is what True assumes. If
# tapping a word in the page view selects one on the mirrored line (top <->
# bottom), flip this to False.
_TOUCH_FLIP_Y = True

_ts     = None
_tt     = 0
_tw     = False
_tlast  = None    # most recent touch point while finger is down, for swipe distance
_tzeros = 0       # consecutive "no touch" polls since the finger was last seen
_tlong  = False   # this press already fired 'long_press'

# A hold this long is a long press while reading or paused on a word (opens
# the page view). The page view and menus keep the longer 1.5 s hold to exit.
LONG_PRESS_MS = 800
# "No touch" polls in a row before a press counts as released: the panel can
# drop out for a poll mid-press, which used to split or lose taps.
_RELEASE_POLLS = 3
_tap_xy = (0, 0)  # start point of the most recently classified gesture

def _clear_touch():
    global _ts, _tw, _tlast, _tzeros, _tlong
    _ts = None; _tw = False; _tlast = None; _tzeros = 0; _tlong = False

def _get_touch():
    """Get touch in landscape coords. Returns (lx, ly) or (0, 0)."""
    tp = wt.get_touch_point()
    if tp is None:
        return (0, 0)
    px, py = tp[0], tp[1]
    # (172, 0) is the idle/no-touch value
    if px >= 172 and py == 0:
        return (0, 0)
    # Physical: px=0..172 (short side), py=0..640 (long side)
    # Landscape: lx = py (along long side), ly from px (along short side)
    return (py, (H - 1 - px) if _TOUCH_FLIP_Y else px)

def _wait_lift():
    for _ in range(50):
        if _get_touch() == (0, 0):
            time.sleep_ms(50)
            if _get_touch() == (0, 0):
                return
        time.sleep_ms(20)

def _classify_release(s, e, dur, max_dur):
    """Shared by _poll_gesture/_wait_gesture: s/e are the landscape touch
    start/end points, dur the press duration. A large horizontal movement is
    a swipe (left = back, right = forward), a large vertical one swipe_up/
    swipe_down; otherwise it's a tap classified by which third of the screen
    it started in. The start point is kept in _tap_xy for hit-testing."""
    global _tap_xy
    if dur > max_dur:
        return None
    _tap_xy = s
    dx = e[0] - s[0]
    dy = e[1] - s[1]
    if abs(dx) >= SWIPE_THRESHOLD and abs(dx) >= abs(dy):
        return 'swipe_left' if dx < 0 else 'swipe_right'
    if abs(dy) >= VSWIPE_THRESHOLD and abs(dy) > abs(dx) + 12:
        return 'swipe_up' if dy < 0 else 'swipe_down'
    sx = s[0]
    if sx < W // 3:        return 'tap_left'
    elif sx > W * 2 // 3:  return 'tap_right'
    else:                  return 'tap_center'

def _poll_gesture():
    """Non-blocking (reading loop). Returns a gesture once the finger is
    lifted, or 'long_press' as soon as a press passes LONG_PRESS_MS."""
    global _ts, _tt, _tw, _tlast, _tzeros, _tlong
    tp  = _get_touch()
    now = time.ticks_ms()
    if tp != (0, 0):
        _tzeros = 0
        if _ts is None:
            _ts = tp; _tt = now; _tlong = False
        _tlast = tp
        _tw = True
        if not _tlong and time.ticks_diff(now, _tt) > LONG_PRESS_MS:
            s, e = _ts, _tlast
            if abs(e[0] - s[0]) < SWIPE_THRESHOLD and abs(e[1] - s[1]) < VSWIPE_THRESHOLD:
                _tlong = True
                return 'long_press'
        return None
    if not _tw or _ts is None:
        return None
    _tzeros += 1
    if _tzeros < _RELEASE_POLLS:
        return None
    s = _ts
    e = _tlast if _tlast is not None else s
    dur = time.ticks_diff(now, _tt)
    long_done = _tlong
    _ts = None; _tw = False; _tlast = None; _tzeros = 0; _tlong = False
    if long_done:
        return None   # its long_press was already reported
    return _classify_release(s, e, dur, 1500)

def _wait_gesture(long_ms=1500):
    global _ts, _tt, _tw, _tlast
    _ts = None; _tw = False; _tlast = None
    zeros = 0
    while True:
        tp  = _get_touch()
        now = time.ticks_ms()
        if tp != (0, 0):
            zeros = 0
            if _ts is None:
                _ts = tp; _tt = now
            _tlast = tp
            _tw = True
            # A finger that has moved is a slow swipe, not a hold.
            if (time.ticks_diff(now, _tt) > long_ms
                    and abs(tp[0] - _ts[0]) < SWIPE_THRESHOLD
                    and abs(tp[1] - _ts[1]) < VSWIPE_THRESHOLD):
                _ts = None; _tw = False; _tlast = None
                return 'long_press'
        else:
            if _tw and _ts is not None:
                zeros += 1
                if zeros >= 5:
                    s   = _ts
                    e   = _tlast if _tlast is not None else s
                    dur = time.ticks_diff(now, _tt)
                    _ts = None; _tw = False; _tlast = None; zeros = 0
                    g = _classify_release(s, e, dur, 1200)
                    if g: return g
        time.sleep_ms(10)

# ------------------------------------------------------------------ #
# Drawing (using our custom landscape LCD driver)                      #
# ------------------------------------------------------------------ #
_book_name_drawn = None
_bar_w_drawn     = 0
_wpm_line_drawn  = None

# Battery indicator (waveshare_battery — present on this firmware but
# unused until now). A small fill bar + percentage text, top-right corner
# of every screen that shows status. Degrades gracefully to "draw
# nothing" if the battery module isn't available/fails, rather than
# crashing anything — this is the first time this module gets exercised
# in the app, so it hasn't been validated on hardware yet.
BATTERY_BAR_W   = 24
BATTERY_BAR_H   = 8
BATTERY_BAR_X   = W - 60
BATTERY_BAR_Y   = 3
BATTERY_LOW_PCT = 20  # at/below this, the fill bar turns red

_battery_pct_drawn = None

# bat.get_percentage()/get_voltage() bake in a fixed ADC-divider ratio
# (see battery.c) that doesn't match this board on hardware -- confirmed
# 2026-08-03: raw=1753 -> the native formula reports ~2.8V (0%) even
# while the device runs normally on battery alone, which a cell that low
# couldn't sustain. Without a multimeter reading to calibrate the real
# ratio, we instead track the min/max raw ADC value ever seen on this
# device (persisted to SD) and scale 0-100% between them -- a
# self-calibrating "fuel gauge" that needs no known voltage reference and
# improves as the device experiences its own real full-charge/low-battery
# extremes.
_BATTERY_CAL_PATH = "battery_cal.txt"
_bat_raw_min = None
_bat_raw_max = None

# Raw single-sample ADC reads are noisy enough to visibly flicker the
# displayed percentage from one word to the next (confirmed 2026-08-04:
# reported oscillation on every word change, worse right after a screen
# swap, and a bigger post-disconnect swing after charging -- consistent
# with ADC noise plus a single spike permanently widening the calibration
# span below). Fixed with three layers: (1) oversample+average each
# sample to cut instantaneous noise, (2) throttle actual sampling to once
# per _BATTERY_SAMPLE_INTERVAL_MS regardless of per-word redraw
# frequency, returning the last computed percent in between, (3) smooth
# across samples with an EMA, and (4) require a new min/max extreme (e.g.
# from a momentary noise spike or a brief charger plug-in) to be
# confirmed by _BATTERY_CAL_CONFIRM_SAMPLES consecutive samples before
# it's accepted into the persisted calibration, so a one-off blip can't
# permanently corrupt battery_cal.txt the way a single raw sample used to.
_BATTERY_SAMPLE_INTERVAL_MS   = 2000
_BATTERY_OVERSAMPLE_N         = 8
_BATTERY_EMA_SHIFT            = 3  # new sample gets 1/8 weight
_BATTERY_CAL_CONFIRM_SAMPLES  = 3
# Below this raw-ADC-count span, min/max don't span a believable real
# full-charge-to-empty range yet (untuned guess -- there's no known
# divider ratio for this board to derive a real value from, same
# reasoning as the rest of this self-calibrating scheme). Below it,
# percentage is shown as 100% rather than letting tiny fluctuations swing
# wildly; see _battery_percent().
_BATTERY_MIN_VALID_SPAN       = 100

_bat_ema             = None
_bat_last_sample_ms  = None
_bat_last_pct        = 100
_bat_min_candidate       = None
_bat_min_candidate_count = 0
_bat_max_candidate       = None
_bat_max_candidate_count = 0

def _load_battery_cal():
    global _bat_raw_min, _bat_raw_max
    try:
        data = sd.read(_BATTERY_CAL_PATH)
        if data is None:
            return
        text = data.decode("utf-8", "ignore") if isinstance(data, bytes) else data
        lines = text.strip().split("\n")
        _bat_raw_min = int(lines[0])
        _bat_raw_max = int(lines[1])
    except Exception as e:
        print("_load_battery_cal: FAILED or no saved calibration:", e)

def _save_battery_cal():
    try:
        text = str(_bat_raw_min) + "\n" + str(_bat_raw_max) + "\n"
        sd.write(_BATTERY_CAL_PATH, text, True)
    except Exception as e:
        print("_save_battery_cal: FAILED:", e)

def _battery_percent():
    global _bat_raw_min, _bat_raw_max, _bat_ema, _bat_last_sample_ms, _bat_last_pct
    global _bat_min_candidate, _bat_min_candidate_count
    global _bat_max_candidate, _bat_max_candidate_count

    now = time.ticks_ms()
    if (_bat_last_sample_ms is not None and
            time.ticks_diff(now, _bat_last_sample_ms) < _BATTERY_SAMPLE_INTERVAL_MS):
        return _bat_last_pct
    _bat_last_sample_ms = now

    try:
        total = 0
        for _ in range(_BATTERY_OVERSAMPLE_N):
            total += bat.read()
        raw = total // _BATTERY_OVERSAMPLE_N
    except Exception:
        return _bat_last_pct

    _bat_ema = raw if _bat_ema is None else _bat_ema + ((raw - _bat_ema) >> _BATTERY_EMA_SHIFT)

    changed = False
    if _bat_raw_min is None:
        _bat_raw_min = _bat_ema; changed = True
    elif _bat_ema < _bat_raw_min:
        _bat_min_candidate_count += 1
        if _bat_min_candidate is None or _bat_ema < _bat_min_candidate:
            _bat_min_candidate = _bat_ema
        if _bat_min_candidate_count >= _BATTERY_CAL_CONFIRM_SAMPLES:
            _bat_raw_min = _bat_min_candidate; changed = True
            _bat_min_candidate = None; _bat_min_candidate_count = 0
    else:
        _bat_min_candidate = None; _bat_min_candidate_count = 0

    if _bat_raw_max is None:
        _bat_raw_max = _bat_ema; changed = True
    elif _bat_ema > _bat_raw_max:
        _bat_max_candidate_count += 1
        if _bat_max_candidate is None or _bat_ema > _bat_max_candidate:
            _bat_max_candidate = _bat_ema
        if _bat_max_candidate_count >= _BATTERY_CAL_CONFIRM_SAMPLES:
            _bat_raw_max = _bat_max_candidate; changed = True
            _bat_max_candidate = None; _bat_max_candidate_count = 0
    else:
        _bat_max_candidate = None; _bat_max_candidate_count = 0

    if changed:
        _save_battery_cal()

    span = _bat_raw_max - _bat_raw_min
    # Only one data point so far (span == 0), OR the observed range is too
    # narrow to be a believable full-charge-to-empty span (span <
    # _BATTERY_MIN_VALID_SPAN -- e.g. a leftover corrupted calibration from
    # before the debounce fix above existed, or just not enough real usage
    # history yet) -- either way there's nothing trustworthy to scale
    # against, so show full rather than letting tiny raw fluctuations swing
    # wildly between screens (confirmed 2026-08-04: menu/reading/menu showed
    # different percentages even with per-word flicker already fixed, which
    # a too-narrow span explains directly). Keeps accumulating real min/max
    # via the debounced candidates above regardless, so this self-heals once
    # genuine full-charge/low-battery extremes are observed.
    if span < _BATTERY_MIN_VALID_SPAN:
        _bat_last_pct = 100
    else:
        _bat_last_pct = max(0, min(100, (_bat_ema - _bat_raw_min) * 100 // span))
    return _bat_last_pct

def _draw_battery(pct):
    global _battery_pct_drawn
    if pct is None or pct == _battery_pct_drawn:
        return
    pct = max(0, min(100, pct))
    land_fill_rect(BATTERY_BAR_X, BATTERY_BAR_Y, BATTERY_BAR_W, BATTERY_BAR_H, DIM)
    fill_w = (BATTERY_BAR_W * pct) // 100
    if fill_w > 0:
        color = lcd.RED if pct <= BATTERY_LOW_PCT else ACCENT
        land_fill_rect(BATTERY_BAR_X, BATTERY_BAR_Y, fill_w, BATTERY_BAR_H, color)
    label = str(pct) + "%"
    label = " " * max(0, 4 - len(label)) + label
    land_draw_text(BATTERY_BAR_X + BATTERY_BAR_W + 4, 2, label, DIM, bg=BG)
    _battery_pct_drawn = pct

def _invalidate_status():
    """Forget what the header/status line/battery last drew. Call after
    any full-screen clear: the pixels are gone even if the values aren't."""
    global _book_name_drawn, _bar_w_drawn, _wpm_line_drawn, _battery_pct_drawn
    _book_name_drawn = None
    _bar_w_drawn = 0
    _wpm_line_drawn = None
    _battery_pct_drawn = None

def _draw_header(title, offset, file_size):
    """Top line: title (book, or book | chapter), battery, progress bar.
    Each part only redraws when its value changed."""
    global _book_name_drawn, _bar_w_drawn
    _draw_battery(_battery_percent())
    if title != _book_name_drawn:
        # 72 chars x 8px stops just short of the battery at BATTERY_BAR_X
        land_draw_text(2, 2, (title + " " * 72)[:72], DIM, bg=BG)
        _book_name_drawn = title
    if file_size > 0:
        bar_w = min(W, offset * W // file_size)
        if bar_w > _bar_w_drawn:
            land_fill_rect(_bar_w_drawn, 12, bar_w - _bar_w_drawn, 3, ACCENT)
        elif bar_w < _bar_w_drawn:
            land_fill_rect(bar_w, 12, _bar_w_drawn - bar_w, 3, BG)
        _bar_w_drawn = bar_w

def _time_left(book, idx, wpm):
    """ceil(remaining words / wpm) minutes (RSVP Nano's footer). The word
    total is only known after a full pass (chapter scan / index file);
    before that, remaining words are estimated from remaining bytes and the
    bytes-per-word seen so far."""
    if book.total is not None:
        rem = book.total - idx
    else:
        off = book.offset_of(idx)
        bpw10 = off * 10 // idx if idx >= 200 and off > 0 else 60  # tenths of a byte
        rem = (book.size - off) * 10 // max(1, bpw10)
    mins = (max(0, rem) + wpm - 1) // wpm
    if mins < 60:
        return str(mins) + "m left"
    return "%dh%02dm left" % (mins // 60, mins % 60)

def _draw_status(wpm, state, title, offset, file_size, left):
    global _wpm_line_drawn
    _draw_header(title, offset, file_size)
    pct = offset * 100 // file_size if file_size > 0 else 0
    # Only redraw on a change: the line costs real per-word render time once
    # the target duration is shorter than the draw+swap cost.
    line_key = (wpm, state, pct, left)
    if line_key != _wpm_line_drawn:
        mid_str     = state + " " + str(wpm) + " wpm   " + str(pct) + "%   " + left
        total_chars = W // 8
        left_lbl    = "<< slower"
        right_lbl   = "faster >>"
        mid_w = total_chars - len(left_lbl) - len(right_lbl)
        pad   = max(0, (mid_w - len(mid_str)) // 2)
        mid   = (" " * pad + mid_str + " " * mid_w)[:mid_w]
        full  = (left_lbl + mid + right_lbl + " " * total_chars)[:total_chars]
        land_draw_text(2, H - 11, full, FG, bg=BG)
        _wpm_line_drawn = line_key

# ---- RSVP word presentation (RSVP Nano layout) ----
# The focus letter of every word sits on a fixed vertical anchor at 30% of
# the width, so the eye never moves; guide marks frame the anchor.
ANCHOR_X    = W * 30 // 100
WORD_BAND_Y = (H - 24) // 2        # top of a scale-3 (tallest) word
GUIDE_TOP_Y = WORD_BAND_Y - 6
GUIDE_BOT_Y = WORD_BAND_Y + 24 + 6
GUIDE_W     = 30
GUIDE_GAP   = 5
TICK_H      = 5
CONTEXT_GAP = 24                   # px between the word and its faded neighbours
OVERLAY_Y   = GUIDE_BOT_Y + 14     # speed overlay, between the guides and status line
OVERLAY_MS  = 900

def _draw_guides():
    """Static anchor marks; drawn once after each full-screen clear. They sit
    outside every word's erase rect, so per-word redraws never touch them."""
    for gy in (GUIDE_TOP_Y, GUIDE_BOT_Y):
        land_fill_rect(ANCHOR_X - GUIDE_W, gy, GUIDE_W - GUIDE_GAP, 1, DIM)
        land_fill_rect(ANCHOR_X + GUIDE_GAP + 1, gy, GUIDE_W - GUIDE_GAP, 1, DIM)
    land_fill_rect(ANCHOR_X, GUIDE_TOP_Y, 1, TICK_H, ACCENT)
    land_fill_rect(ANCHOR_X, GUIDE_BOT_Y - TICK_H + 1, 1, TICK_H, ACCENT)

_word_rects = []   # what the last _draw_word painted, erased before the next

def _draw_word(word, ctx=None):
    """Draws `word` with its focus letter centred on ANCHOR_X. ctx, if
    given, is ctx(max_chars_before, max_chars_after) -> (before, after):
    neighbouring words drawn small and dim either side."""
    global _word_rects
    for r in _word_rects:
        land_fill_rect(r[0], r[1], r[2], r[3], BG)
    _word_rects = []
    if not word:
        return
    f       = eng.focus_index(word)
    n       = len(word)
    scale   = 3 if n <= 8 else (2 if n <= 16 else 1)
    style   = _font_style()
    # "wide" widens each character's own advance (not just its strokes),
    # so char spacing here must match what _draw_text_big_land will use.
    hscale  = scale + 1 if style == lcd.FONT_WIDE else scale
    cw      = 8 * hscale
    total_w = n * cw
    h       = 8 * scale
    x = ANCHOR_X - (f * cw + cw // 2)
    if x + total_w > W:
        x = W - total_w
    if x < 0:
        x = 0
    y = (H - h) // 2
    # +1px all round for the outline halo, +scale on the right for bold
    _word_rects.append((x - 1, y - 1, total_w + scale + 2, h + 2))
    for i, ch in enumerate(word):
        # The focus letter uses the theme color (Settings -> Theme). Under
        # Outline the halo is ACCENT too, so the focus letter gets a FG halo
        # instead or it would blend into its own outline.
        focus = i == f
        _draw_text_big_land(x + i * cw, y, ch, ACCENT if focus else FG,
                             bg=None, scale=scale, style=style,
                             outline_color=FG if focus else ACCENT)
    if ctx is not None:
        cy = y + (h - 8) // 2
        right_x = x + total_w + scale + CONTEXT_GAP
        before, after = ctx(max(0, (x - CONTEXT_GAP) // 8), max(0, (W - right_x) // 8))
        if before:
            bx = x - CONTEXT_GAP - len(before) * 8
            land_draw_text(bx, cy, before, DIM)
            _word_rects.append((bx, cy, len(before) * 8, 8))
        if after:
            land_draw_text(right_x, cy, after, DIM)
            _word_rects.append((right_x, cy, len(after) * 8, 8))

_overlay_until = None

def _show_speed_overlay(wpm):
    global _overlay_until
    text = str(wpm) + " WPM"
    land_fill_rect(0, OVERLAY_Y, W, 16, BG)
    _draw_text_big_land((W - len(text) * 16) // 2, OVERLAY_Y, text, ACCENT, scale=2)
    _overlay_until = time.ticks_add(time.ticks_ms(), OVERLAY_MS)

def _update_overlay():
    global _overlay_until
    if _overlay_until is not None and time.ticks_diff(time.ticks_ms(), _overlay_until) >= 0:
        land_fill_rect(0, OVERLAY_Y, W, 16, BG)
        _overlay_until = None

def _message(text, sub=None):
    land_fill(BG)
    _invalidate_status()
    _draw_text_big_land(max(0, (W - len(text) * 16) // 2), H // 2 - 12, text, FG, bg=BG, scale=2)
    if sub:
        land_draw_text(max(0, (W - len(sub) * 8) // 2), H // 2 + 12, sub, DIM, bg=BG)
    lcd.swap()

def _loading_if_far(book, i):
    """Shows "Loading..." when reaching word i means decoding a lot of the
    book first (no nearby checkpoint), so a slow jump doesn't look frozen."""
    if book.walk_cost(i) > 2000:
        _message("Loading...")

# ---- lists (book menu, chapter list, settings) ----
LIST_ITEM_H = 36

def _list_visible(footer):
    return max(1, (H - 22 - (11 if footer else 0)) // LIST_ITEM_H)

def _draw_list(header, labels, selected, footer=None):
    land_fill(BG)
    _invalidate_status()
    _draw_text_big_land(2, 2, header, ACCENT, bg=BG, scale=2)
    land_fill_rect(0, 18, W, 2, ACCENT)
    _draw_battery(_battery_percent())
    visible = _list_visible(footer)
    first = (selected // visible) * visible  # page-wise scrolling
    y = 22
    for k in range(first, min(len(labels), first + visible)):
        name = labels[k][:38]
        if k == selected:
            land_fill_rect(0, y, W, LIST_ITEM_H - 2, ACCENT)
            _draw_text_big_land(4, y + (LIST_ITEM_H - 16) // 2, name, BG, bg=ACCENT, scale=2)
        else:
            _draw_text_big_land(4, y + (LIST_ITEM_H - 16) // 2, name, FG, bg=BG, scale=2)
        y += LIST_ITEM_H
    if first > 0:
        land_draw_text(W - 10, 24, "^", DIM)
    if first + visible < len(labels):
        land_draw_text(W - 10, y - 12, "v", DIM)
    if footer:
        land_draw_text(2, H - 9, footer, DIM, bg=BG)
    lcd.swap()

def _list_menu(header, labels, selected=0, footer=None):
    """Tap left/right = previous/next, swipe = a screenful at a time, tap
    center = choose (returns the index), hold = back (returns None)."""
    n = len(labels)
    visible = _list_visible(footer)
    _draw_list(header, labels, selected, footer)
    _wait_lift()
    _clear_touch()
    while True:
        g = _wait_gesture()
        old = selected
        if g == 'tap_left':
            selected = (selected - 1) % n
        elif g == 'tap_right':
            selected = (selected + 1) % n
        elif g == 'swipe_left':
            selected = max(0, selected - visible)
        elif g == 'swipe_right':
            selected = min(n - 1, selected + visible)
        elif g == 'tap_center':
            return selected
        elif g == 'long_press':
            return None
        if selected != old:
            _draw_list(header, labels, selected, footer)

# ---- page view (paused) ----
PAGE_COLS   = W // 8          # 80 columns of 8px-wide characters
PAGE_ROWS   = 8
PAGE_Y0     = 16
PAGE_LINE_H = 18              # 8x16 glyphs + 2px leading
PAGE_TEXT_BOTTOM = PAGE_Y0 + PAGE_ROWS * PAGE_LINE_H
PAGE_FOOTER = "tap word=move, again=read  swipe ^v=page  swipe </>=chapters  hold=exit"
PAGE_LEAD_WORDS = 12          # the page starts this many words before the current one

def _heading_words(items):
    """Indices on this page that belong to a chapter heading line."""
    heads = set()
    inside = False
    for it in items:
        f = it[4]
        if f & eng.CHAP:
            inside = True
        elif f & eng.PARA:
            inside = False
        if inside:
            heads.add(it[0])
    return heads

def _draw_page_word(it, cursor, heads, erase=False):
    i, row, col, w, _ = it
    x = col * 8
    y = PAGE_Y0 + row * PAGE_LINE_H
    if erase:
        land_fill_rect(x - 2, y - 1, len(w) * 8 + 4, PAGE_LINE_H, BG)
    if i == cursor:
        land_fill_rect(x - 2, y - 1, len(w) * 8 + 4, PAGE_LINE_H, ACCENT)
        color = BG
    else:
        color = ACCENT if i in heads else FG
    _draw_text_big_land(x, y, w, color, scale=2, hscale=1)

def _draw_page(items, cursor, heads, title, offset, file_size):
    land_fill(BG)
    _invalidate_status()
    _draw_header(title, offset, file_size)
    for it in items:
        _draw_page_word(it, cursor, heads)
    land_draw_text(2, H - 9, PAGE_FOOTER, DIM)
    lcd.swap()

def _hit_word(items, x, y):
    """Word index under a tap at (x, y): the nearest word on that line
    within 40px, 'footer' for the footer strip, else None."""
    if y >= PAGE_TEXT_BOTTOM:
        return 'footer'
    row = max(0, (y - PAGE_Y0) // PAGE_LINE_H)
    best = None
    best_d = 41
    for it in items:
        if it[1] != row:
            continue
        x0 = it[2] * 8
        x1 = x0 + len(it[3]) * 8
        d = 0 if x0 <= x < x1 else min(abs(x - x0), abs(x - x1))
        if d < best_d:
            best, best_d = it[0], d
    return best

def _page_view(book, idx, wpm, book_file, title_fn):
    """Paused screen: the text around word idx as a page, with the current
    word highlighted. Returns the word index to resume reading at, or None
    to leave the book."""
    _save_pos(book_file, idx, wpm, book)
    _loading_if_far(book, idx - PAGE_LEAD_WORDS)
    ps = book.para_start(idx)
    page_start = ps if idx - ps <= PAGE_LEAD_WORDS else idx - PAGE_LEAD_WORDS
    cursor = idx
    while True:
        book.pin = page_start
        items, end = eng.layout_page(book, page_start, PAGE_COLS, PAGE_ROWS)
        heads = _heading_words(items)
        _draw_page(items, cursor, heads, title_fn(cursor), book.offset_of(cursor), book.size)
        _wait_lift()
        _clear_touch()
        while True:
            g = _wait_gesture()
            if g == 'long_press':
                _save_pos(book_file, cursor, wpm, book)
                return None
            if g in ('tap_left', 'tap_center', 'tap_right'):
                hit = _hit_word(items, _tap_xy[0], _tap_xy[1])
                if hit == 'footer' or hit == cursor:
                    _save_pos(book_file, cursor, wpm, book)
                    return cursor
                if hit is not None:
                    old = cursor
                    cursor = hit
                    for it in items:
                        if it[0] == old or it[0] == cursor:
                            _draw_page_word(it, cursor, heads, erase=True)
                    lcd.swap()
                continue
            # Vertical swipes scroll the text like a phone: finger up = the
            # text moves up = next page; finger down = previous page.
            if g == 'swipe_down':
                if page_start <= 0:
                    continue
                _loading_if_far(book, page_start - PAGE_ROWS * PAGE_COLS // 2)
                page_start = eng.prev_page_start(book, page_start, PAGE_COLS, PAGE_ROWS)
                cursor = page_start
                break
            if g == 'swipe_up':
                if book.get(end) is None:
                    continue
                page_start = end
                cursor = end
                break
            if g in ('swipe_left', 'swipe_right'):
                j = _chapter_menu(book, book_file, cursor)
                if j is not None:
                    _loading_if_far(book, j)
                    page_start = j
                    cursor = j
                break

# ---- chapters ----
def _scan_book(book, book_file):
    """One full pass over the book to find every chapter (and checkpoint),
    saved to positions/<book>.idx so it only ever happens once per book.
    Touching the screen cancels."""
    _message("Finding chapters...", "touch the screen to cancel")
    bar_y = H // 2 + 28
    land_fill_rect(40, bar_y, W - 80, 6, DIM)
    lcd.swap()
    _wait_lift()
    drawn = [0]

    def progress(off, size):
        w = (W - 80) * off // size if size else 0
        if w > drawn[0]:
            land_fill_rect(40, bar_y, w, 6, ACCENT)
            lcd.swap()
            drawn[0] = w
        return _get_touch() != (0, 0)

    ok = book.scan_all(progress)
    _wait_lift()
    if ok:
        try:
            r = sd.write(_idx_path(book_file), eng.index_text(book), True)
            print("_scan_book:", len(book.chapters), "chapters,", len(book.ckpts),
                  "checkpoints,", book.total, "words -> sd.write returned", r)
        except Exception as e:
            print("_scan_book: saving index FAILED:", e)
    return ok

def _chapter_menu(book, book_file, cursor):
    """Chapter list; returns the chosen chapter's first word index or None."""
    if not book.indexed:
        _message("Find chapters?", "reads the whole book once   tap = yes   hold = no")
        _wait_lift()
        _clear_touch()
        if _wait_gesture() == 'long_press':
            return None
        if not _scan_book(book, book_file):
            return None
    if not book.chapters:
        _message("No chapters found")
        time.sleep_ms(1500)
        return None
    labels = [t for _, t in book.chapters]
    sel = 0
    for k, (widx, _) in enumerate(book.chapters):
        if widx <= cursor:
            sel = k
    k = _list_menu("< prev  CHAPTERS  next >", labels, sel,
                   footer="tap middle = go to chapter     hold = back")
    return None if k is None else book.chapters[k][0]

# ---- EPUB import ----
def _prepare_epub(epub_file):
    """Converts books/<name>.epub to books/<name>.txt the first time it's
    opened (see epub.py), with a progress bar; touching the screen cancels.
    The text goes straight into the final .txt (the firmware's rename()
    leaves a broken long-filename entry, see CLAUDE.md), with a marker file
    in positions/ while it's being written: a .txt whose marker is still
    there is incomplete (power off, cancel) and _list_books() shows the
    .epub again instead. Returns the .txt file name, or None."""
    src    = "books/" + epub_file
    txt    = _epub_txt(epub_file)
    part   = "books/" + txt
    marker = _conv_marker(txt)
    if not hasattr(sd, "FILE_HANDLES_OK"):
        # Firmware older than the file-handle fix: its file_write() writes
        # to the wrong sectors and can damage the card. Never try.
        _message("Update the firmware", "EPUB files need the newer firmware in builds/")
        _wait_lift()
        time.sleep_ms(3500)
        return None
    _message("Preparing book...", "first time only   touch the screen to cancel")
    bar_y = H // 2 + 28
    land_fill_rect(40, bar_y, W - 80, 6, DIM)
    lcd.swap()
    _wait_lift()
    drawn = [0]

    def progress(done, total):
        w = (W - 80) * done // total if total else 0
        if w > drawn[0]:
            land_fill_rect(40, bar_y, w, 6, ACCENT)
            lcd.swap()
            drawn[0] = w
        return _get_touch() != (0, 0)

    gc.collect()
    fh = None
    err = None
    handle = [None]
    try:
        import epub
        size = sd.get_file_size(src)
        sd.write(marker, "converting\n", True)
        if sd.exists(part):
            sd.remove(part)
        written = [0]

        def write(data):
            # The first piece creates the file with sd.write(), the same call
            # that saves positions and settings (proven on hardware). Writing
            # into an EMPTY file through a handle looked unsafe in fat32.c
            # (it assumes a first cluster exists), so the handle is only
            # opened afterwards, positioned at the end, to append the rest.
            if written[0] == 0:
                if not sd.write(part, data, True):
                    raise OSError("sd.write failed")
            else:
                if handle[0] is None:
                    handle[0] = sd.open(part)
                    sd.file_seek(handle[0], written[0])
                sd.file_write(handle[0], data)
            written[0] += len(data)

        t0 = time.ticks_ms()
        chapters, paras = epub.convert(lambda off, n: sd.read(src, off, n), size,
                                       write, progress)
        fh = handle[0]
        if fh is not None:
            sd.close(fh)
        fh = None
        if sd.get_file_size(part) != written[0]:
            raise OSError("size mismatch: %d written, %d on card"
                          % (written[0], sd.get_file_size(part)))
        print("_prepare_epub:", epub_file, chapters, "chapters,", paras, "paragraphs,",
              time.ticks_diff(time.ticks_ms(), t0), "ms")
        sd.remove(marker)
    except Exception as e:
        print("_prepare_epub: FAILED:", repr(e))
        name = type(e).__name__
        if name == "Cancelled":
            err = None
        elif name == "EpubError":
            err = str(e)
        elif isinstance(e, MemoryError):
            err = "not enough memory for this EPUB"
        else:
            err = "couldn't convert this EPUB"
        try:
            if handle[0] is not None:
                sd.close(handle[0])
        except Exception:
            pass
        for path in (part, marker):
            try:
                if sd.exists(path):
                    sd.remove(path)
            except Exception:
                pass
        _wait_lift()
        if err:
            _message("Can't open this book", err[:76])
            time.sleep_ms(3000)
        return None
    gc.collect()
    _wait_lift()
    return txt

# ------------------------------------------------------------------ #
# Reader                                                               #
# ------------------------------------------------------------------ #
def _open_book(path, file_size, book_file, ck):
    """A Book over `path`, seeded with the full index file if there's a
    valid one, else with the .pos checkpoint (fast resume without it)."""
    def log(widx, off, nbytes, nwords):
        print("Book: fill at word", widx, "offset", off, "bytes", nbytes,
              "words", nwords, "free", gc.mem_free())
    try:
        p = _idx_path(book_file)
        if sd.exists(p):
            parsed = eng.parse_index(_read_text(p), file_size)
            if parsed:
                mode, ckpts, chapters, total = parsed
                print("_open_book: index loaded,", len(chapters), "chapters")
                return eng.Book(path, file_size, sd.read, mode=mode, ckpts=ckpts,
                                chapters=chapters, total=total, log=log)
            print("_open_book: index is stale/invalid, ignoring")
    except Exception as e:
        print("_open_book: reading index FAILED:", e)
    ckpts = [(0, 0, True, True, "")]
    if ck is not None and ck[0] > 0:
        ckpts.append(ck)
    return eng.Book(path, file_size, sd.read, ckpts=ckpts, log=log)

def _read_book(book_file, book_name):
    global _word_rects, _overlay_until

    start_word, wpm, pos_size, ck = _load_pos(book_file)
    # Diagnostic for the reported "font style doesn't change anything" bug:
    # confirms FONT_IDX/_font_style() actually reflect the persisted setting
    # at the moment reading starts. Safe to remove once confirmed correct.
    print("_read_book: FONT_IDX =", FONT_IDX, "style =",
          FONT_STYLES[FONT_IDX % len(FONT_STYLES)][0])

    _message("Resuming..." if start_word > 0 else "Loading...")
    gc.collect()
    print("free mem before opening book:", gc.mem_free())

    # Book is streamed from SD in chunks (see rsvp_engine.Book) rather than
    # loaded whole into RAM -- a full-file .split() fragments/exhausts the
    # heap on large books. file_size is a cheap directory-entry lookup.
    path = "books/" + book_file
    try:
        if not sd.exists(path):
            raise Exception("read failed")
        file_size = sd.get_file_size(path)
    except Exception as e:
        land_fill(BG)
        land_draw_text(2, H//2, str(e)[:60], lcd.RED, bg=BG)
        lcd.swap(); time.sleep_ms(2000)
        return
    if file_size == 0:
        return
    if pos_size != file_size:
        ck = None  # the book file changed since that checkpoint was saved

    book = _open_book(path, file_size, book_file, ck)
    fixed          = TIMING_IDX == 1
    sentence_pause = PAUSE_IDX == 1
    context_on     = CONTEXT_IDX == 1

    idx = start_word
    book.pin = idx
    word = book.word(idx)
    if word is None and idx > 0:
        idx = 0  # saved position is past the end (file changed): start over
        book.pin = 0
        word = book.word(0)

    def title_fn(i):
        ch = book.chapter_at(i)
        return book_name if ch is None else book_name[:24] + " | " + ch

    def enter_reading():
        global _word_rects, _overlay_until
        land_fill(BG)
        _invalidate_status()
        _draw_guides()
        _word_rects = []
        _overlay_until = None

    def ctx_for(i):
        if not context_on:
            return None
        return lambda mb, ma: book.context(i, mb, ma)

    enter_reading()
    pause_pending = False
    save_counter  = 0
    last_advance  = time.ticks_ms()

    while word is not None:
        book.pin = idx
        nxt      = book.word(idx + 1)
        duration = eng.word_duration_ms(word, nxt, wpm, fixed)
        deadline = time.ticks_add(last_advance, duration)

        _draw_word(word, ctx_for(idx))
        _draw_status(wpm, "..II" if pause_pending else ">", title_fn(idx),
                     book.offset_of(idx), file_size, _time_left(book, idx, wpm))
        _update_overlay()
        lcd.swap()

        gesture  = None
        poll_end = time.ticks_add(time.ticks_ms(), 80)
        end      = deadline if time.ticks_diff(deadline, poll_end) > 0 else poll_end
        while time.ticks_diff(end, time.ticks_ms()) > 0:
            gesture = _poll_gesture()
            if gesture: break
            time.sleep_ms(5)

        pause_at = None   # open the page view at this word
        hold_at  = None   # pause on this word, staying in the RSVP view
        jump     = None   # continue reading at this word

        if gesture == 'tap_center':
            if sentence_pause and not pause_pending:
                pause_pending = True   # finish the sentence first
                continue
            hold_at = idx
        elif gesture == 'long_press':
            pause_at = idx
        elif gesture in ('tap_left', 'tap_right'):
            wpm = _step_wpm(wpm, -1 if gesture == 'tap_left' else 1)
            _show_speed_overlay(wpm)
            last_advance = time.ticks_ms()   # restart this word at the new speed
            continue
        elif gesture == 'swipe_left':
            _loading_if_far(book, idx - 200)
            hold_at = book.rewind_sentence(idx)
        elif gesture == 'swipe_right':
            j = idx
            for _ in range(_SWIPE_JUMP_WORDS):
                if book.get(j + 1) is None:
                    break
                j += 1
            jump = j
        elif gesture is None:
            # The word's time is up.
            if pause_pending and (nxt is None or eng.ends_sentence(word, nxt)):
                # Pause on the first word of the next sentence, which is
                # where reading resumes.
                hold_at = idx + 1 if nxt is not None else idx
            else:
                last_advance = time.ticks_add(last_advance, duration)
                # Drift-free: advance by the duration, not to "now" -- but
                # don't burst through words after a long stall (e.g. a slow
                # chunk read).
                if time.ticks_diff(time.ticks_ms(), last_advance) > 500:
                    last_advance = time.ticks_ms()
                idx += 1
                word = nxt
                save_counter += 1

        if hold_at is not None:
            # Paused on a word: the RSVP view stays, with "II" in the status
            # line. Tap center resumes; hold opens the page view.
            pause_pending = False
            idx = hold_at
            book.pin = idx
            word = book.word(idx)
            _save_pos(book_file, idx, wpm, book)
            _wait_lift()
            _clear_touch()
            while True:
                _draw_word(word, ctx_for(idx))
                _draw_status(wpm, "II", title_fn(idx), book.offset_of(idx),
                             file_size, _time_left(book, idx, wpm))
                lcd.swap()
                g = _wait_gesture(LONG_PRESS_MS)
                if g == 'tap_center':
                    break
                if g == 'long_press':
                    pause_at = idx
                    break
                if g in ('tap_left', 'tap_right'):
                    wpm = _step_wpm(wpm, -1 if g == 'tap_left' else 1)
                    _show_speed_overlay(wpm)
                elif g == 'swipe_left':
                    _loading_if_far(book, idx - 200)
                    idx = book.rewind_sentence(idx)  # or the previous one
                elif g == 'swipe_right':
                    for _ in range(_SWIPE_JUMP_WORDS):
                        if book.get(idx + 1) is None:
                            break
                        idx += 1
                else:
                    continue
                book.pin = idx
                word = book.word(idx)
            if pause_at is None:
                _save_pos(book_file, idx, wpm, book)
                _wait_lift()
                _clear_touch()
                _update_overlay()
                last_advance = time.ticks_ms()
                continue

        if pause_at is not None:
            pause_pending = False
            r = _page_view(book, pause_at, wpm, book_file, title_fn)
            if r is None:
                return
            idx = r
            book.pin = idx
            word = book.word(idx)
            enter_reading()
            _wait_lift()
            _clear_touch()
            last_advance = time.ticks_ms()
            continue
        if jump is not None:
            idx = jump
            word = book.word(idx)
            last_advance = time.ticks_ms()

        if save_counter >= _SAVE_EVERY_N_WORDS:
            _save_pos(book_file, idx, wpm, book)
            save_counter = 0

        if idx % 500 == 0:
            gc.collect()

    _clear_pos(book_file)
    land_fill(BG)
    _draw_text_big_land(W//2-44, H//2-16, "Finished!", ACCENT, bg=BG, scale=2)
    land_draw_text(2, H//2+8, book_name[:60], FG, bg=BG)
    lcd.swap()
    time.sleep_ms(2000)

# ------------------------------------------------------------------ #
# Menus                                                                #
# ------------------------------------------------------------------ #
def _book_menu(book_files):
    """Returns the selected index into book_files, or len(book_files) for
    the Settings entry (always last). Dispatching on the index rather than
    a sentinel string avoids an old bug where selecting Settings opened a
    book instead."""
    labels = []
    for b in book_files:
        if b.lower().endswith(".epub"):
            labels.append(b[:-5][:28])
            continue
        name = b.replace(".txt", "")[:28]
        if _load_pos(b)[0] > 0:
            name += " ..."
        labels.append(name)
    labels.append("Settings")
    while True:
        k = _list_menu("<  prev     SELECT     next  >", labels, 0)
        if k is not None:
            return k

def _settings_menu():
    selected = 0
    footer = "tap middle=change (auto-saved)  left/right=row  hold=exit"
    _draw_list("SETTINGS", _setting_rows(), selected, footer)
    _wait_lift()
    _clear_touch()
    while True:
        g = _wait_gesture()
        rows = len(_setting_rows())
        if g == 'long_press':
            _save_settings()
            return
        elif g == 'tap_left':
            selected = (selected - 1) % rows
        elif g == 'tap_right':
            selected = (selected + 1) % rows
        elif g == 'tap_center':
            _cycle_setting(selected)
            # Save immediately on every change, not just on exit -- this
            # board has no reliable graceful-shutdown path, so a change
            # followed by an abrupt power-off (rather than a proper
            # long-press exit) would otherwise be silently lost.
            _save_settings()
        else:
            continue
        _draw_list("SETTINGS", _setting_rows(), selected, footer)

# ------------------------------------------------------------------ #
# Entry                                                                #
# ------------------------------------------------------------------ #
def run():
    global THEME_IDX, NAME_IDX, FONT_IDX, TIMING_IDX, PAUSE_IDX, CONTEXT_IDX
    lcd.init()
    wt.init()
    if not sd.is_initialized():
        sd.init()
    try:
        bat.init()
        print("bat.init: OK, raw =", bat.read(), "voltage =", bat.get_voltage(),
              "percent =", bat.get_percentage())
        _load_battery_cal()
    except Exception as e:
        # battery indicator is a nice-to-have; degrade to not showing it
        # rather than crashing anything -- but print so a persistent 0%
        # reading is distinguishable from "init silently failed".
        print("bat.init: FAILED:", e)

    THEME_IDX, NAME_IDX, FONT_IDX, TIMING_IDX, PAUSE_IDX, CONTEXT_IDX = _load_settings()
    _apply_settings()

    land_fill(BG)
    name    = _device_name()
    scale   = 2
    total_w = len(name) * 8 * scale
    _draw_text_big_land(max(0, (W-total_w)//2), H//2-8, name, FG, bg=BG, scale=scale)
    _draw_battery(_battery_percent())
    lcd.swap()

    if not sd.is_initialized():
        land_fill(BG)
        _draw_text_big_land(W//2-44, H//2-16, "No SD card!", lcd.RED, bg=BG, scale=2)
        land_draw_text(2, H//2+8, "Put .txt files in /sd/books/", FG, bg=BG)
        lcd.swap()
        return

    if not sd.exists("books"):
        sd.create_directory("books")
    if not sd.exists("positions"):
        sd.create_directory("positions")

    while True:
        book_files = _list_books()
        idx        = _book_menu(book_files)
        if idx >= len(book_files):
            _settings_menu()
            continue
        chosen    = book_files[idx]
        if chosen.lower().endswith(".epub"):
            chosen = _prepare_epub(chosen)
            if chosen is None:
                continue
        book_name = chosen.replace(".txt", "")
        _read_book(chosen, book_name)

if __name__ == "__main__":
    run()
