# lcd.py - Waveshare RP2350-Touch-LCD-3.49
# Thin wrapper around the native `waveshare_lcd` driver (Waveshare's own
# firmware build, NOT the Picoware build this project used earlier), plus a
# landscape coordinate-rotation layer on top of the physically-portrait panel.
#
# The native module has no rotation or scaled/colored-per-character text
# support (see CLAUDE.md), so all text still goes through this project's own
# bitmap-glyph renderer (`_blit_glyph`/`_draw_text_big_land`) rather than the
# native draw_text/draw_char. What changed from the old hand-rolled QSPI/PIO
# driver: individual pixel/run writes now call the native `draw_pixel`/
# `fill_rect` instead of writing into a Python-managed framebuffer array.

import waveshare_lcd as _lcd
from waveshare_lcd import LCD_WIDTH, LCD_HEIGHT  # 172, 640 (physical, portrait)

WHITE     = 0xFFFF
BLACK     = 0x0000
BLUE      = 0x001F
RED       = 0xF800
GREEN     = 0x07E0
CYAN      = 0x07FF
YELLOW    = 0xFFE0
ORANGE    = 0xFDA0
DARKGREY  = 0x7BEF
LIGHTGREY = 0xD69A

def init():
    _lcd.init()
    fill(BLACK)
    swap()

def fill(color):
    _lcd.fill_screen(color)

def fill_rect(x, y, w, h, color):
    _lcd.fill_rect(x, y, w, h, color)

def draw_pixel(x, y, color):
    if 0 <= x < LCD_WIDTH and 0 <= y < LCD_HEIGHT:
        _lcd.draw_pixel(x, y, color)

def swap():
    _lcd.swap()

# --- Landscape: logical 640w x 172h, CCW rotation ---
# Physical: px = LCD_WIDTH-1-ly, py = lx
LAND_W = LCD_HEIGHT   # 640
LAND_H = LCD_WIDTH    # 172

def land_fill(color):
    fill(color)

def land_fill_rect(lx, ly, lw, lh, color):
    lx1 = max(0, lx);  lx2 = min(lx+lw, LAND_W)
    ly1 = max(0, ly);  ly2 = min(ly+lh, LAND_H)
    if lx1 >= lx2 or ly1 >= ly2:
        return
    px = LCD_WIDTH - ly2       # = LCD_WIDTH-1-(ly2-1), leftmost physical column
    py = lx1
    w  = ly2 - ly1
    h  = lx2 - lx1
    _lcd.fill_rect(px, py, w, h, color)

def land_pixel(lx, ly, color):
    px = LCD_WIDTH - 1 - ly; py = lx
    if 0 <= px < LCD_WIDTH and 0 <= py < LCD_HEIGHT:
        _lcd.draw_pixel(px, py, color)

# Font "styles" are cosmetic variations on the single built-in 8x8 font
# (there's no real alternate-typeface bitmap data available on this
# device) — normal, bold (thickened strokes), wide (stretched
# horizontally), and outline (a colored halo behind the glyph). Re-added
# 2026-08-01 after an earlier removal; rebuilt for the native waveshare_lcd
# driver (fill_rect-per-run instead of the old hand-rolled framebuffer).
FONT_NORMAL  = "normal"
FONT_BOLD    = "bold"
FONT_WIDE    = "wide"
FONT_OUTLINE = "outline"

# Glyph rendering. Each character's foreground pixels are decoded once
# from framebuf's built-in 8x8 font into horizontal runs (row, col, len)
# and cached, so drawing a character is just one native fill_rect per run.
# The `vscale` repeated rows of a run sit side by side in physical space
# (landscape rows are physical columns), so they go out as ONE rect `vscale`
# pixels wide instead of `vscale` 1-pixel strips -- 2-3x fewer native calls
# for scaled text, which matters for both RSVP words and the page view.
#
# Background is painted once per string as a single rect BEFORE any glyph,
# never per run. The old per-run renderer painted each glyph's background
# runs after its foreground runs in the same row, which overwrote Bold's
# widened strokes and most of Outline's halo -- a likely cause of the
# 2026-08-04 report that choosing a font style "changes nothing".
import framebuf as _fb
_gbuf = bytearray(8)
_gfb = _fb.FrameBuffer(_gbuf, 8, 8, _fb.MONO_HLSB)
_glyph_cache = {}

def _glyph_runs(ch):
    runs = _glyph_cache.get(ch)
    if runs is None:
        _gfb.fill(0)
        _gfb.text(ch, 0, 0, 1)
        out = []
        for row in range(8):
            b = _gbuf[row]
            col = 0
            while col < 8:
                if b & (0x80 >> col):
                    end = col + 1
                    while end < 8 and b & (0x80 >> end):
                        end += 1
                    out.append((row, col, end - col))
                    col = end
                else:
                    col += 1
        runs = tuple(out)
        _glyph_cache[ch] = runs
    return runs

def _blit_runs(runs, x0, ly0, hscale, vscale, fg, extra_run=0):
    """Draws cached glyph runs at landscape (x0, ly0). extra_run widens each
    run by that many pixels (bold)."""
    fill = _lcd.fill_rect
    for row, col, n in runs:
        ly_a = ly0 + row * vscale
        ly_b = ly_a + vscale
        if ly_a < 0:
            ly_a = 0
        if ly_b > LAND_H:
            ly_b = LAND_H
        if ly_a >= ly_b:
            continue
        lx_a = x0 + col * hscale
        lx_b = lx_a + n * hscale + extra_run
        if lx_a < 0:
            lx_a = 0
        if lx_b > LAND_W:
            lx_b = LAND_W
        if lx_b > lx_a:
            fill(LCD_WIDTH - ly_b, lx_a, ly_b - ly_a, lx_b - lx_a, fg)

def _draw_text_big_land(lx, ly, text, color, bg=None, scale=2,
                         style=FONT_NORMAL, outline_color=None, hscale=None):
    """Draws `text` at landscape (lx, ly). `scale` is the vertical scale;
    the horizontal scale is `hscale` if given (e.g. 1 with scale=2 for the
    page view's 8x16 text), else `scale`, or scale+1 for FONT_WIDE. Stops at
    the right screen edge."""
    hs = hscale if hscale else (scale + 1 if style == FONT_WIDE else scale)
    extra_run = scale if style == FONT_BOLD else 0
    oc = outline_color if outline_color is not None else DARKGREY
    cw = 8 * hs
    n = min(len(text), max(0, (LAND_W - lx) // cw))
    if bg is not None and n:
        land_fill_rect(lx, ly, n * cw, 8 * scale, bg)
    x = lx
    for k in range(n):
        ch = text[k]
        if ch != " ":
            runs = _glyph_runs(ch)
            if style == FONT_OUTLINE:
                for ox, oy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    _blit_runs(runs, x + ox, ly + oy, hs, scale, oc)
            _blit_runs(runs, x, ly, hs, scale, color, extra_run)
        x += cw

def land_draw_text(lx, ly, text, color, bg=None):
    _draw_text_big_land(lx, ly, text, color, bg=bg, scale=1)
