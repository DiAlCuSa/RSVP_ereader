# rsvp.py - RSVP Reader for Waveshare RP2350-Touch-LCD-3.49
# Runs on the official Waveshare MicroPython firmware for this board (native
# waveshare_lcd/waveshare_sd/waveshare_touch modules) — NOT the Picoware
# firmware this project originally targeted, which lacked a usable native
# LCD driver and has no SD module by this name. See CLAUDE.md.
# Tap left = slower, tap right = faster, tap center = pause/resume
# While paused: hold 1.5s = return to menu

import ereader.rsvp_lcd as lcd
from ereader.rsvp_lcd import (land_fill, land_fill_rect, land_draw_text,
                      land_pixel, LAND_W, LAND_H, _draw_text_big_land)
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
RED_ORP = lcd.ORANGE

SPEEDS    = list(range(100, 3001, 25))  # 100, 125, 150, ... 2975, 3000
DEF_SPEED = 2   # 150 wpm

# Reading position is saved every this-many words. Was 50 -- lowered since
# this board has no reliable graceful-shutdown path (see CLAUDE.md's power
# notes) and abrupt power loss mid-book was losing up to 49 words of
# progress. A tiny 2-line file write is cheap; the resilience trade-off
# is worth it even though it means more frequent SD writes.
_SAVE_EVERY_N_WORDS = 10

# ------------------------------------------------------------------ #
# Adaptive timing                                                      #
# ------------------------------------------------------------------ #
def _word_duration_ms(word, base_ms):
    if not word:
        return base_ms
    length = len(word)
    bonus = 0
    if length > 6:  bonus += (length - 6) * 6
    if length > 10: bonus += (length - 10) * 9
    if length > 14: bonus += (length - 14) * 12
    bonus = min(bonus, 170)
    last = word[-1]
    for ch in reversed(word):
        if ch not in '"\')}]': last = ch; break
    dots = 0
    for ch in reversed(word):
        if ch == '.': dots += 1
        else: break
    if dots >= 3:       punct = 110
    elif last == ',':   punct = 45
    elif last == '-':   punct = 60
    elif last in ';:':  punct = 80
    elif last == '.':   punct = 135
    elif last in '!?':  punct = 150
    else:               punct = 0
    return (base_ms * (100 + bonus + punct)) // 100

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
        names = [e["filename"] for e in entries
                 if not e.get("is_directory")
                 and e["filename"].endswith(".txt")
                 and not e["filename"].startswith(".")]
        return sorted(names)
    except:
        return []

def _pos_path(book_file):
    return "positions/" + book_file.replace(".txt", ".pos")

def _save_pos(book_file, word_idx, speed_idx):
    try:
        # waveshare_sd.write() doesn't accept keyword arguments at all
        # (confirmed on hardware: "function doesn't take keyword arguments")
        # -- overwrite must be passed positionally, not as overwrite=True.
        ok = sd.write(_pos_path(book_file), str(word_idx) + "\n" + str(speed_idx) + "\n",
                      True)
        print("_save_pos:", _pos_path(book_file), "word_idx =", word_idx,
              "-> sd.write returned", ok)
    except Exception as e:
        print("_save_pos: FAILED:", e)

def _load_pos(book_file):
    try:
        data = sd.read(_pos_path(book_file))
        if data is None:
            return 0, DEF_SPEED
        text = data.decode("utf-8", "ignore") if isinstance(data, bytes) else data
        lines = text.strip().split("\n")
        word_idx = int(lines[0])
        print("_load_pos:", _pos_path(book_file), "-> word_idx =", word_idx)
        return word_idx, int(lines[1])
    except Exception as e:
        print("_load_pos: FAILED or no saved position:", e)
        return 0, DEF_SPEED

def _clear_pos(book_file):
    try: sd.remove(_pos_path(book_file))
    except: pass

