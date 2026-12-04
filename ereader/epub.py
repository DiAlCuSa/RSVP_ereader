# epub.py - EPUB -> .txt conversion that runs on the device itself.
#
# Hardware-free (like rsvp_engine.py): it reads the EPUB through a
# read(offset, count) callback and writes the text through a write(bytes)
# callback, so it runs unchanged under CPython for tests. rsvp.py wires it to
# the SD card the first time an .epub in books/ is opened.
#
# Same output as tools/book2txt.py's default (plain) format: one paragraph per
# line, a blank line between paragraphs, and chapters from the EPUB's table of
# contents (EPUB 3 nav, else EPUB 2 toc.ncx, else h1/h2 headings) written as
# "# Title" lines, which rsvp_engine.chapter_title() recognizes.
#
# Memory: the zip central directory and the small XML files (container, OPF,
# nav/ncx) are read whole; chapter files are streamed through the inflater
# 2 KB at a time and never held whole. Inflating needs a 32 KB window.

import gc
import time
import rsvp_engine as eng

if not hasattr(time, "sleep_ms"):   # CPython (tests)
    time.sleep_ms = lambda ms: time.sleep(ms / 1000)

try:
    import deflate  # MicroPython
    import io
    _zlib = None
except ImportError:
    deflate = None
    import zlib as _zlib

READ = 2048          # SD read size; see rsvp_engine.SAFE_READ / CLAUDE.md
WINDOW = 32768       # deflate window (wbits=15)
OUT_FLUSH = 1024     # output is written in pieces of about this size (small:
                     # big contiguous blocks are what fail on a fragmented heap)


class EpubError(Exception):
    pass


class Cancelled(Exception):
    pass


# ------------------------------------------------------------------ #
# Zip                                                                  #
# ------------------------------------------------------------------ #
def _u16(b, p):
    return b[p] | (b[p + 1] << 8)

def _u32(b, p):
    return b[p] | (b[p + 1] << 8) | (b[p + 2] << 16) | (b[p + 3] << 24)

def _read_all(read, off, n):
    parts = []
    while n > 0:
        k = min(READ, n)
        d = read(off, k)
        if not d:
            break
        parts.append(d)
        off += len(d)
        n -= len(d)
    return b"".join(parts)


_TEXT_EXT = (".xhtml", ".html", ".htm", ".xml", ".opf", ".ncx")


