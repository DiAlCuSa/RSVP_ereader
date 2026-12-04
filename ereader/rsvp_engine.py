# rsvp_engine.py - display/hardware-agnostic reading engine for rsvp.py.
#
# Ported from the RSVP Nano firmware's reading engine (see
# RSVP_Nano_Reading_Engine_Port_Guide_MicroPython.md): text normalization,
# tokenizing, focus letter (ORP), per-word timing, sentence detection and
# page layout -- plus `Book`, a streaming, windowed, checkpointed word source
# over a book file on SD that replaces the old forward-only `_WordStream`.
#
# Nothing in here imports a hardware module: `Book` takes the SD read
# function as a parameter, so this whole file runs unchanged under CPython
# for off-device testing (`python3 -I tools/test_engine.py`).

# ------------------------------------------------------------------ #
# Text normalization                                                   #
# ------------------------------------------------------------------ #
# The built-in framebuf 8x8 font only has ASCII glyphs, so book text is
# transliterated right after decoding. Covers Spanish fully (the original
# reason this exists), plus the common Western-European accents and the
# typographic punctuation (curly quotes, dashes, ellipsis, nbsp) that
# otherwise reached the font untranslated and rendered blank.
# Em/en dashes map to "--" (not "-") so the tokenizer splits them out as
# their own "-" token instead of mistaking "palabra-dijo" for a hyphenated
# word.
_ASCII_MAP = {
    "á": "a", "é": "e", "í": "i", "ó": "o", "ú": "u",
    "Á": "A", "É": "E", "Í": "I", "Ó": "O", "Ú": "U",
    "à": "a", "è": "e", "ì": "i", "ò": "o", "ù": "u",
    "À": "A", "È": "E", "Ì": "I", "Ò": "O", "Ù": "U",
    "â": "a", "ê": "e", "î": "i", "ô": "o", "û": "u",
    "ä": "a", "ë": "e", "ï": "i", "ö": "o", "ü": "u",
    "Ä": "A", "Ë": "E", "Ï": "I", "Ö": "O", "Ü": "U",
    "ã": "a", "õ": "o", "å": "a", "ø": "o", "ý": "y", "ÿ": "y",
    "ñ": "n", "Ñ": "N", "ç": "c", "Ç": "C",
    "æ": "ae", "œ": "oe", "Æ": "AE", "Œ": "OE", "ß": "ss",
    "¿": "?", "¡": "!",
    "‘": "'", "’": "'", "‚": "'", "‛": "'",
    "“": '"', "”": '"', "„": '"', "«": '"', "»": '"',
    "‹": "'", "›": "'",
    "—": "--", "–": "--", "―": "--", "‒": "-",
    "‐": "-", "‑": "-",
    "…": "...",
    " ": " ", " ": " ", " ": " ", " ": " ",
    "​": "", "﻿": "", "­": "",
    "ﬁ": "fi", "ﬂ": "fl",
    "·": ".", "•": "*",
}

def to_ascii(text):
    m = _ASCII_MAP
    out = []
    for ch in text:
        if ch < "\x80":
            out.append(ch)
        else:
            out.append(m.get(ch, ch))
    return "".join(out)

# Book files may be UTF-8, Latin-1/Windows-1252, or a mix -- decoded with a
# byte-level scan that doesn't depend on MicroPython's (lax) UTF-8 error
# detection. See CLAUDE.md, "Spanish/accented-character support".
def utf8_seq_len(b0):
    if b0 & 0x80 == 0:
        return 1
    if b0 & 0xE0 == 0xC0:
        return 2
    if b0 & 0xF0 == 0xE0:
        return 3
    if b0 & 0xF8 == 0xF0:
        return 4
    return 0

def decode_book_bytes(data):
    out = []
    i = 0
    n = len(data)
    while i < n:
        b0 = data[i]
        seq_len = utf8_seq_len(b0)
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
        out.append(chr(b0))
        i += 1
    return "".join(out)

def utf8_safe_len(data):
    """Length of `data` with any UTF-8 sequence cut off by the end of the
    buffer removed, so a multi-byte character split across two SD chunks is
    read whole by the next chunk instead of rendering as junk (the stray
    `\\xa9` seen on 2026-08-04). A Latin-1 byte that merely looks like a
    lead byte is just deferred one chunk -- it decodes the same either way."""
    n = len(data)
    for back in range(1, 4):
        if back > n:
            break
        b = data[n - back]
        if b & 0xC0 == 0x80:
            continue  # continuation byte, keep looking for its lead byte
        need = utf8_seq_len(b)
        if need > back:
            return n - back
        return n
    return n