# ------------------------------------------------------------------ #
# Settings — color theme, device name, font style. Persisted as a     #
# small 3-line file on SD, same pattern as position files. Font style  #
# re-added 2026-08-01 (was removed, then re-requested) as its own      #
# settings row, kept fully separate from DEVICE_NAMES.                 #
# ------------------------------------------------------------------ #
THEMES = [
    ("Blue",   0x3D7F),
    ("Purple", 0x901A),
    ("Pink",   0xFB56),
    ("Green",  0x364E),
]
DEVICE_NAMES = [
"Baba-Yaga", "La Paca", "Fata Morgana"]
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

_SETTINGS_PATH = "settings.txt"

def _load_settings():
    try:
        data = sd.read(_SETTINGS_PATH)
        print("_load_settings: raw data =", data)
        if data is None:
            return 0, 0, 0
        text = data.decode("utf-8", "ignore") if isinstance(data, bytes) else data
        lines = text.strip().split("\n")
        theme = int(lines[0]) if len(lines) > 0 else 0
        name  = int(lines[1]) if len(lines) > 1 else 0
        font  = int(lines[2]) if len(lines) > 2 else 0
        print("_load_settings: parsed theme =", theme, "name =", name, "font =", font)
        return theme, name, font
    except Exception as e:
        print("_load_settings: FAILED:", e)
        return 0, 0, 0

def _save_settings(theme_idx, name_idx, font_idx):
    try:
        text = str(theme_idx) + "\n" + str(name_idx) + "\n" + str(font_idx) + "\n"
        # waveshare_sd.write() doesn't accept keyword arguments at all
        # (confirmed on hardware: "function doesn't take keyword arguments")
        # -- overwrite must be passed positionally, not as overwrite=True.
        ok = sd.write(_SETTINGS_PATH, text, True)
        print("_save_settings: wrote", repr(text), "-> sd.write returned", ok,
              "exists after write =", sd.exists(_SETTINGS_PATH))
    except Exception as e:
        print("_save_settings: FAILED:", e)

THEME_IDX = 0
NAME_IDX  = 0
FONT_IDX  = 0

def _apply_settings():
    global ACCENT
    ACCENT = THEMES[THEME_IDX % len(THEMES)][1]

def _device_name():
    return DEVICE_NAMES[NAME_IDX % len(DEVICE_NAMES)]

def _font_style():
    return FONT_STYLES[FONT_IDX % len(FONT_STYLES)][1]

# ------------------------------------------------------------------ #
# Streaming word reader — avoids loading an entire book into RAM      #
# (whole-file .split() on a large book fragments/exhausts the heap)   #
#                                                                       #
# sd_mp on this firmware only exposes sd.read(path, index, count) for  #
# chunked access (no file_open/file_read/file_close handle API), and   #
# every such call reopens the file and reseeks from byte 0 (fat32_seek #
# resets FAT cluster-chain tracking each time) — so a small chunk size #
# makes this O(n^2) in practice, not just in theory (confirmed: 4096   #
# measurably hung on real books). But this device also has very little #
# free heap: a fixed 32768-byte chunk hit a real on-device MemoryError #
# in sd.read() itself, and even after shrinking that, str.split() on a #
# chunk's decoded text hit MemoryError too (splitting into many small  #
# word strings is its own allocation-heavy step). So the chunk size is #
# adaptive and the WHOLE read+decode+split sequence is retried as one  #
# unit on MemoryError: gc.collect(), halve the chunk size (down to a   #
# floor), and try again, remembering whatever size last worked. Prints #
# gc.mem_free() on every shrink/failure — check the Thonny console if  #
# this is still failing, rather than guessing another fixed size.      #
# ------------------------------------------------------------------ #
_READ_CHUNK_START = 4096
_READ_CHUNK_MIN    = 256

# The built-in MicroPython framebuf font (used for ALL on-screen text via
# fb_char.text() — see rsvp_lcd.py) only has glyphs for plain ASCII; there's
# no accented-Latin font asset in this project (same limitation as the font
# style feature). Rather than sourcing real glyph data, book text is
# transliterated to its closest ASCII equivalent right after decoding, so
# Spanish (and other accented-Latin) words render legibly instead of
# blank/garbled. English text is unaffected since it's already ASCII.
_ACCENT_MAP = {
    "á": "a", "é": "e", "í": "i", "ó": "o", "ú": "u",
    "Á": "A", "É": "E", "Í": "I", "Ó": "O", "Ú": "U",
    "ñ": "n", "Ñ": "N",
    "ü": "u", "Ü": "U",
    "¿": "?", "¡": "!",
}