class Zip:
    """Central-directory index of a zip file read through read(off, n)."""

    def __init__(self, read, size):
        self.read = read
        self.size = size
        self.entries = {}   # name -> (method, csize, usize, local header off)
        # Placeholder for the inflater's 32 KB window, taken while the heap is
        # still unfragmented. MicroPython's GC never compacts, so after many
        # chapters a fresh contiguous 32 KB block may not exist any more even
        # with plenty of free memory; freeing this right before DeflateIO
        # allocates its window hands it that block (see chunks()).
        self.hold = bytearray(WINDOW) if deflate is not None else None
        eocd = None
        for tail in (min(size, 2048), min(size, 65557)):
            buf = _read_all(read, size - tail, tail)
            p = buf.rfind(b"PK\x05\x06")
            if p >= 0 and p + 22 <= len(buf):
                eocd = buf[p:p + 22]
                break
        if eocd is None:
            raise EpubError("not a valid EPUB (zip) file")
        pos = _u32(eocd, 16)
        end = pos + _u32(eocd, 12)
        del buf, eocd
        gc.collect()
        # Walked in READ-sized pieces: a big book's central directory can be
        # tens of KB, too big to want as one contiguous allocation.
        cd = b""
        while True:
            if len(cd) < 46 and pos < end:
                d = read(pos, min(READ, end - pos))
                if not d:
                    break
                pos += len(d)
                cd = cd + d
                continue
            if len(cd) < 46 or cd[:4] != b"PK\x01\x02":
                break
            need = 46 + _u16(cd, 28) + _u16(cd, 30) + _u16(cd, 32)
            while len(cd) < need and pos < end:
                d = read(pos, min(READ, end - pos))
                if not d:
                    break
                pos += len(d)
                cd = cd + d
            if len(cd) < need:
                break
            name = _dec(cd[46:46 + _u16(cd, 28)])
            # Only text files are ever read: skipping images, fonts and CSS
            # keeps this dict small on illustrated books.
            if name.lower().endswith(_TEXT_EXT) or name.startswith("META-INF/"):
                self.entries[name] = (_u16(cd, 10), _u32(cd, 20), _u32(cd, 24), _u32(cd, 42))
            cd = cd[need:]
        gc.collect()

    def _data_off(self, lho):
        h = self.read(lho, 30)
        if len(h) < 30 or h[:4] != b"PK\x03\x04":
            raise EpubError("damaged EPUB")
        return lho + 30 + _u16(h, 26) + _u16(h, 28)

    def chunks(self, name, progress=None):
        """Yields the uncompressed bytes of `name` in pieces. progress(n) is
        called with the compressed bytes consumed so far."""
        method, csize, usize, lho = self.entries[name]
        off = self._data_off(lho)
        if method == 0:
            done = 0
            while done < csize:
                d = self.read(off + done, min(READ, csize - done))
                if not d:
                    break
                done += len(d)
                if progress:
                    progress(done)
                yield d
            return
        if method != 8:
            raise EpubError("unsupported compression in EPUB")
        if _zlib is not None:  # CPython
            z = _zlib.decompressobj(-15)
            done = 0
            while done < csize:
                d = self.read(off + done, min(READ, csize - done))
                if not d:
                    break
                done += len(d)
                out = z.decompress(d)
                if progress:
                    progress(done)
                if out:
                    yield out
            out = z.flush()
            if out:
                yield out
            return
        # MicroPython: deflate.DeflateIO over the SD data. wbits must be 15:
        # its default for RAW is a 256-byte window, too small for EPUBs.
        src = _Source(self.read, off, csize)
        self.hold = None
        gc.collect()
        d = deflate.DeflateIO(src, deflate.RAW, 15)
        while True:
            out = d.read(READ)
            if not out:
                break
            if progress:
                progress(src.done)
            yield out
        d = out = src = None
        gc.collect()
        self.hold = bytearray(WINDOW)   # take the freed window block back


if deflate is not None:
    class _Source(io.IOBase):
        """A compressed zip entry on SD as a readable stream for DeflateIO.
        DeflateIO pulls its input ONE BYTE per readinto() call, and every
        sd.read() reopens the file and walks its cluster chain, so reads go
        through a READ-sized buffer: without it a 400 KB book took ~100,000
        SD reads (the "stuck on Preparing book" seen on hardware)."""

        def __init__(self, read, off, n):
            self.r = read
            self.off = off
            self.n = n
            self.done = 0      # compressed bytes fetched from SD so far
            self.b = b""
            self.pos = 0

        def readinto(self, buf):
            b = self.b
            pos = self.pos
            if pos >= len(b):
                k = min(READ, self.n - self.done)
                if k <= 0:
                    return 0
                b = self.r(self.off + self.done, k)
                if not b:
                    return 0
                self.b = b
                self.done += len(b)
                pos = 0
            k = min(len(buf), len(b) - pos)
            if k == 1:
                buf[0] = b[pos]
            else:
                buf[:k] = b[pos:pos + k]
            self.pos = pos + k
            return k


# ------------------------------------------------------------------ #
# Tiny tag scanner (no xml / html.parser on MicroPython)               #
# ------------------------------------------------------------------ #
_ENTITIES = {
    "amp": "&", "lt": "<", "gt": ">", "quot": '"', "apos": "'", "nbsp": " ",
    "mdash": "—", "ndash": "–", "hellip": "…", "shy": "",
    "laquo": "«", "raquo": "»", "lsquo": "‘", "rsquo": "’",
    "ldquo": "“", "rdquo": "”", "sbquo": "‚", "bdquo": "„",
    "iexcl": "¡", "iquest": "¿", "middot": "·", "bull": "•",
    "copy": "(c)", "reg": "(R)", "deg": "°", "thinsp": " ", "ensp": " ",
    "emsp": " ", "zwnj": "", "zwj": "",
    "aacute": "á", "eacute": "é", "iacute": "í", "oacute": "ó",
    "uacute": "ú", "Aacute": "Á", "Eacute": "É", "Iacute": "Í",
    "Oacute": "Ó", "Uacute": "Ú", "ntilde": "ñ", "Ntilde": "Ñ",
    "uuml": "ü", "Uuml": "Ü", "ccedil": "ç", "Ccedil": "Ç",
    "agrave": "à", "egrave": "è", "ograve": "ò", "ouml": "ö",
    "auml": "ä", "szlig": "ß",
}

