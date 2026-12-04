# Desktop smoke test for ereader/rsvp.py: stubs the native waveshare_* modules,
# framebuf and MicroPython's time functions, then drives the real app through a
# scripted touch session on a virtual clock. Catches crashes, out-of-bounds
# LCD rects and broken flows; it says nothing about real speed or looks.
#
#   python3 -I tools/sim_rsvp.py
import os
import random
import shutil
import sys
import tempfile
import time
import types
import gc

gc.mem_free = lambda: 123456  # MicroPython-only

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "ereader"))

# ---------------- virtual clock ----------------
CLOCK = [0]
time.ticks_ms = lambda: CLOCK[0]
time.ticks_add = lambda a, b: a + b
time.ticks_diff = lambda a, b: a - b
def _sleep_ms(ms):
    CLOCK[0] += ms
    if CLOCK[0] > LIMIT_MS:
        raise SystemExit("virtual time limit hit -- app stuck?")
time.sleep_ms = _sleep_ms
LIMIT_MS = 30 * 60 * 1000

# ---------------- LCD ----------------
LCD = types.ModuleType("waveshare_lcd")
LCD.LCD_WIDTH, LCD.LCD_HEIGHT = 172, 640
STATS = {"rects": 0, "swaps": 0, "rects_since_swap": 0, "max_rects_frame": 0}
def _fill_rect(x, y, w, h, c):
    assert w > 0 and h > 0, ("empty rect", x, y, w, h)
    assert 0 <= x and x + w <= 172 and 0 <= y and y + h <= 640, ("rect off panel", x, y, w, h)
    STATS["rects"] += 1
    STATS["rects_since_swap"] += 1
    CLOCK[0] += 0  # rendering cost not modelled
def _swap():
    STATS["swaps"] += 1
    STATS["max_rects_frame"] = max(STATS["max_rects_frame"], STATS["rects_since_swap"])
    STATS["rects_since_swap"] = 0
LCD.init = lambda: None
LCD.fill_screen = lambda c: None
LCD.fill_rect = _fill_rect
LCD.draw_pixel = lambda x, y, c: None
LCD.swap = _swap
sys.modules["waveshare_lcd"] = LCD

FB = types.ModuleType("framebuf")
FB.MONO_HLSB = 0
class FrameBuffer:
    def __init__(self, buf, w, h, fmt):
        self.buf = buf
    def fill(self, c):
        for i in range(len(self.buf)):
            self.buf[i] = 0
    def text(self, ch, x, y, c):
        for r in range(8):
            self.buf[r] = (ord(ch) * 37 + r * 11) & 0xFF
FB.FrameBuffer = FrameBuffer
sys.modules["framebuf"] = FB

# ---------------- SD ----------------
ROOT = tempfile.mkdtemp(prefix="rsvp_sim_")
SD = types.ModuleType("waveshare_sd")
def _p(path):
    return os.path.join(ROOT, path)
def _read(path, index=0, count=0):
    if not os.path.exists(_p(path)):
        return None
    assert count <= 4096, ("sd.read count too large for the C stack buffer", path, count)
    with open(_p(path), "rb") as f:
        data = f.read()
    if count == 0:
        assert len(data) <= 4096, ("unbounded sd.read of a large file", path)
        return data[index:]
    return data[index:index + count]
def _write(path, data, overwrite):
    if isinstance(data, str):
        data = data.encode("utf-8")
    with open(_p(path), "wb") as f:
        f.write(data)
    return True
SD.read = _read
SD.write = _write
SD.exists = lambda path: os.path.exists(_p(path))
SD.get_file_size = lambda path: os.path.getsize(_p(path))
SD.read_directory = lambda path: [{"filename": n, "is_directory": os.path.isdir(_p(path + "/" + n))}
                                  for n in os.listdir(_p(path))]
SD.create_directory = lambda path: os.makedirs(_p(path), exist_ok=True)
SD.remove = lambda path: os.remove(_p(path))
SD.is_initialized = lambda: True
SD.init = lambda: None
sys.modules["waveshare_sd"] = SD

BAT = types.ModuleType("waveshare_battery")
BAT.init = lambda: None
BAT.read = lambda: 1750
BAT.get_voltage = lambda: 3.9
BAT.get_percentage = lambda: 80
sys.modules["waveshare_battery"] = BAT