def _to_ascii(text):
    out = []
    for ch in text:
        out.append(_ACCENT_MAP.get(ch, ch))
    return "".join(out)

# Book files aren't guaranteed to be UTF-8 -- older/Windows-authored Spanish
# .txt files are very commonly Latin-1 (ISO-8859-1) or Windows-1252 instead,
# and those encode accented letters/ñ/¡/¿ as single bytes that AREN'T valid
# UTF-8 sequences. Decoding those as UTF-8 with errors="ignore" (the old
# behavior) silently DROPS those bytes entirely before _to_ascii() ever runs,
# which is exactly "missing accents, ñ, ¡" (confirmed 2026-08-04 user report)
# rather than a wrong-but-present character.
#
# A first attempt at fixing this (since superseded) tried to detect the
# encoding once by checking whether bytes.decode("utf-8") raised on a
# sample -- but that still showed the same missing-character symptom after
# being deployed, most likely because MicroPython's built-in UTF-8 decoder
# doesn't perform (or reliably surface) the same strict validation CPython's
# does, so the "is this UTF-8" probe silently returned a false positive
# instead of ever really running the Latin-1 fallback. Replaced with a
# from-scratch byte-level scan below that doesn't depend on the runtime's
# decode-error behavior at all: valid UTF-8 sequences are decoded as UTF-8,
# and any byte that ISN'T part of a valid UTF-8 sequence is mapped directly
# as Latin-1/Windows-1252 (both agree with plain Unicode code points for the
# Spanish accented letters this app cares about). Handles pure-UTF-8 files,
# pure-Latin-1 files, and anything in between, without a separate per-file
# detection step.
def _utf8_seq_len(b0):
    if b0 & 0x80 == 0:
        return 1
    if b0 & 0xE0 == 0xC0:
        return 2
    if b0 & 0xF0 == 0xE0:
        return 3
    if b0 & 0xF8 == 0xF0:
        return 4
    return 0  # not a valid UTF-8 leading byte

def _decode_book_bytes(data):
    out = []
    i = 0
    n = len(data)
    while i < n:
        b0 = data[i]
        seq_len = _utf8_seq_len(b0)
        if seq_len == 1:
            out.append(chr(b0))
            i += 1
            continue
        if seq_len and i + seq_len <= n:
            cp = b0 & (0x7F >> seq_len)
            valid = True
            for j in range(1, seq_len):
                bj = data[i + j]
                if bj & 0xC0 != 0x80:
                    valid = False
                    break
                cp = (cp << 6) | (bj & 0x3F)
            if valid:
                out.append(chr(cp))
                i += seq_len
                continue
        # Not a valid (or complete -- e.g. truncated right at a chunk
        # boundary) UTF-8 sequence starting here -- fall back to treating
        # just this one byte as Latin-1/Windows-1252.
        out.append(chr(b0))
        i += 1
    return "".join(out)