def unescape(s):
    if "&" not in s:
        return s
    out = []
    i = 0
    n = len(s)
    while i < n:
        j = s.find("&", i)
        if j < 0:
            out.append(s[i:])
            break
        out.append(s[i:j])
        k = s.find(";", j + 1, j + 12)
        if k < 0:
            out.append("&")
            i = j + 1
            continue
        name = s[j + 1:k]
        rep = None
        if name[:1] == "#":
            try:
                cp = int(name[2:], 16) if name[1:2] in ("x", "X") else int(name[1:])
                rep = chr(cp)
            except (ValueError, OverflowError):
                rep = None
        else:
            rep = _ENTITIES.get(name)
        if rep is None:
            out.append(s[j:k + 1])
        else:
            out.append(rep)
        i = k + 1
    return "".join(out)

def attrs(s):
    """Attributes of a tag body ('a href="x" id=y'): {lowercase name: value}."""
    d = {}
    n = len(s)
    i = 0
    while i < n and s[i] not in " \t\r\n/":
        i += 1  # skip the tag name
    while i < n:
        while i < n and s[i] in " \t\r\n/":
            i += 1
        st = i
        while i < n and s[i] not in "= \t\r\n/":
            i += 1
        key = s[st:i].lower()
        while i < n and s[i] in " \t\r\n":
            i += 1
        val = ""
        if i < n and s[i] == "=":
            i += 1
            while i < n and s[i] in " \t\r\n":
                i += 1
            if i < n and s[i] in "\"'":
                q = s[i]
                e = s.find(q, i + 1)
                if e < 0:
                    e = n
                val = s[i + 1:e]
                i = e + 1
            else:
                st = i
                while i < n and s[i] not in " \t\r\n>":
                    i += 1
                val = s[st:i]
        if key:
            d[key] = unescape(val)
        elif i < n:
            i += 1
    return d

def tag_name(body):
    """'/opf:item x="1"' -> ('item', True)."""
    end = body[:1] == "/"
    if end:
        body = body[1:]
    i = 0
    n = len(body)
    while i < n and body[i] not in " \t\r\n/>":
        i += 1
    name = body[:i].lower()
    c = name.rfind(":")
    if c >= 0:
        name = name[c + 1:]
    return name, end


class Scanner:
    """Streaming tag/text splitter. feed() text in any pieces; calls
    on_text(str) and on_tag(body) (body = what's between < and >)."""

    def __init__(self, on_text, on_tag):
        self.on_text = on_text
        self.on_tag = on_tag
        self.buf = ""

    def feed(self, s):
        buf = self.buf + s if self.buf else s
        i = 0
        n = len(buf)
        while i < n:
            j = buf.find("<", i)
            if j < 0:
                text = buf[i:]
                amp = text.rfind("&")
                if amp >= 0 and len(text) - amp < 12 and ";" not in text[amp:]:
                    self.on_text(text[:amp])   # entity may continue in the
                    i += amp                   # next piece: keep it
                else:
                    self.on_text(text)
                    i = n
                break
            if j > i:
                self.on_text(buf[i:j])
            if buf.startswith("<!--", j):
                k = buf.find("-->", j + 4)
                if k < 0:
                    i = j
                    break
                i = k + 3
                continue
            if buf.startswith("<![CDATA[", j):
                k = buf.find("]]>", j + 9)
                if k < 0:
                    i = j
                    break
                self.on_text(buf[j + 9:k].replace("&", "&amp;"))
                i = k + 3
                continue
            k = buf.find(">", j + 1)
            if k < 0:
                i = j
                break
            self.on_tag(buf[j + 1:k])
            i = k + 1
        self.buf = buf[i:] if i < n else ""
        if len(self.buf) > 16384:   # a stray "<" with no ">": treat as text
            self.on_text(self.buf)
            self.buf = ""

    def close(self):
        if self.buf:
            self.on_text(self.buf)
            self.buf = ""