# ---------------- touch: scripted gestures ----------------
# Each step: (wait_ms_after_previous, (x0, y0), (x1, y1), hold_ms) in LANDSCAPE coords.
TOUCH = types.ModuleType("waveshare_touch")
SCRIPT = []
STATE = {"k": -1, "t0": None}
def _touch():
    now = CLOCK[0]
    if STATE["t0"] is None:
        STATE["k"] += 1
        if STATE["k"] >= len(SCRIPT):
            raise StopIteration("script finished")
        STATE["t0"] = now + SCRIPT[STATE["k"]][0]
    wait, s, e, hold = SCRIPT[STATE["k"]]
    t = now - STATE["t0"]
    if t < 0:
        return (172, 0)
    if t <= hold:
        f = t / hold if hold else 1
        lx = int(s[0] + (e[0] - s[0]) * f)
        ly = int(s[1] + (e[1] - s[1]) * f)
        return (171 - ly, lx)  # inverse of _get_touch with _TOUCH_FLIP_Y
    STATE["t0"] = None
    return (172, 0)
TOUCH.init = lambda: None
TOUCH.get_touch_point = _touch
sys.modules["waveshare_touch"] = TOUCH

def tap(x, y=86, wait=300):
    SCRIPT.append((wait, (x, y), (x, y), 60))
def swipe(x0, y0, x1, y1, wait=300):
    SCRIPT.append((wait, (x0, y0), (x1, y1), 200))
def hold(x=320, y=86, wait=300):
    SCRIPT.append((wait, (x, y), (x, y), 1800))

# ---------------- a test book ----------------
random.seed(3)
os.makedirs(_p("books"))
VOCAB = ("el la de que y en un se no por con su para como pero mas "
         "corazón mañana ¿qué? ¡ay! café, "
         "“dijo” fin. Sr. Pérez espera… "
         "palabra—respondió extraordinariamente, 2026").split(" ")
parts = []
for ch in range(1, 7):
    parts.append("Capítulo " + str(ch))
    for _ in range(12):
        parts.append(" ".join(random.choice(VOCAB) for _ in range(random.randint(10, 120))))
with open(_p("books/libro.txt"), "w", encoding="utf-8") as f:
    f.write("\n".join(parts) + "\n")

import rsvp  # noqa: E402

def run_script(label):
    STATE["k"], STATE["t0"] = -1, None
    try:
        rsvp.run()
    except StopIteration:
        pass
    print(label, "OK -- swaps:", STATS["swaps"], "rects:", STATS["rects"],
          "max rects/frame:", STATS["max_rects_frame"], "virtual s:", CLOCK[0] // 1000)

# Session 1: open the book, read, speed up, pause at sentence end, page view,
# move the cursor, page forward/back, scan + jump to a chapter, resume, rewind
# by sentence, leave the book; then settings: turn context words on.
tap(320, wait=500)                  # book menu: select "libro"
tap(600, wait=3000)                 # reading: faster
tap(600, wait=200)
tap(320, wait=2000)                 # pause request (sentence end)
tap(40, 16 + 3 * 18 + 8, wait=6000) # page view: tap a word on row 3
swipe(320, 140, 320, 60)            # swipe up: next page
swipe(320, 60, 320, 140)            # swipe down: previous page
swipe(300, 86, 500, 86)             # swipe right: chapter list
tap(320, wait=500)                  # "Find chapters?" -> yes
tap(600, wait=1500)                 # chapter list: next
tap(600)                            # next
tap(320)                            # go to chapter
tap(320, 165, wait=800)             # footer: resume reading
swipe(500, 86, 300, 86, wait=3000)  # reading: sentence rewind -> page view
hold(wait=800)                      # leave the book
tap(600, wait=800)                  # book menu -> Settings
tap(320, wait=500)                  # Settings: open
tap(600, wait=500)                  # row 1
tap(600)                            # row 2
tap(600)                            # row 3
tap(600)                            # row 4
tap(600)                            # row 5 (Context)
tap(320)                            # Context -> On
hold()                              # exit settings
run_script("session 1")

pos = open(_p("positions/libro.pos"), encoding="utf-8").read().split("\n")
print("saved .pos:", pos[:4])
assert os.path.exists(_p("positions/libro.idx")), "chapter index not saved"
settings = open(_p("settings.txt")).read().split()
assert settings[5] == "1", ("context setting not saved", settings)

# Session 2: resume (via the .pos checkpoint + index), read with context
# words on, skip ahead, then pause instantly and leave.
del SCRIPT[:]
tap(320, wait=500)                  # select book
swipe(300, 86, 500, 86, wait=4000)  # skip 10 words
tap(320, wait=1500)                 # pause request
tap(320, wait=50)                   # second tap: pause now
hold(wait=1500)                     # leave
run_script("session 2")
pos2 = open(_p("positions/libro.pos"), encoding="utf-8").read().split("\n")
assert int(pos2[0]) >= int(pos[0]), (pos2[0], pos[0])
print("resumed and advanced to word", pos2[0])

shutil.rmtree(ROOT)
print("SIM OK")
