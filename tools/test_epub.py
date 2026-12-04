# Off-device checks for ereader/epub.py (the on-device EPUB -> .txt import).
#
#   python3 -I tools/test_epub.py              synthetic EPUBs only
#   python3 -I tools/test_epub.py a.epub ...   also convert real EPUBs and
#                                              compare with tools/book2txt.py
import io
import os
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "ereader"))
sys.path.insert(0, HERE)
import epub  # noqa: E402

D = zipfile.ZIP_DEFLATED
S = zipfile.ZIP_STORED


def xhtml(body):
    return ('<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
            '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
            '<head><title>T</title><script>var a = "<p>no</p>";</script></head><body>'
            + body + '</body></html>')


def make(files, method=D):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=S)
        for name, data in files.items():
            z.writestr(name, data, compress_type=method)
    return b.getvalue()


def opf(items, spine, toc=None):
    m = "".join('<opf:item id="%s" href="%s" media-type="%s"%s/>'
                % (i, h, t, ' properties="%s"' % p if p else "") for i, h, t, p in items)
    s = "".join('<itemref idref="%s"/>' % i for i in spine)
    return ('<?xml version="1.0"?><opf:package xmlns:opf="http://www.idpf.org/2007/opf">'
            '<opf:manifest>%s</opf:manifest><spine%s>%s</spine></opf:package>'
            % (m, ' toc="%s"' % toc if toc else "", s))


CONTAINER = ('<?xml version="1.0"?><container><rootfiles>'
             '<rootfile full-path="OPS/book.opf" media-type="application/oebps-package+xml"/>'
             '</rootfiles></container>')
X = "application/xhtml+xml"


def convert(data):
    out = []
    calls = []
    def read(off, n):
        assert 0 < n <= 2048, n          # SD reads must stay small
        calls.append(n)
        return data[off:off + n]
    ch, pa = epub.convert(read, len(data), out.append, lambda d, t: calls.append(0) and False)
    return b"".join(out).decode("utf-8"), ch, pa


def heads(txt):
    return [l[2:] for l in txt.split("\n") if l.startswith("# ")]


fails = 0
def check(name, cond, info=""):
    global fails
    if not cond:
        fails += 1
        print("FAIL", name, info)
    else:
        print("ok  ", name)


# 1. EPUB 2: toc.ncx only, stored (uncompressed) entries, ../ hrefs, entities
ncx = ('<ncx><navMap>'
       '<navPoint id="a"><navLabel><text>Pr&#243;logo</text></navLabel><content src="text/p.xhtml"/>'
       '<navPoint id="b"><navLabel><text>Parte &amp; uno</text></navLabel>'
       '<content src="text/c1.xhtml#start"/></navPoint></navPoint>'
       '</navMap></ncx>')
data = make({
    "META-INF/container.xml": CONTAINER,
    "OPS/book.opf": opf([("ncx", "toc.ncx", "application/x-dtbncx+xml", ""),
                         ("p", "text/p.xhtml", X, ""), ("c1", "text/c1.xhtml", X, "")],
                        ["p", "c1"], toc="ncx"),
    "OPS/toc.ncx": ncx,
    "OPS/text/p.xhtml": xhtml("<p>Antes de todo,<br/>el ni&ntilde;o so&#xF1;&oacute;.</p><!-- <p>comentario</p> -->"),
    "OPS/text/c1.xhtml": xhtml('<p>Texto previo.</p><div id="start"><h2>Parte &amp; uno</h2>'
                               '<p>Primera línea <i>importante</i>.</p></div>'),
}, method=S)
txt, ch, pa = convert(data)
check("ncx chapters", heads(txt) == ["Prologo", "Parte & uno"], heads(txt))
check("br and entities", "Antes de todo, el nino sono." in txt, txt)
check("script and comments skipped", "no" not in txt.split() and "comentario" not in txt, txt)
check("text before a mid-file chapter stays in the previous one",
      txt.index("Texto previo.") < txt.index("# Parte & uno"), txt)
check("repeated heading dropped", txt.count("Parte & uno") == 1, txt)

# 2. No table of contents: h1/h2 headings become chapters
data = make({
    "META-INF/container.xml": CONTAINER,
    "OPS/book.opf": opf([("a", "a.xhtml", X, "")], ["a"]),
    "OPS/a.xhtml": xhtml("<h1>Uno</h1><p>Hola.</p><h3>No es capitulo</h3><p>Adios.</p><h2>Dos</h2><p>Fin.</p>"),
})
txt, ch, pa = convert(data)
check("heading fallback", heads(txt) == ["Uno", "Dos"] and "No es capitulo" in txt, txt)

# 3. A big chapter: streamed through many reads, UTF-8 split across pieces
para = "<p>" + "¿Ahí está el pingüino? " * 40 + "</p>"
data = make({
    "META-INF/container.xml": CONTAINER,
    "OPS/book.opf": opf([("n", "nav.xhtml", X, "nav"), ("a", "a.xhtml", X, "")], ["n", "a"]),
    "OPS/nav.xhtml": xhtml('<nav epub:type="landmarks"><a href="a.xhtml">Landmark</a></nav>'
                           '<nav epub:type="toc"><ol><li><a href="a.xhtml">El pingüino</a></li></ol></nav>'),
    "OPS/a.xhtml": xhtml(para * 2000),
})
txt, ch, pa = convert(data)
check("big chapter streamed", pa == 2000 and heads(txt) == ["El pinguino"], (pa, heads(txt)))
check("no broken characters", txt.count("?Ahi esta el pinguino?") == 80000 and "�" not in txt)
check("nav toc preferred over landmarks", "Landmark" not in txt)