# ------------------------------------------------------------------ #
# Character classes                                                    #
# ------------------------------------------------------------------ #
# MicroPython's isalpha()/isupper() are ASCII-only, which is fine here
# because text has already been through to_ascii().
def is_word_char(c):
    return c.isalpha() or c.isdigit()

def has_word_char(w):
    for c in w:
        if c.isalpha() or c.isdigit():
            return True
    return False

def readable_len(w):
    n = 0
    for c in w:
        if c.isalpha() or c.isdigit():
            n += 1
    return n

# ------------------------------------------------------------------ #
# Tokenizer                                                            #
# ------------------------------------------------------------------ #
def _split_dashes(tok):
    """A single hyphen between two word characters stays inside the word
    ("well-known"); anything else ("--", leading/trailing "-", " - ")
    becomes its own "-" token, runs collapsed to one."""
    if "-" not in tok:
        return (tok,)
    parts = []
    cur = ""
    i = 0
    n = len(tok)
    while i < n:
        c = tok[i]
        if c == "-":
            j = i
            while j < n and tok[j] == "-":
                j += 1
            if (j - i == 1 and i > 0 and j < n
                    and is_word_char(tok[i - 1]) and is_word_char(tok[j])):
                cur += c
            else:
                if cur:
                    parts.append(cur)
                    cur = ""
                parts.append("-")
            i = j
        else:
            cur += c
            i += 1
    if cur:
        parts.append(cur)
    return parts

def tokenize_line(line):
    """Splits one line of (already ASCII-normalized) text into display
    tokens. Punctuation-only fragments are never shown alone: they attach
    to the previous token ("wait ..." -> "wait...") or, at the start of a
    line, to the next one."""
    out = []
    carry = ""
    for raw in line.split():
        for tok in _split_dashes(raw):
            if tok == "-":
                out.append("-")
                continue
            if not has_word_char(tok):
                if out:
                    out[-1] += tok
                else:
                    carry += tok
                continue
            if carry:
                tok = carry + tok
                carry = ""
            out.append(tok)
    if carry:
        out.append(carry)
    for k, tok in enumerate(out):
        if "...." in tok:
            while "...." in tok:
                tok = tok.replace("....", "...")
            out[k] = tok
    return out

# ------------------------------------------------------------------ #
# Chapter headings                                                     #
# ------------------------------------------------------------------ #
_CHAPTER_WORDS = ("chapter", "part", "book", "capitulo", "parte", "libro")
_SOLO_HEADINGS = ("prologue", "epilogue", "prologo", "epilogo",
                  "interlude", "interludio", "introduction", "introduccion")
_NUMBER_WORDS = (
    "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
    "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen",
    "seventeen", "eighteen", "nineteen", "twenty", "thirty", "forty",
    "fifty", "first", "second", "third", "last", "final",
    "uno", "una", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho",
    "nueve", "diez", "once", "doce", "trece", "catorce", "quince",
    "dieciseis", "diecisiete", "dieciocho", "diecinueve", "veinte",
    "primero", "primera", "segundo", "segunda", "tercero", "tercera",
    "ultimo", "ultima")

def _is_ordinal(tok):
    t = tok.rstrip(".:,-").lower()
    if not t:
        return False
    if t.isdigit():
        return True
    for c in t:
        if c not in "ivxlcdm":
            break
    else:
        return True
    return t in _NUMBER_WORDS

def chapter_title(line):
    """Title string if `line` (stripped, ASCII) looks like a chapter heading,
    else None. Stricter than the guide's plain "short line starting with
    Chapter/Part/Book" rule, which misfires on short dialogue lines like
    "Part of me knew." in one-line-per-paragraph books: the keyword must be
    followed by a number, roman numeral or number word."""
    if len(line) > 64:
        return None
    if line[0] == "#":
        t = line.lstrip("#").strip()
        return t or None
    parts = line.split()
    first = parts[0].rstrip(".:").lower()
    if first in _SOLO_HEADINGS and len(parts) <= 4:
        return line
    if first in _CHAPTER_WORDS and len(parts) >= 2 and _is_ordinal(parts[1]):
        return line
    return None