class _WordStream:
    """Pulls words one at a time from a book file on SD, tracking how many
    bytes have been read so far (self.offset) for a progress estimate."""
    def __init__(self, path):
        self.path       = path
        self.offset     = 0
        self.pending    = ""
        self.buf        = []
        self.pos        = 0
        self.eof        = False
        self.chunk_size = _READ_CHUNK_START
        # Diagnostics for the reported "reads part of the book, then
        # repeats/restarts from the beginning" bug -- the firmware fix
        # applied 2026-08-04 (a stack buffer overflow in
        # waveshare_sd_read()) did NOT resolve it, so this is temporary
        # instrumentation to get real on-device data on the next repro
        # rather than guessing further. self.offset itself can only ever
        # increase within one _WordStream (nothing decrements it, and a
        # fresh _WordStream from a rewind/resume is a legitimate reset,
        # not a bug) -- so if the SAME bytes come back at a LATER, larger
        # offset, that points at sd.read() (or the underlying FAT chain on
        # the SD card for this specific file) returning wrong/stale data
        # for a large offset, not at anything in this Python-level logic.
        # Safe to remove once the real cause is found.
        self._first_snippet = None
        self._fill_n = 0

    def _fill(self):
        if self.eof:
            return False
        while True:
            try:
                # Read, decode, AND split must all be retried together —
                # splitting a chunk's text into per-word strings can itself
                # run out of memory (confirmed via traceback: it's not just
                # the sd.read() call that can raise MemoryError here).
                req_offset = self.offset
                chunk = sd.read(self.path, self.offset, self.chunk_size)
                if not chunk:
                    self.eof = True
                    print("_WordStream: EOF at offset", self.offset)
                    return False
                self._fill_n += 1
                if self._first_snippet is None:
                    self._first_snippet = bytes(chunk[:32])
                elif req_offset > 0 and chunk[:32] == self._first_snippet:
                    print("_WordStream: *** fill#", self._fill_n, "at offset",
                          req_offset, "returned the SAME bytes as the very",
                          "first chunk -- the read looped back to the start ***")
                print("_WordStream: fill#", self._fill_n, "offset=", req_offset,
                      "requested=", self.chunk_size, "got=", len(chunk),
                      "sample=", chunk[:24])
                text = self.pending + _decode_book_bytes(chunk)
                text = _to_ascii(text)
                parts = text.split()
                break
            except MemoryError:
                gc.collect()
                if self.chunk_size <= _READ_CHUNK_MIN:
                    print("out of memory at floor chunk size, free:", gc.mem_free())
                    raise
                self.chunk_size = max(_READ_CHUNK_MIN, self.chunk_size // 2)
                print("MemoryError, shrinking chunk to", self.chunk_size,
                      "free:", gc.mem_free())
        self.offset += len(chunk)
        if parts and text and text[-1] not in " \t\r\n\f\v":
            self.pending = parts.pop()
        else:
            self.pending = ""
        self.buf = parts
        self.pos = 0
        del chunk, text, parts
        gc.collect()
        return True

    def next(self):
        while self.pos >= len(self.buf):
            if not self._fill():
                if self.pending:
                    w, self.pending = self.pending, ""
                    return w
                return None
        w = self.buf[self.pos]
        self.pos += 1
        return w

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
# would then get stuck forever). The actual cause of gestures not      #
# registering in-app is still unconfirmed — don't assume it's this.    #
# ------------------------------------------------------------------ #
# Swipe distance threshold (landscape-x pixels, out of W=640) that
# distinguishes a deliberate swipe from an ordinary tap's finger wobble.
# Picked as a reasonable starting point, not validated on hardware — tune
# if swipes feel like they need too much/little movement to register.
SWIPE_THRESHOLD = 80

_ts    = None
_tt    = 0
_tw    = False
_tlast = None  # most recent touch point while finger is down, for swipe distance

def _clear_touch():
    global _ts, _tw, _tlast
    _ts = None; _tw = False; _tlast = None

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
    # Landscape: lx = py (along long side), ly = px (along short side)
    return (py, px)

def _wait_lift():
    for _ in range(50):
        if _get_touch() == (0, 0):
            time.sleep_ms(50)
            if _get_touch() == (0, 0):
                return
        time.sleep_ms(20)

def _classify_release(sx, ex, dur, max_dur):
    """Shared by _poll_gesture/_wait_gesture: sx/ex are the landscape-x of
    the touch start/end points, dur the press duration. A large sx->ex
    movement is a swipe (left = back, right = forward); otherwise it's a
    tap classified by which third of the screen it started in."""
    if dur > max_dur:
        return None
    dx = ex - sx
    if abs(dx) >= SWIPE_THRESHOLD:
        return 'swipe_left' if dx < 0 else 'swipe_right'
    if sx < W // 3:        return 'tap_left'
    elif sx > W * 2 // 3:  return 'tap_right'
    else:                  return 'tap_center'

def _poll_gesture():
    global _ts, _tt, _tw, _tlast
    tp  = _get_touch()
    now = time.ticks_ms()
    if tp != (0, 0):
        if _ts is None:
            _ts = tp; _tt = now
        _tlast = tp
        _tw = True
        return None
    else:
        if not _tw or _ts is None:
            return None
        sx = _ts[0]
        ex = _tlast[0] if _tlast is not None else sx
        dur = time.ticks_diff(now, _tt)
        _ts = None; _tw = False; _tlast = None
        return _classify_release(sx, ex, dur, 1000)

def _wait_gesture():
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
            if time.ticks_diff(now, _tt) > 1500:
                _ts = None; _tw = False; _tlast = None
                return 'long_press'
        else:
            if _tw and _ts is not None:
                zeros += 1
                if zeros >= 5:
                    sx  = _ts[0]
                    ex  = _tlast[0] if _tlast is not None else sx
                    dur = time.ticks_diff(now, _tt)
                    _ts = None; _tw = False; _tlast = None; zeros = 0
                    g = _classify_release(sx, ex, dur, 1200)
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

def _draw_status(wpm, paused, book_name, bytes_read, file_size):
    global _book_name_drawn, _bar_w_drawn, _wpm_line_drawn
    _draw_battery(_battery_percent())
    if book_name != _book_name_drawn:
        land_draw_text(2, 2, (book_name + " " * 50)[:50], DIM, bg=BG)
        _book_name_drawn = book_name
    if file_size > 0:
        bar_w = min(W, int((bytes_read / file_size) * W))
        if bar_w > _bar_w_drawn:
            land_fill_rect(_bar_w_drawn, 12, bar_w - _bar_w_drawn, 3, ACCENT)
            _bar_w_drawn = bar_w
    # The wpm/paused line only changes on a speed change or pause toggle —
    # redrawing it every single word wastes real per-word render time that
    # matters once the target duration is shorter than the draw+swap cost.
    line_key = (wpm, paused)
    if line_key != _wpm_line_drawn:
        state = "II " if paused else "> "
        wpm_str     = state + str(wpm) + " wpm"
        total_chars = W // 8
        left  = "<< slower"
        right = "faster >>"
        mid_w = total_chars - len(left) - len(right)
        pad   = max(0, (mid_w - len(wpm_str)) // 2)
        mid   = (" " * pad + wpm_str + " " * mid_w)[:mid_w]
        full  = (left + mid + right + " " * total_chars)[:total_chars]
        land_draw_text(2, H - 11, full, FG, bg=BG)
        _wpm_line_drawn = line_key

_prev_rect = None

def _draw_word(word):
    global _prev_rect
    if _prev_rect is not None:
        land_fill_rect(_prev_rect[0], _prev_rect[1], _prev_rect[2], _prev_rect[3], BG)
    if not word:
        _prev_rect = None; return
    orp_idx = max(0, int(len(word) * 0.35))
    scale   = 3 if len(word) <= 8 else (2 if len(word) <= 16 else 1)
    style   = _font_style()
    # "wide" widens each character's own advance (not just its strokes),
    # so char spacing here must match what _draw_text_big_land will use.
    hscale  = scale + 1 if style == lcd.FONT_WIDE else scale
    char_w  = 8 * hscale
    total_w = len(word) * char_w
    x = max(0, (W - total_w) // 2)
    y = max(0, (H - 8 * scale) // 2)
    h = 8 * scale
    _prev_rect = [x, y, total_w, h]
    for i, ch in enumerate(word):
        color = RED_ORP if i == orp_idx else FG
        _draw_text_big_land(x + i * char_w, y, ch, color, bg=BG, scale=scale,
                             style=style, outline_color=ACCENT)

_SETTINGS_ENTRY = "__settings__"  # no ".txt" suffix, so it can't collide with a real book filename

def _draw_menu(books, selected, positions):
    global _book_name_drawn, _battery_pct_drawn
    _book_name_drawn = None
    _battery_pct_drawn = None
    land_fill(BG)
    _draw_text_big_land(2, 2, "<  prev     SELECT     next  >", ACCENT, bg=BG, scale=2)
    land_fill_rect(0, 18, W, 2, ACCENT)
    _draw_battery(_battery_percent())
    ITEM_H = 36; y = 22
    for i, b in enumerate(books):
        if b == _SETTINGS_ENTRY:
            name = "Settings"
        else:
            name = b.replace(".txt", "")[:28]
            if positions.get(b, 0) > 0: name += " ..."
        if i == selected:
            land_fill_rect(0, y, W, ITEM_H-2, ACCENT)
            _draw_text_big_land(4, y+(ITEM_H-16)//2, name, BG, bg=ACCENT, scale=2)
        else:
            _draw_text_big_land(4, y+(ITEM_H-16)//2, name, FG, bg=BG, scale=2)
        y += ITEM_H
        if y + ITEM_H > H - 4: break
    lcd.swap()

# ------------------------------------------------------------------ #
# Reader                                                               #
# ------------------------------------------------------------------ #
_SWIPE_JUMP_WORDS = 10  # words moved per swipe-left/swipe-right gesture

def _swipe_forward(stream, word_idx):
    """Skip _SWIPE_JUMP_WORDS words ahead in the (already-open) stream.
    Returns (new_word_idx, word) — unchanged word_idx and word=None if
    already at the end of the book."""
    w = None
    moved = 0
    for _ in range(_SWIPE_JUMP_WORDS):
        nxt = stream.next()
        if nxt is None:
            break
        w = nxt
        moved += 1
    if w is None:
        return word_idx, None
    return word_idx + moved, w

def _swipe_backward(path, word_idx):
    """Jump _SWIPE_JUMP_WORDS words back. Unlike advancing, this can't just
    keep reading — the stream is forward-only (no persisted byte offset for
    O(1) backward seeking, see CLAUDE.md), so it restarts the stream and
    re-walks word-by-word from the start of the file, same cost as resuming
    a saved position. Shows a brief message first since that walk can take
    a noticeable moment deep into a long book. Returns (new_stream,
    new_word_idx, word)."""
    global _book_name_drawn, _bar_w_drawn, _wpm_line_drawn, _battery_pct_drawn
    new_idx = max(0, word_idx - _SWIPE_JUMP_WORDS)
    land_fill(BG)
    _draw_text_big_land(W//2-64, H//2-8, "Rewinding...", FG, bg=BG, scale=2)
    lcd.swap()
    # _draw_status's caches only ever grow (bar width, book-name-drawn flag,
    # wpm-line-drawn key) — after rewinding, stream.offset (bytes read) goes
    # backward, so without resetting these the progress bar would just stay
    # blank on screen (land_fill above erased the physical pixels, but the
    # cache still thinks it's drawn further than the new position) until
    # reading catches back up past where it was before the swipe. The
    # battery cache has the same "physically erased but cache thinks it's
    # still correct" problem even though its value isn't position-derived.
    _book_name_drawn   = None
    _bar_w_drawn       = 0
    _wpm_line_drawn    = None
    _battery_pct_drawn = None
    stream = _WordStream(path)
    for _ in range(new_idx):
        stream.next()
    return stream, new_idx, stream.next()

def _redraw_paused(word, wpm, book_name, offset, file_size):
    _draw_word(word)
    _draw_status(wpm, True, book_name, offset, file_size)
    land_draw_text(W//2-72, H//2+20, "hold to exit book", DIM, bg=BG)
    lcd.swap()

def _read_book(book_file, book_name):
    global _prev_rect, _book_name_drawn, _bar_w_drawn, _wpm_line_drawn, _battery_pct_drawn
    _prev_rect = None; _book_name_drawn = None; _bar_w_drawn = 0; _wpm_line_drawn = None
    _battery_pct_drawn = None

    start_word, speed_idx = _load_pos(book_file)
    paused = False
    # Diagnostic for the reported "font style doesn't change anything" bug:
    # confirms FONT_IDX/_font_style() actually reflect the persisted setting
    # at the moment reading starts. Safe to remove once confirmed correct.
    print("_read_book: FONT_IDX =", FONT_IDX, "style =",
          FONT_STYLES[FONT_IDX % len(FONT_STYLES)][0])

    land_fill(BG)
    if start_word > 0:
        _draw_text_big_land(W//2-80, H//2-20, "Resuming...", FG, bg=BG, scale=2)
    else:
        _draw_text_big_land(W//2-56, H//2-8, "Loading...", FG, bg=BG, scale=2)
    lcd.swap()
    gc.collect()
    print("free mem before opening book:", gc.mem_free())

    # Book is streamed word-by-word from SD (see _WordStream) rather than
    # loaded whole into RAM — a full-file .split() fragments/exhausts the
    # heap on large books. file_size is a cheap directory-entry lookup
    # (no content scan), used only for the progress bar — we don't count
    # words up front, since that would itself be another full-file pass.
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

    land_fill(BG)
    word_idx     = start_word
    save_counter = 0
    last_advance = time.ticks_ms()

    stream = _WordStream(path)
    for _ in range(word_idx):
        stream.next()
    word = stream.next()

    while word is not None:
        wpm      = SPEEDS[speed_idx]
        base_ms  = 60_000 // wpm
        duration = _word_duration_ms(word, base_ms)
        deadline = time.ticks_add(last_advance, duration)

        _draw_word(word)
        _draw_status(wpm, paused, book_name, stream.offset, file_size)
        lcd.swap()

        gesture  = None
        poll_end = time.ticks_add(time.ticks_ms(), 80)
        end      = deadline if time.ticks_diff(deadline, poll_end) > 0 else poll_end
        while time.ticks_diff(end, time.ticks_ms()) > 0:
            gesture = _poll_gesture()
            if gesture: break
            time.sleep_ms(5)

        skip_advance = False

        if gesture == 'tap_center':
            paused = not paused
            if paused:
                _save_pos(book_file, word_idx, speed_idx)
                _redraw_paused(word, wpm, book_name, stream.offset, file_size)
                _wait_lift()
                while paused:
                    g2 = _wait_gesture()
                    if g2 == 'long_press':
                        _save_pos(book_file, word_idx, speed_idx)
                        return
                    elif g2 == 'tap_center':
                        paused = False
                        last_advance = time.ticks_ms()
                    elif g2 == 'tap_left':
                        speed_idx = max(0, speed_idx-1)
                        _redraw_paused(word, SPEEDS[speed_idx], book_name, stream.offset, file_size)
                    elif g2 == 'tap_right':
                        speed_idx = min(len(SPEEDS)-1, speed_idx+1)
                        _redraw_paused(word, SPEEDS[speed_idx], book_name, stream.offset, file_size)
                    elif g2 == 'swipe_left':
                        stream, word_idx, w = _swipe_backward(path, word_idx)
                        if w is not None: word = w
                        _redraw_paused(word, SPEEDS[speed_idx], book_name, stream.offset, file_size)
                    elif g2 == 'swipe_right':
                        word_idx, w = _swipe_forward(stream, word_idx)
                        if w is not None: word = w
                        _redraw_paused(word, SPEEDS[speed_idx], book_name, stream.offset, file_size)

        elif gesture == 'tap_left':
            speed_idx = max(0, speed_idx-1)
            last_advance = time.ticks_ms()
        elif gesture == 'tap_right':
            speed_idx = min(len(SPEEDS)-1, speed_idx+1)
            last_advance = time.ticks_ms()
        elif gesture == 'swipe_left':
            stream, word_idx, w = _swipe_backward(path, word_idx)
            if w is not None: word = w
            last_advance = time.ticks_ms()
            skip_advance = True
        elif gesture == 'swipe_right':
            word_idx, w = _swipe_forward(stream, word_idx)
            if w is not None: word = w
            last_advance = time.ticks_ms()
            skip_advance = True

        if not paused and not skip_advance:
            last_advance = time.ticks_add(last_advance, duration)
            word_idx += 1
            word = stream.next()

        save_counter += 1
        if save_counter >= _SAVE_EVERY_N_WORDS:
            _save_pos(book_file, word_idx, speed_idx)
            save_counter = 0

        if word_idx % 500 == 0:
            gc.collect()

    _clear_pos(book_file)
    land_fill(BG)
    _draw_text_big_land(W//2-44, H//2-16, "Finished!", ACCENT, bg=BG, scale=2)
    land_draw_text(2, H//2+8, book_name[:60], FG, bg=BG)
    lcd.swap()
    time.sleep_ms(2000)

# ------------------------------------------------------------------ #
# Menu                                                                 #
# ------------------------------------------------------------------ #
def _book_menu(books):
    """Returns the SELECTED INDEX into `books`, not the entry itself — the
    caller (run()) decides what a given index means. Avoids dispatching on
    string equality against the `_SETTINGS_ENTRY` sentinel, which was a
    suspect in a bug where selecting Settings opened a book instead."""
    positions = {b: _load_pos(b)[0] for b in books if b != _SETTINGS_ENTRY}
    selected  = 0
    _draw_menu(books, selected, positions)
    _wait_lift()
    _clear_touch()
    while True:
        g = _poll_gesture()
        if g == 'tap_left':
            selected = (selected - 1) % len(books)
            _draw_menu(books, selected, positions)
        elif g == 'tap_right':
            selected = (selected + 1) % len(books)
            _draw_menu(books, selected, positions)
        elif g == 'tap_center':
            return selected
        time.sleep_ms(15)

def _draw_settings_menu(selected):
    global _book_name_drawn, _battery_pct_drawn
    _book_name_drawn = None
    _battery_pct_drawn = None
    land_fill(BG)
    _draw_text_big_land(2, 2, "SETTINGS", ACCENT, bg=BG, scale=2)
    land_fill_rect(0, 18, W, 2, ACCENT)
    _draw_battery(_battery_percent())
    rows = [
        "Theme: " + THEMES[THEME_IDX % len(THEMES)][0],
        "Name:  " + DEVICE_NAMES[NAME_IDX % len(DEVICE_NAMES)],
        "Font:  " + FONT_STYLES[FONT_IDX % len(FONT_STYLES)][0],
    ]
    ITEM_H = 36; y = 22
    for i, r in enumerate(rows):
        if i == selected:
            land_fill_rect(0, y, W, ITEM_H-2, ACCENT)
            _draw_text_big_land(4, y+(ITEM_H-16)//2, r, BG, bg=ACCENT, scale=2)
        else:
            _draw_text_big_land(4, y+(ITEM_H-16)//2, r, FG, bg=BG, scale=2)
        y += ITEM_H
    land_draw_text(2, H-9, "tap=change (auto-saved)  left/right=row  hold=exit", DIM, bg=BG)
    lcd.swap()

def _settings_menu():
    global THEME_IDX, NAME_IDX, FONT_IDX
    selected = 0
    _draw_settings_menu(selected)
    _wait_lift()
    _clear_touch()
    while True:
        g = _wait_gesture()
        if g == 'long_press':
            _save_settings(THEME_IDX, NAME_IDX, FONT_IDX)
            return
        elif g == 'tap_left':
            selected = (selected - 1) % 3
            _draw_settings_menu(selected)
        elif g == 'tap_right':
            selected = (selected + 1) % 3
            _draw_settings_menu(selected)
        elif g == 'tap_center':
            if selected == 0:
                THEME_IDX = (THEME_IDX + 1) % len(THEMES)
                _apply_settings()
            elif selected == 1:
                NAME_IDX = (NAME_IDX + 1) % len(DEVICE_NAMES)
            else:
                FONT_IDX = (FONT_IDX + 1) % len(FONT_STYLES)
            # Save immediately on every change, not just on exit -- this
            # board has no reliable graceful-shutdown path, so a change
            # followed by an abrupt power-off (rather than a proper
            # long-press exit) would otherwise be silently lost.
            _save_settings(THEME_IDX, NAME_IDX, FONT_IDX)
            _draw_settings_menu(selected)

# ------------------------------------------------------------------ #
# Entry                                                                #
# ------------------------------------------------------------------ #
def run():
    global THEME_IDX, NAME_IDX, FONT_IDX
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

    THEME_IDX, NAME_IDX, FONT_IDX = _load_settings()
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
        entries    = book_files + [_SETTINGS_ENTRY]
        idx        = _book_menu(entries)
        if idx >= len(book_files):
            _settings_menu()
            continue
        chosen    = book_files[idx]
        book_name = chosen.replace(".txt", "")
        _read_book(chosen, book_name)

if __name__ == "__main__":
    run()