def _dec(b):
    # EPUB text is UTF-8 by spec; the native decoder is far faster and
    # lighter than rsvp_engine's per-character fallback.
    try:
        return b.decode("utf-8")
    except Exception:
        return eng.decode_book_bytes(b)

_AMAP = list(eng._ASCII_MAP.items())

def _ascii(t):
    """rsvp_engine.to_ascii without its per-character list, which on a long
    paragraph is a big allocation that fragments the device's heap: one
    native replace() per accented character actually present."""
    if len(t) == len(t.encode()):
        return t
    for k, v in _AMAP:
        if k in t:
            t = t.replace(k, v)
    return t

def stream(zipf, name, feed, progress=None):
    """Feeds the text of zip entry `name` to feed(str) in pieces, never
    splitting a UTF-8 character."""
    carry = b""
    for data in zipf.chunks(name, progress):
        if carry:
            data = carry + data
        k = eng.utf8_safe_len(data)
        carry = data[k:]
        if k:
            feed(_dec(data[:k]))
    if carry:
        feed(_dec(carry))

def scan_entry(zipf, name, on_text, on_tag):
    if name not in zipf.entries:
        raise EpubError("damaged EPUB (missing " + name[-30:] + ")")
    sc = Scanner(on_text, on_tag)
    stream(zipf, name, sc.feed)
    sc.close()


# ------------------------------------------------------------------ #
# Paths                                                                #
# ------------------------------------------------------------------ #
def unquote(s):
    if "%" not in s:
        return s
    out = bytearray()
    i = 0
    b = s.encode()
    n = len(b)
    while i < n:
        if b[i] == 37 and i + 2 < n:  # '%'
            try:
                out.append(int(bytes(b[i + 1:i + 3]).decode(), 16))
                i += 3
                continue
            except ValueError:
                pass
        out.append(b[i])
        i += 1
    return eng.decode_book_bytes(bytes(out))

def dirname(path):
    k = path.rfind("/")
    return path[:k] if k >= 0 else ""

def join(base, href):
    """Resolve `href` (url-encoded, may have #frag) against directory `base`.
    Returns (path, fragment)."""
    href = unquote(href)
    k = href.find("#")
    frag = ""
    if k >= 0:
        frag = href[k + 1:]
        href = href[:k]
    if not href:
        return "", frag
    parts = [] if href.startswith("/") or not base else base.split("/")
    for seg in href.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            if parts:
                parts.pop()
        else:
            parts.append(seg)
    return "/".join(parts), frag


# ------------------------------------------------------------------ #
# EPUB structure                                                       #
# ------------------------------------------------------------------ #
def _opf_path(zipf):
    found = []
    def tag(body):
        name, end = tag_name(body)
        if not end and name == "rootfile" and not found:
            p = attrs(body).get("full-path")
            if p:
                found.append(p)
    scan_entry(zipf, "META-INF/container.xml", lambda t: None, tag)
    if not found:
        raise EpubError("damaged EPUB (no content file)")
    return found[0]

def _check_drm(zipf):
    if "META-INF/rights.xml" in zipf.entries:
        raise EpubError("this EPUB is DRM-protected")
    if "META-INF/encryption.xml" not in zipf.entries:
        return
    # Font obfuscation also lives in encryption.xml and is harmless; only
    # encrypted text files mean DRM.
    bad = []
    def tag(body):
        name, end = tag_name(body)
        if not end and name == "cipherreference":
            uri = attrs(body).get("uri", "").lower()
            if uri.endswith("html") or uri.endswith("htm"):
                bad.append(uri)
    scan_entry(zipf, "META-INF/encryption.xml", lambda t: None, tag)
    if bad:
        raise EpubError("this EPUB is DRM-protected")

def _parse_opf(zipf, opf_path):
    opf_dir = dirname(opf_path)
    manifest = {}
    spine = []
    toc_id = [None]
    def tag(body):
        name, end = tag_name(body)
        if end:
            return
        if name == "item":
            a = attrs(body)
            mtype = a.get("media-type", "")
            # Images, fonts and CSS are never read: not keeping them holds
            # this dict small on illustrated books (hundreds of items).
            if "html" not in mtype and "dtbncx" not in mtype:
                return
            path, _ = join(opf_dir, a.get("href", ""))
            manifest[a.get("id", "")] = (path, mtype, a.get("properties", ""))
        elif name == "itemref":
            a = attrs(body)
            if a.get("linear", "yes") != "no":
                spine.append(a.get("idref", ""))
        elif name == "spine":
            toc_id[0] = attrs(body).get("toc")
    scan_entry(zipf, opf_path, lambda t: None, tag)
    return manifest, [manifest[i] for i in spine if i in manifest], toc_id[0]