# ------------------------------------------------------------------ #
# Focus letter (ORP)                                                   #
# ------------------------------------------------------------------ #
def focus_index(word):
    """Character index of the focus letter. Counts only letters/digits, so
    punctuation doesn't shift it: 1 -> 1st, 2-5 -> 2nd, 6-9 -> 3rd,
    10-13 -> 4th, 14+ -> 5th readable character."""
    n = readable_len(word)
    if n == 0:
        return 0
    ordinal = 0 if n <= 1 else 1 if n <= 5 else 2 if n <= 9 else 3 if n <= 13 else 4
    k = 0
    for i, c in enumerate(word):
        if c.isalpha() or c.isdigit():
            if k == ordinal:
                return i
            k += 1
    return 0

# ------------------------------------------------------------------ #
# Timing                                                               #
# ------------------------------------------------------------------ #
VOWELS = "aeiouy"
JOINERS = "-/_"
TECH = "-/_.+\\"
CLOSERS = "\"')]}"
ABBREV = ("mr.", "mrs.", "ms.", "dr.", "prof.", "sr.", "jr.", "st.", "vs.",
          "etc.", "e.g.", "i.e.", "cf.", "no.", "fig.", "eq.", "inc.", "ltd.",
          "co.", "dept.", "mt.", "ft.",
          # Spanish
          "sra.", "srta.", "dra.", "ud.", "uds.", "pag.", "num.", "tel.")
PUNCT_PCT = {",": 45, "-": 60, ";": 80, ":": 80, "!": 150, "?": 150}

# Per-bonus delay (ms per 100%) in "fixed" pacing mode -- the guide's default.
PACING_MS = 200

def _connectors(word, chars):
    n = 0
    for i in range(1, len(word) - 1):
        if word[i] in chars and is_word_char(word[i - 1]) and is_word_char(word[i + 1]):
            n += 1
    return n

def _syllables(word):
    groups = 0
    letters = 0
    prev_v = False
    prev_l = ""
    last_l = ""
    for c in word:
        if not c.isalpha():
            prev_v = False
            continue
        letters += 1
        lc = c.lower()
        prev_l = last_l
        last_l = lc
        v = lc in VOWELS
        if v and not prev_v:
            groups += 1
        prev_v = v
    if groups > 1 and letters > 3 and last_l == "e" and prev_l not in ("l", "y"):
        groups -= 1
    if groups == 0 and letters > 0:
        groups = 1
    return groups

def length_pct(word):
    n = readable_len(word)
    if n == 0:
        return 0
    p = 0
    if n > 6:
        p += (n - 6) * 6
    if n > 10:
        p += (n - 10) * 9
    if n > 14:
        p += (n - 14) * 12
    j = _connectors(word, JOINERS)
    if j:
        p += j * 14
        if n >= 10:
            p += 18
    t = _connectors(word, TECH)
    if t > j:
        p += (t - j) * 8
    return min(170, p)

def complexity_pct(word):
    p = 0
    s = _syllables(word)
    if s > 2:
        p += min(50, (s - 2) * 10)
    letters = digits = upper = 0
    for c in word:
        if c.isalpha():
            letters += 1
            if c.isupper():
                upper += 1
        elif c.isdigit():
            digits += 1
    if letters and digits:
        p += 22
    elif digits >= 3:
        p += 10
    if upper >= 2 and upper == letters:
        p += 14
    t = _connectors(word, TECH)
    if t >= 2:
        p += (t - 1) * 12
    return min(85, p)

def _strip_closers(word):
    return word.rstrip(CLOSERS)

def _starts_lower(word):
    for c in word:
        if c.isalpha():
            return c.islower()
    return False

def is_abbreviation(word, next_lower):
    core = _strip_closers(word)
    if core.lower() in ABBREV:
        return True
    if not core.endswith("."):
        return False
    parts = core.split(".")
    if len(parts) >= 3 and parts[-1] == "":
        ok = True
        for x in parts[:-1]:
            if len(x) != 1 or not x.isalpha():
                ok = False
                break
        if ok:
            return True  # dotted initialism like U.S.
    n = readable_len(core)
    return n <= 2 or (next_lower and n <= 4)

def punct_pct(word, next_lower):
    w = _strip_closers(word)
    if not w:
        return 0
    if w.endswith("..."):
        return 110
    t = w[-1]
    if t == ".":
        return 0 if is_abbreviation(word, next_lower) else 135
    return PUNCT_PCT.get(t, 0)