# 4. Scanner gives the same result whatever the feed boundaries
html = xhtml('<p class="a">Uno &amp; dos&hellip; <b>tres</b></p><!-- x<y --><p>cuatro &#8212; cinco</p>')
def run(pieces):
    got = []
    x = epub._Xhtml(lambda t, l: got.append(" ".join(epub.unescape(t).split())), lambda a: None, {})
    for p in pieces:
        x.feed(p)
    x.close()
    return got
whole = run([html])
check("scanner whole", whole == ["Uno & dos… tres", "cuatro — cinco"], whole)
for size in (1, 2, 3, 5, 7, 11):
    got = run([html[i:i + size] for i in range(0, len(html), size)])
    check("scanner in %d-char pieces" % size, got == whole, got)

# 5. Errors users can hit
def err(data):
    try:
        convert(data)
    except epub.EpubError as e:
        return str(e)
    return None
check("not a zip", err(b"hello" * 100) == "not a valid EPUB (zip) file")
drm = make({"META-INF/container.xml": CONTAINER,
            "META-INF/encryption.xml": '<encryption><EncryptedData><CipherData>'
            '<CipherReference URI="OPS/a.xhtml"/></CipherData></EncryptedData></encryption>',
            "OPS/book.opf": opf([("a", "a.xhtml", X, "")], ["a"]),
            "OPS/a.xhtml": "garbage"})
check("DRM detected", err(drm) == "this EPUB is DRM-protected", err(drm))
fonts = make({"META-INF/container.xml": CONTAINER,
              "META-INF/encryption.xml": '<encryption><CipherReference URI="OPS/f.otf"/></encryption>',
              "OPS/book.opf": opf([("a", "a.xhtml", X, "")], ["a"]),
              "OPS/a.xhtml": xhtml("<p>Legible.</p>")})
check("font obfuscation is not DRM", err(fonts) is None)
empty = make({"META-INF/container.xml": CONTAINER,
              "OPS/book.opf": opf([("a", "a.xhtml", X, "")], ["a"]),
              "OPS/a.xhtml": xhtml('<img src="cover.jpg"/>')})
check("image-only EPUB", err(empty) == "no readable text in this EPUB", err(empty))

# 6. Cancel
try:
    epub.convert(lambda o, n: data[o:o + n], len(data), lambda b: None, lambda d, t: True)
    check("cancel", False)
except epub.Cancelled:
    check("cancel", True)

# 7. convert_to_file: a card that rejects some appends (busy -> EIO) still
#    ends up with exactly the right text, thanks to the retries
class FakeSD:
    def __init__(self, files, fail_every):
        self.files, self.fail_every, self.calls = files, fail_every, 0
    def get_file_size(self, p): return len(self.files[p])
    def exists(self, p): return p in self.files
    def remove(self, p): del self.files[p]
    def read(self, p, off, n): return bytes(self.files[p][off:off + n])
    def write(self, p, d, ow):
        self.files[p] = bytearray(d); return True
    def open(self, p): return [p, 0]
    def file_seek(self, h, pos): h[1] = pos
    def close(self, h): pass
    def file_write(self, h, d):
        self.calls += 1
        f = self.files[h[0]]
        if self.calls % self.fail_every == 0:
            f[h[1]:h[1] + len(d) // 2] = d[:len(d) // 2]   # half-written, then EIO
            h[1] += len(d) // 2
            raise OSError(5)
        f[h[1]:h[1] + len(d)] = d
        h[1] += len(d)
fake = FakeSD({"books/b.epub": bytearray(data)}, fail_every=4)
ch, pa, n = epub.convert_to_file(fake, "books/b.epub", "books/b.txt", log=lambda m: None)
ref, _, _ = convert(data)
check("retried appends give identical text",
      bytes(fake.files["books/b.txt"]).decode() == ref and n == len(ref.encode()), (n, fake.calls))
fake = FakeSD({"books/b.epub": bytearray(data)}, fail_every=1)
try:
    epub.convert_to_file(fake, "books/b.epub", "books/b.txt", log=lambda m: None)
    check("persistent failure reported", False)
except epub.StepError as e:
    check("persistent failure reported with its step", str(e).startswith("append at"), str(e))

# 8. Optional: real EPUBs vs tools/book2txt.py (ignoring dash style and
#    characters the device font can't draw anyway)
if len(sys.argv) > 1:
    import difflib
    import book2txt

    def norm(s):
        s = s.replace("--", "-").replace("*", "-")
        return " ".join("".join(c for c in s if ord(c) < 128).split())

    for path in sys.argv[1:]:
        data = open(path, "rb").read()
        txt, ch, pa = convert(data)
        ref, _ = book2txt.render(book2txt.read_epub(path), "plain", True, False)
        a = [norm(l) for l in txt.split("\n") if l.strip()]
        b = [norm(l) for l in ref.split("\n") if l.strip()]
        diff = [d for d in difflib.unified_diff(b, a, lineterm="", n=0)
                if d[:1] in "+-" and not d.startswith(("+++", "---"))]
        check("%s: %d chapters, %d paragraphs, %d lines differ from book2txt"
              % (os.path.basename(path)[:40], ch, pa, len(diff)),
              heads(txt) == heads(ref) and len(diff) <= len(a) // 50, diff[:4])

print("OK" if not fails else "%d FAILED" % fails)
sys.exit(1 if fails else 0)