def _clean(s):
    """Entities decoded, ASCII, whitespace runs collapsed to one space.
    To ASCII first: the map turns nbsp/thin/em spaces into plain ones. Done
    with native replace() rather than " ".join(s.split()): on a long
    paragraph that list of words is a big allocation on the device."""
    s = _ascii(unescape(s))
    for ws in ("\r", "\n", "\t", "\x0b", "\x0c"):
        if ws in s:
            s = s.replace(ws, " ")
    while "  " in s:
        s = s.replace("  ", " ")
    return s.strip()

def _toc(zipf, manifest, toc_id):
    """[(path, fragment, title)] from the EPUB 3 nav, else the EPUB 2 ncx."""
    entries = []
    nav = None
    for path, mtype, props in manifest.values():
        if "nav" in props.split():
            nav = path
            break
    if nav and nav in zipf.entries:
        base = dirname(nav)
        st = {"depth": 0, "in": False, "found": False, "href": None, "buf": []}
        firsts = []   # links of the first <nav>, used if none is type="toc"

        def tag(body):
            name, end = tag_name(body)
            if name == "nav":
                if end:
                    st["in"] = False
                    st["depth"] += 1
                else:
                    t = attrs(body).get("epub:type", "")
                    if "toc" in t.split() and not st["found"]:
                        st["in"] = True
                        st["found"] = True
                        del entries[:]
                    elif st["depth"] == 0 and not st["found"]:
                        st["in"] = "first"
            elif name == "a":
                if not end:
                    href = attrs(body).get("href")
                    st["href"] = href
                    st["buf"] = []
                elif st["href"] is not None:
                    title = _clean("".join(st["buf"]))
                    if title and st["in"]:
                        path, frag = join(base, st["href"])
                        (entries if st["in"] is True else firsts).append((path, frag, title))
                    st["href"] = None

        def text(t):
            if st["href"] is not None:
                st["buf"].append(t)

        scan_entry(zipf, nav, text, tag)
        if not entries:
            entries = firsts
    if not entries:
        ncx = manifest.get(toc_id) if toc_id else None
        if not ncx:
            for item in manifest.values():
                if item[1] == "application/x-dtbncx+xml":
                    ncx = item
                    break
        if ncx and ncx[0] in zipf.entries:
            base = dirname(ncx[0])
            st = {"label": "", "in_text": False, "buf": []}

            def tag(body):
                name, end = tag_name(body)
                if name == "navpoint" and not end:
                    st["label"] = ""
                elif name == "text":
                    if not end:
                        st["in_text"] = True
                        st["buf"] = []
                    else:
                        st["in_text"] = False
                        if not st["label"]:
                            st["label"] = _clean("".join(st["buf"]))
                elif name == "content" and not end:
                    src = attrs(body).get("src")
                    if src and st["label"]:
                        path, frag = join(base, src)
                        entries.append((path, frag, st["label"]))

            def text(t):
                if st["in_text"]:
                    st["buf"].append(t)

            scan_entry(zipf, ncx[0], text, tag)
    return entries


# ------------------------------------------------------------------ #
# XHTML -> paragraphs                                                  #
# ------------------------------------------------------------------ #
_BLOCK = ("p", "div", "section", "article", "aside", "blockquote", "li", "ul",
          "ol", "dd", "dt", "dl", "tr", "table", "pre", "figure", "figcaption",
          "header", "footer", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "body",
          "td", "th", "nav", "main")
_SKIP = ("script", "style", "head", "svg", "math", "sup", "rt", "rp", "title")
_VOID = ("br", "img", "hr", "meta", "link", "input", "wbr", "col", "area",
         "base", "source", "image")
_HEAD = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}


