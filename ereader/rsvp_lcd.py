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

def _blit_glyph(buf, x0, ly0, hscale, scale, fg, bg, extra_run=0):
    """Blit one 8x8 glyph (buf: framebuf MONO_HLSB rows) at landscape
    position (x0, ly0). fg/bg are plain RGB565 ints; bg=None skips
    background pixels entirely (used for the outline halo pass, which
    should only paint the glyph's own strokes, not punch a hole in
    whatever is already drawn). extra_run widens each foreground run by
    this many extra (unscaled-space) pixels, for a bold effect. hscale is
    the horizontal scale (equals scale except for FONT_WIDE); each
    contiguous horizontal run of same-value bits becomes a single native
    fill_rect call (a 1-pixel-wide, N-tall strip in physical space)."""
    for row in range(8):
        b = buf[row]
        for dy in range(scale):
            ly2 = ly0 + row*scale + dy
            if ly2 >= LAND_H or ly2 < 0: continue
            px = LCD_WIDTH - 1 - ly2
            if not (0 <= px < LCD_WIDTH): continue
            col = 0
            while col < 8:
                bit = bool(b & (0x80 >> col))
                end = col + 1
                while end < 8 and bool(b & (0x80 >> end)) == bit:
                    end += 1
                run = (end - col) * hscale
                if bit and extra_run:
                    run += extra_run
                lx_start = max(x0 + col * hscale, 0)
                lx_end   = min(x0 + col * hscale + run, LAND_W)
                if lx_end > lx_start:
                    if bit:
                        _lcd.fill_rect(px, lx_start, 1, lx_end - lx_start, fg)
                    elif bg is not None:
                        _lcd.fill_rect(px, lx_start, 1, lx_end - lx_start, bg)
                col = end

def _draw_text_big_land(lx, ly, text, color, bg=None, scale=2,
                         style=FONT_NORMAL, outline_color=None):
    import framebuf as fb_mod
    buf     = bytearray(8)
    fb_char = fb_mod.FrameBuffer(buf, 8, 8, fb_mod.MONO_HLSB)
    hscale    = scale + 1 if style == FONT_WIDE else scale
    extra_run = scale if style == FONT_BOLD else 0
    oc = outline_color if outline_color is not None else DARKGREY
    x = lx
    for ch in text:
        if x + 8*hscale > LAND_W: break
        fb_char.fill(0); fb_char.text(ch, 0, 0, 1)
        if style == FONT_OUTLINE:
            for ox, oy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                _blit_glyph(buf, x + ox, ly + oy, hscale, scale, oc, None)
        _blit_glyph(buf, x, ly, hscale, scale, color, bg, extra_run)
        x += 8*hscale

def land_draw_text(lx, ly, text, color, bg=None):
    _draw_text_big_land(lx, ly, text, color, bg=bg, scale=1)