def ends_sentence(word, next_word):
    w = _strip_closers(word)
    if not w:
        return False
    t = w[-1]
    if t in "!?":
        return True
    if t != "." or w.endswith("..."):
        return False
    return not is_abbreviation(word, bool(next_word) and _starts_lower(next_word))

def word_duration_ms(word, next_word, wpm, fixed=False):
    """Base 60000/wpm plus length, complexity and punctuation bonuses.
    fixed=False ("Scaled", this app's original behaviour) scales the bonuses
    with the base interval, so pauses shrink at high speed; fixed=True (the
    guide's model) adds bonus% x PACING_MS regardless of speed."""
    base = 60000 // wpm
    if not word:
        return base
    next_lower = bool(next_word) and _starts_lower(next_word)
    pct = length_pct(word) + complexity_pct(word) + punct_pct(word, next_lower)
    if fixed:
        return base + pct * PACING_MS // 100
    return base * (100 + pct) // 100

# ------------------------------------------------------------------ #
# Book: streaming, windowed, checkpointed word source                  #
# ------------------------------------------------------------------ #
PARA = 1  # word starts a paragraph
CHAP = 2  # word starts a chapter heading line

MODE_LINE  = "L"  # every newline starts a paragraph (one line per paragraph)
MODE_BLANK = "B"  # blank lines separate paragraphs (hard-wrapped text)

READ_CHUNK_START = 4096   # see CLAUDE.md "Streaming word reader"
READ_CHUNK_MIN   = 256
# sd.read() copies into a C stack buffer the size of the request, so no
# single read may be large -- metadata files are read in pieces this big.
SAFE_READ = 2048

def _cut_point(text):
    """Index splitting `text` into (tokenize now, carry to next chunk).
    Prefer a newline near the end (keeps short heading lines whole for
    chapter detection, and keeps the carried text <= 100 chars); else the
    last whitespace."""
    nl = text.rfind("\n")
    if nl >= 0 and len(text) - nl <= 100:
        return nl + 1
    i = len(text) - 1
    while i >= 0 and text[i] not in " \t\r\n\f\v":
        i -= 1
    if i < 0:
        return len(text)  # one giant token: take it all
    return i + 1

def tokenize_block(body, at_line_start, prev_blank, mode):
    """Tokenizes `body` (whole lines, except possibly the first, which
    continues a line when not at_line_start, and the last, which may be
    unterminated). Returns (words, flags, headings, at_line_start,
    prev_blank) where headings is [(local_word_index, title)]."""
    words = []
    flags = []
    heads = []
    lines = body.split("\n")
    last = len(lines) - 1
    for k, line in enumerate(lines):
        terminated = k < last
        cont = k == 0 and not at_line_start
        s = line.strip()
        if not s:
            if terminated and not cont:
                prev_blank = True
            continue
        title = None
        new_para = False
        if not cont:
            new_para = mode == MODE_LINE or prev_blank
            title = chapter_title(s)
        toks = tokenize_line(s)
        if toks:
            f = 0
            if new_para or title:
                f |= PARA
            if title:
                f |= CHAP
                heads.append((len(words), title))
            words.extend(toks)
            flags.append(f)
            for _ in range(len(toks) - 1):
                flags.append(0)
        prev_blank = False
    if body:
        at_line_start = body[-1] == "\n"
    return words, flags, heads, at_line_start, prev_blank

def detect_mode(raw):
    """Paragraph convention from the first chunk's raw bytes (native byte
    counts, no decode): hard-wrapped text (short lines with blank lines
    between paragraphs, e.g. Project Gutenberg) vs one line per paragraph."""
    raw = raw.replace(b"\r", b"")
    lines = raw.count(b"\n") + 1
    blanks = raw.count(b"\n\n")
    avg = len(raw) // lines
    return MODE_BLANK if blanks >= 2 and avg < 100 else MODE_LINE