class _Xhtml:
    """Streams one chapter file into on_para(text, heading_level) and
    on_anchor(id) calls, in document order."""

    def __init__(self, on_para, on_anchor, anchors):
        self.on_para = on_para
        self.on_anchor = on_anchor
        self.anchors = anchors   # ids the table of contents points at
        self.buf = []
        self.skip = 0
        self.heading = 0
        self.stack = []
        self.sc = Scanner(self.text, self.tag)

    def flush(self):
        if self.buf:
            t = "".join(self.buf)
            self.buf = []
            if t.strip():
                self.on_para(t, self.heading)

    def text(self, t):
        if not self.skip and t:
            self.buf.append(t)

    def tag(self, body):
        if body[:1] in ("!", "?"):
            return
        name, end = tag_name(body)
        if end:
            self.end(name)
            return
        selfclose = body.endswith("/")
        # Attribute parsing is the slow part on the device: only do it when
        # the tag can matter (a chapter anchor id, or a footnote marker).
        need = "noteref" in body or (self.anchors and ("id=" in body or "name=" in body))
        a = attrs(body) if need else {}
        et = a.get("epub:type", "") + " " + a.get("role", "")
        if self.skip or name in _SKIP or "noteref" in et:
            if name not in _VOID and not selfclose:
                self.stack.append((name, True))
                self.skip += 1
            return
        if name in _BLOCK:
            self.flush()
            if name in _HEAD:
                self.heading = _HEAD[name]
        elif name == "br":
            self.buf.append(" ")
        for key in ("id", "name"):
            v = a.get(key)
            if v and v in self.anchors:
                # Only a chapter anchor ends the paragraph; other ids
                # (very common on inline spans) must not split it.
                self.flush()
                self.on_anchor(v)
        if name not in _VOID:
            self.stack.append((name, False))
            if selfclose:
                self.end(name)

    def end(self, name):
        found = False
        for t, _ in self.stack:
            if t == name:
                found = True
                break
        if not found:
            return
        while self.stack:
            t, skipped = self.stack.pop()
            if skipped:
                self.skip -= 1
            elif t in _BLOCK:
                self.flush()
                if t in _HEAD:
                    self.heading = 0
            if t == name:
                break

    def feed(self, s):
        self.sc.feed(s)

    def close(self):
        self.sc.close()
        self.flush()


# ------------------------------------------------------------------ #
# Output                                                               #
# ------------------------------------------------------------------ #
def _key(s):
    out = []
    for c in s.lower():
        out.append(c if eng.is_word_char(c) else " ")
    return " ".join("".join(out).split())


class _Out:
    """Writes paragraphs/chapters like book2txt's plain format: empty
    chapters followed by another chapter collapse into the last one, and a
    short paragraph that just repeats the chapter title is dropped."""

    def __init__(self, write):
        self.write = write
        self.parts = []
        self.size = 0
        self.pending = None
        self.dedupe = None
        self.chapters = 0
        self.paras = 0

    def _emit(self, s):
        self.parts.append(s)
        self.size += len(s)
        if self.size >= OUT_FLUSH:
            self.flush()

    def flush(self):
        if self.parts:
            self.write("".join(self.parts).encode("utf-8"))
            self.parts = []
            self.size = 0

    def chapter(self, title):
        t = _clean(title)
        if t:
            self.pending = t[:62]

    def para(self, text):
        t = _clean(text)
        if not eng.has_word_char(t):
            return
        while "...." in t:
            t = t.replace("....", "...")
        if self.pending is not None:
            self._emit("# " + self.pending + "\n\n")
            self.dedupe = _key(self.pending)
            self.pending = None
            self.chapters += 1
        if self.dedupe is not None:
            if len(t) <= 80:
                k = _key(t)
                if k and k in self.dedupe:
                    return
            self.dedupe = None
        self._emit(t + "\n\n")
        self.paras += 1


