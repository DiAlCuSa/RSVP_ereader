# epub_debug.py - run from Thonny ON THE DEVICE to find why EPUB import fails.
#
# 1. Connect the board to Thonny and press Stop (the red button) so the reader
#    app stops and you get the >>> prompt.
# 2. Open this file in Thonny (File > Open > "This computer") and press Run
#    (F5). Thonny runs it on the board; nothing needs to be copied.
# 3. Copy everything it prints in the Shell and send it back.
#
# It does NOT convert or change any book. Step 2 writes, reads back and
# deletes a small test file (books/.epub_debug.part); step 3 converts the
# first EPUB in memory only, discarding the text. Needs the fixed firmware.
import sys, gc, time
import waveshare_sd as sd

def mem():
    gc.collect()
    return gc.mem_free()

def ls():
    try:
        e = sd.read_directory("books")
        return [x["filename"] for x in e] if e is not None else None
    except Exception as ex:
        return "read_directory FAILED: " + repr(ex)

print("=== 1. Setup")
print("free memory:", mem())
if not sd.is_initialized():
    sd.init()
print("sd initialized:", sd.is_initialized())
print("books/:", ls())

print("firmware has the file-handle fix:", hasattr(sd, "FILE_HANDLES_OK"))

print()
print("=== 2. SD write test (the method the EPUB import uses)")
if not hasattr(sd, "FILE_HANDLES_OK"):
    print("  SKIPPED: this firmware's file_write() writes to the wrong sectors.")
    print("  Flash builds/Waveshare-RP2350-Touch-LCD-3.49-forereader.uf2 first.")
    raise SystemExit
T = "books/.epub_debug.part"
def step(name, fn):
    try:
        r = fn()
        print("  ok  ", name, "->", r)
        return True
    except Exception as ex:
        print("  FAIL", name)
        sys.print_exception(ex)
        return False

piece = b"0123456789" * 100   # 1000 bytes
ok = True
if sd.exists(T):
    step("remove old test file", lambda: sd.remove(T))
ok = ok and step("A. create with first piece (sd.write)", lambda: sd.write(T, piece, True))
ok = ok and step("   size", lambda: sd.get_file_size(T))
fh = None
def _open():
    global fh
    fh = sd.open(T)
    return fh
ok = ok and step("B. open handle (sd.open)", _open)
ok = ok and step("   seek to end", lambda: sd.file_seek(fh, sd.get_file_size(T)))
for k in range(5):   # 1000 -> 6000 bytes, crossing several sectors
    ok = ok and step("C. append piece %d (sd.file_write)" % (k + 1), lambda: sd.file_write(fh, piece))
ok = ok and step("   close", lambda: sd.close(fh))
step("D. size (expect 6000)", lambda: sd.get_file_size(T))
def _check():
    bad = []
    for off in range(0, 6000, 1000):
        d = sd.read(T, off, 1000)
        if d != piece:
            bad.append((off, d[:20] if d else d))
    return "all 6 pieces correct" if not bad else ("WRONG at", bad)
step("E. read back", _check)
step("F. books/ still lists", ls)
for p in (T,):
    if sd.exists(p):
        step("I. remove " + p, lambda: sd.remove(p))
step("J. books/ at the end", ls)

print()
print("=== 3. Convert the first EPUB in memory (nothing is written)")
try:
    import epub
except Exception as ex:
    print("  FAIL import epub (is epub.py on the device?)")
    sys.print_exception(ex)
    raise SystemExit
names = [n for n in (ls() or []) if isinstance(n, str) and n.lower().endswith(".epub")]
if not names:
    print("  no .epub in books/")
    raise SystemExit
src = "books/" + names[0]
size = sd.get_file_size(src)
print("  file:", names[0], size, "bytes; free memory:", mem())
reads = [0, 0]
def read(off, n):
    reads[0] += 1
    reads[1] += n
    return sd.read(src, off, n)
out = [0]
def write(data):
    out[0] += len(data)
last = [0]
t0 = time.ticks_ms()
def progress(done, total):
    pct = done * 100 // total
    if pct >= last[0] + 10:
        last[0] = pct - pct % 10
        print("  %3d%%  %6d ms  text %7d bytes  free %6d" %
              (pct, time.ticks_diff(time.ticks_ms(), t0), out[0], gc.mem_free()))
    return False
try:
    t = time.ticks_ms()
    z = epub.Zip(read, size)
    print("  zip index: %d entries, %d ms, %d reads" % (len(z.entries), time.ticks_diff(time.ticks_ms(), t), reads[0]))
    del z
    ch, pa = epub.convert(read, size, write, progress)
    print("  DONE: %d chapters, %d paragraphs, %d bytes of text, %d ms, %d SD reads, free %d" %
          (ch, pa, out[0], time.ticks_diff(time.ticks_ms(), t0), reads[0], mem()))
except Exception as ex:
    print("  FAIL after %d ms, %d bytes of text, free %d" %
          (time.ticks_diff(time.ticks_ms(), t0), out[0], gc.mem_free()))
    sys.print_exception(ex)

print()
print("=== 4. Convert the first EPUB to a test text file, like the app does")
OUT = "books/.epub_debug.txt"
last[0] = 0
out[0] = 0
t0 = time.ticks_ms()
def progress4(done, total):
    pct = done * 100 // total
    if pct >= last[0] + 20:
        last[0] = pct - pct % 20
        print("  %3d%%  %6d ms  free %6d" % (pct, time.ticks_diff(time.ticks_ms(), t0), gc.mem_free()))
    return False
try:
    ch, pa, n = epub.convert_to_file(sd, src, OUT, progress4)
    print("  DONE: %d chapters, %d paragraphs, %d bytes written, %d ms" %
          (ch, pa, n, time.ticks_diff(time.ticks_ms(), t0)))
    print("  size on card:", sd.get_file_size(OUT))
    print("  start of text:", sd.read(OUT, 0, 120))
    print("  books/ still lists:", isinstance(ls(), list))
except Exception as ex:
    print("  FAIL:", repr(ex))
    sys.print_exception(ex)
    print("  books/ lists:", ls())
finally:
    try:
        if sd.exists(OUT):
            sd.remove(OUT)
            print("  test file removed")
    except Exception as ex:
        print("  could not remove test file:", repr(ex))