class Book:
    """Words of a book file, addressed by global word index.

    Holds a sliding window of decoded words in RAM (not the whole book) and
    a sorted list of checkpoints -- the exact stream state at the start of
    each chunk read: (word_idx, byte_offset, at_line_start, prev_blank,
    carried_text). Jumping anywhere (rewind, page back, chapter, resume)
    restarts from the nearest checkpoint at or before the target and walks
    at most one chunk, instead of re-reading from byte 0 like the old
    forward-only _WordStream had to.

    Word indices are stable across runs as long as chunks are cut at the
    same places, which holds for every checkpoint recorded here. A rare
    edge case (a punctuation-only token landing exactly at a chunk cut that
    is re-read with a different chunk size after a MemoryError shrink) can
    shift later indices by one word -- harmless for a reading position.
    """
    MAX_WIN = 1800       # words kept in RAM before trimming the front
    BEHIND = 300         # words kept behind `pin` when trimming
    MAX_CKPTS = 400      # past this, every other checkpoint is dropped

    def __init__(self, path, size, read_fn, mode=None, ckpts=None, chapters=None,
                 total=None, log=None):
        self.path = path
        self.size = size
        self._read = read_fn
        self._log = log
        self.chunk = READ_CHUNK_START
        if mode is None:
            first = read_fn(path, 0, min(READ_CHUNK_START, size)) if size else b""
            mode = detect_mode(first or b"")
            first = None
        self.mode = mode
        self.ckpts = list(ckpts) if ckpts else [(0, 0, True, True, "")]
        self.chapters = list(chapters) if chapters else []  # sorted [(word_idx, title)]
        self.pin = 0  # index the reader is at; trimming keeps BEHIND words before it
        self.total = total  # word count, known once EOF has been reached
        # True once every chapter heading is known (full scan done, or the
        # index file loaded) -- reading to EOF from a resumed position isn't
        # enough, since headings before the resume point were never seen.
        self.indexed = total is not None
        self._reset(self.ckpts[0])

    # ---- window management ----
    def _reset(self, ck):
        self.base = ck[0]
        self.next_off = ck[1]
        self.als = ck[2]
        self.pb = ck[3]
        self.pend = ck[4]
        self.words = []
        self.flags = []
        self.eof = False

    def _ckpt_pos(self, widx):
        """Index of the last checkpoint with word_idx <= widx."""
        ck = self.ckpts
        lo, hi = 0, len(ck) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if ck[mid][0] <= widx:
                lo = mid
            else:
                hi = mid - 1
        return lo

    def _add_ckpt(self, ck):
        k = self._ckpt_pos(ck[0])
        if self.ckpts[k][0] == ck[0]:
            return
        self.ckpts.insert(k + 1, ck)
        if len(self.ckpts) > self.MAX_CKPTS:
            self.ckpts = self.ckpts[::2]

    def _add_chapter(self, widx, title):
        ch = self.chapters
        k = len(ch)
        while k > 0 and ch[k - 1][0] > widx:
            k -= 1
        if k > 0 and ch[k - 1][0] == widx:
            return
        ch.insert(k, (widx, title))

    def _fill(self):
        """Reads and tokenizes the next chunk into the window. Returns
        False at end of book."""
        if self.eof:
            return False
        widx = self.base + len(self.words)
        self._add_ckpt((widx, self.next_off, self.als, self.pb, self.pend))
        import gc
        while True:
            try:
                raw = None
                remaining = self.size - self.next_off
                if remaining > 0:
                    raw = self._read(self.path, self.next_off, min(self.chunk, remaining))
                if not raw:
                    keep = 0
                    text = self.pend
                    last = True
                else:
                    last = self.next_off + len(raw) >= self.size
                    keep = len(raw) if last else utf8_safe_len(raw)
                    text = self.pend + to_ascii(decode_book_bytes(raw[:keep] if keep < len(raw) else raw))
                raw = None
                cut = len(text) if last else _cut_point(text)
                words, flags, heads, als, pb = tokenize_block(
                    text[:cut], self.als, self.pb, self.mode)
                rest = text[cut:]
                break
            except MemoryError:
                raw = text = None
                gc.collect()
                if self.chunk <= READ_CHUNK_MIN:
                    print("Book: out of memory at floor chunk size, free:", gc.mem_free())
                    raise
                self.chunk = max(READ_CHUNK_MIN, self.chunk // 2)
                print("Book: MemoryError, shrinking chunk to", self.chunk,
                      "free:", gc.mem_free())
        if self._log:
            self._log(widx, self.next_off, keep, len(words))
        self.next_off += keep
        # The carried text starts at a line start exactly when the tokenized
        # part ended with a newline, which tokenize_block reports as `als`.
        self.pend = rest
        self.als = als
        self.pb = pb
        for k, title in heads:
            self._add_chapter(widx + k, title)
        self.words.extend(words)
        self.flags.extend(flags)
        if last:
            self.eof = True
            self.total = self.base + len(self.words)
        self._trim()
        return bool(words) or not last

    def _trim(self):
        extra = len(self.words) - self.MAX_WIN
        if extra <= 0:
            return
        drop = min(extra, self.pin - self.BEHIND - self.base)
        if drop > 0:
            del self.words[:drop]
            del self.flags[:drop]
            self.base += drop

    def _ensure(self, i):
        end = self.base + len(self.words)
        if i < self.base or i >= end:
            ck = self.ckpts[self._ckpt_pos(i)]
            # Restart from a checkpoint when going backwards, or when one sits
            # beyond the window (a long forward jump, e.g. to a chapter).
            if i < self.base or ck[0] > end:
                self._reset(ck)
        while i >= self.base + len(self.words):
            if not self._fill():
                return False
        return True

    # ---- public API ----
    def get(self, i):
        """(word, flags) at index i, or None past the end / before 0."""
        if i < 0 or not self._ensure(i):
            return None
        k = i - self.base
        return self.words[k], self.flags[k]

    def cached(self, i):
        """Word at i only if it's already in the RAM window, else None --
        never touches SD. For per-word extras (context words) that must not
        trigger a reload in the middle of reading."""
        k = i - self.base
        if 0 <= k < len(self.words):
            return self.words[k], self.flags[k]
        return None

    def walk_cost(self, i):
        """Roughly how many words get(i) would have to decode first: 0 when
        i is in the window, else the distance from the nearest checkpoint.
        Lets the UI show "Loading..." before a slow jump."""
        end = self.base + len(self.words)
        if self.base <= i < end:
            return 0
        ck = self.ckpts[self._ckpt_pos(i)][0]
        if i >= end:
            return i - max(ck, end)
        return i - ck

    def word(self, i):
        e = self.get(i)
        return e[0] if e else None

    def flag(self, i):
        e = self.get(i)
        return e[1] if e else 0

    def offset_of(self, i):
        """Approximate byte offset of word i, interpolated within the chunk
        containing it -- for the progress bar and time-left estimate."""
        ck = self.ckpts
        k = self._ckpt_pos(i)
        w0, o0 = ck[k][0], ck[k][1]
        if k + 1 < len(ck):
            w1, o1 = ck[k + 1][0], ck[k + 1][1]
        elif self.base <= i:
            w1, o1 = self.base + len(self.words), self.next_off
        else:
            return o0
        if w1 <= w0:
            return o0
        return min(self.size, o0 + (o1 - o0) * (i - w0) // (w1 - w0))

    def chapter_at(self, i):
        """Title of the chapter containing word i (only chapters already seen
        or loaded from the index file), or None."""
        title = None
        for widx, t in self.chapters:
            if widx > i:
                break
            title = t
        return title

    def para_start(self, i):
        """Index of the first word of the paragraph containing i (searches
        back at most a few hundred words)."""
        j = i
        stop = max(0, i - 400)
        while j > stop:
            if self.flag(j) & PARA:
                return j
            j -= 1
        return j

    def sentence_start(self, i):
        """First word of the sentence containing i (stops at a paragraph
        start, or after 200 words)."""
        j = i
        stop = max(0, i - 200)
        while j > stop:
            if self.flag(j) & PARA:
                return j
            prev = self.word(j - 1)
            if prev is None or ends_sentence(prev, self.word(j)):
                return j
            j -= 1
        return j

    def rewind_sentence(self, i):
        """Start of the current sentence, or of the previous one when i is
        already at a sentence start (the guide's rule)."""
        s = self.sentence_start(i)
        if s == i and i > 0:
            s = self.sentence_start(i - 1)
        return s

    def context(self, i, max_before, max_after):
        """Neighbouring words of i within its paragraph, joined, trimmed to
        at most max_before / max_after characters."""
        cur = self.cached(i)
        if cur is None:
            return "", ""
        before = ""
        j = i - 1
        if not cur[1] & PARA:
            while j >= 0:
                e = self.cached(j)
                if e is None or len(before) + len(e[0]) + 1 > max_before:
                    break
                before = e[0] + " " + before if before else e[0]
                if e[1] & PARA:
                    break
                j -= 1
        after = ""
        j = i + 1
        while True:
            e = self.cached(j)
            if e is None or e[1] & PARA:
                break
            w = e[0]
            if len(after) + len(w) + 1 > max_after:
                break
            after = after + " " + w if after else w
            j += 1
        return before, after

    def scan_all(self, progress=None):
        """Reads the whole book once (keeping no words), recording every
        checkpoint and chapter heading. progress(offset, size) is called per
        chunk; returning True from it cancels. Returns False if cancelled."""
        saved_pin = self.pin
        # From the very start: chunks before a resume checkpoint were never
        # read, so their headings would otherwise be missing.
        self._reset(self.ckpts[0])
        while not self.eof:
            self._fill()
            self.base += len(self.words)
            del self.words[:]
            del self.flags[:]
            if progress and progress(self.next_off, self.size):
                self._reset(self.ckpts[0])
                self.pin = saved_pin
                return False
        self.total = self.base
        self.indexed = True
        self._reset(self.ckpts[0])
        self.pin = saved_pin
        return True

# ------------------------------------------------------------------ #
# Index file (checkpoints + chapters), positions/<book>.idx            #
# ------------------------------------------------------------------ #
_IDX_MAGIC = "RSVPIDX1"

def index_text(book):
    out = [_IDX_MAGIC + " " + str(book.size) + " " + book.mode
           + " " + str(book.total if book.total is not None else -1)]
    for w, o, als, pb, pend in book.ckpts:
        out.append("C " + str(w) + " " + str(o) + " " + str(int(als)) + " "
                   + str(int(pb)) + " " + pend)
    for w, t in book.chapters:
        out.append("H " + str(w) + " " + t)
    return "\n".join(out) + "\n"

def parse_index(text, size):
    """(mode, ckpts, chapters, total) from an index file, or None if it's
    missing, malformed, or was built for a different file size. Lines are
    split on "\\n" only and NOT stripped: carried text can end in a space
    that matters ("word " + "next" != "wordnext")."""
    lines = text.split("\n")
    head = lines[0].split()
    if len(head) < 3 or head[0] != _IDX_MAGIC or int(head[1]) != size:
        return None
    mode = head[2]
    total = int(head[3]) if len(head) > 3 and int(head[3]) >= 0 else None
    ckpts = []
    chapters = []
    for line in lines[1:]:
        if line.startswith("C "):
            p = line.split(" ", 5)
            ckpts.append((int(p[1]), int(p[2]), p[3] == "1", p[4] == "1",
                          p[5] if len(p) > 5 else ""))
        elif line.startswith("H "):
            p = line.split(" ", 2)
            chapters.append((int(p[1]), p[2] if len(p) > 2 else ""))
    if not ckpts or ckpts[0][0] != 0:
        return None
    return mode, ckpts, chapters, total

# ------------------------------------------------------------------ #
# Page layout                                                          #
# ------------------------------------------------------------------ #
PARA_INDENT = 2

def layout_page(book, start, cols, rows):
    """Flows words from `start` into rows x cols character cells, a new
    (indented) line per paragraph. Returns (items, end): items is
    [(word_idx, row, col, word, flags)], end the first index not shown."""
    items = []
    row = 0
    col = 0
    i = start
    while True:
        e = book.get(i)
        if e is None:
            break
        w, f = e
        if f & PARA and (col or row) and i != start:
            row += 1
            col = 0
            if row >= rows:
                break
        if col == 0 and f & PARA:
            col = PARA_INDENT
            sep = 0
        else:
            sep = 1 if col else 0
        L = len(w)
        if L > cols:
            w = w[:cols]
            L = cols
        if col and col + sep + L > cols:
            row += 1
            col = 0
            sep = 0
            if row >= rows:
                break
        col += sep
        items.append((i, row, col, w, f))
        col += L
        i += 1
    return items, i

def prev_page_start(book, start, cols, rows):
    """Start index of the page that ends right before `start`: the smallest
    s whose page still reaches `start` (binary search; a page can never
    hold more than rows*cols/2 words)."""
    if start <= 0:
        return 0
    lo = max(0, start - rows * cols // 2)
    hi = start - 1
    while lo < hi:
        mid = (lo + hi) // 2
        if layout_page(book, mid, cols, rows)[1] >= start:
            hi = mid
        else:
            lo = mid + 1
    return lo