# ------------------------------------------------------------------ #
# Entry point                                                          #
# ------------------------------------------------------------------ #
def convert(read, size, write, progress=None):
    """Converts the EPUB read through read(offset, count) (`size` bytes) to
    text passed to write(bytes) in pieces. progress(done, total), if given,
    is called now and then; returning True cancels (raises Cancelled).
    Returns (chapters, paragraphs). Raises EpubError with a short,
    user-facing message on a bad/DRM EPUB."""
    zipf = Zip(read, size)
    _check_drm(zipf)
    manifest, spine, toc_id = _parse_opf(zipf, _opf_path(zipf))
    toc = _toc(zipf, manifest, toc_id)
    by_file = {}
    for path, frag, title in toc:
        if path not in by_file:
            by_file[path] = []
        by_file[path].append((frag, title))
    gc.collect()

    docs = []
    for path, mtype, props in spine:
        if "nav" in props.split() or path not in zipf.entries:
            continue
        docs.append(path)
    total = 0
    for p in docs:
        total += zipf.entries[p][1]
    total = max(1, total)

    out = _Out(write)
    has_toc = bool(toc)
    done_before = [0]

    for path in docs:
        pending = by_file.get(path, [])
        for frag, title in pending:
            if not frag:
                out.chapter(title)
        anchors = {}
        for frag, title in pending:
            if frag:
                if frag not in anchors:
                    anchors[frag] = []
                anchors[frag].append(title)

        def on_anchor(aid, anchors=anchors):
            titles = anchors.pop(aid, None)
            if titles:
                for t in titles:
                    out.chapter(t)

        def on_para(text, level):
            if not has_toc and level and level <= 2:
                out.chapter(text)
            else:
                out.para(text)

        x = _Xhtml(on_para, on_anchor, anchors)

        def prog(n):
            if progress and progress(done_before[0] + n, total):
                raise Cancelled()

        stream(zipf, path, x.feed, prog)
        x.close()
        for titles in anchors.values():   # anchors we never saw
            for t in titles:
                out.chapter(t)
        done_before[0] += zipf.entries[path][1]
        gc.collect()

    out.flush()
    if not out.paras:
        raise EpubError("no readable text in this EPUB")
    return out.chapters, out.paras


# ------------------------------------------------------------------ #
# EPUB on SD -> .txt on SD (shared by rsvp.py and tools/epub_debug.py)  #
# ------------------------------------------------------------------ #
class StepError(Exception):
    """A failure in one of convert_to_file's SD steps; str() names the
    step and the original error, for the on-screen message and logs."""


def convert_to_file(sd, src, dst, progress=None, log=print):
    """Converts EPUB `src` to text file `dst` (both SD paths, via the
    waveshare_sd module `sd`). Returns (chapters, paragraphs, bytes).
    The first piece creates the file with sd.write() (the call that saves
    positions and settings, proven on hardware); the rest is appended
    through a file handle, which needs firmware with FILE_HANDLES_OK."""
    step = ["start"]
    written = [0]
    handle = [None]

    def write(data):
        if written[0] == 0:
            step[0] = "create text file"
            if not sd.write(dst, data, True):
                raise OSError("sd.write returned False")
        else:
            if handle[0] is None:
                step[0] = "open text file"
                handle[0] = sd.open(dst)
                step[0] = "seek in text file"
                sd.file_seek(handle[0], written[0])
            step[0] = "append at %d" % written[0]
            # A busy card can reject a write (EIO); rewriting the same bytes
            # at the same position is harmless, so retry a couple of times.
            for attempt in range(3):
                try:
                    if attempt:
                        time.sleep_ms(100 * attempt)
                        sd.file_seek(handle[0], written[0])
                    sd.file_write(handle[0], data)
                    break
                except OSError as e:
                    log("convert_to_file: append at %d failed (try %d): %r"
                        % (written[0], attempt + 1, e))
                    if attempt == 2:
                        raise
        written[0] += len(data)
        step[0] = "convert"

    try:
        step[0] = "file size"
        size = sd.get_file_size(src)
        if sd.exists(dst):
            step[0] = "remove old text file"
            sd.remove(dst)
        step[0] = "convert"
        ch, pa = convert(lambda off, n: sd.read(src, off, n), size, write, progress)
        if handle[0] is not None:
            step[0] = "close text file"
            sd.close(handle[0])
            handle[0] = None
        step[0] = "check size"
        on_card = sd.get_file_size(dst)
        if on_card != written[0]:
            raise OSError("%d bytes written but %d on the card" % (written[0], on_card))
        return ch, pa, written[0]
    except (EpubError, Cancelled, MemoryError):
        raise
    except Exception as e:
        log("convert_to_file: failed at step '%s' after %d bytes: %r" % (step[0], written[0], e))
        raise StepError("%s: %s" % (step[0], repr(e)))
    finally:
        if handle[0] is not None:
            try:
                sd.close(handle[0])
            except Exception:
                pass
