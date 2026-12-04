# Off-device checks for ereader/rsvp_engine.py (pure Python, no hardware).
# Run from the repo root:  python3 -I tools/test_engine.py
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "ereader"))
import rsvp_engine as e  # noqa: E402

failures = 0

def check(label, got, want):
    global failures
    if got != want:
        failures += 1
        print("FAIL", label, "got", repr(got), "want", repr(want))

# --- timing: the guide's own worked examples (fixed pacing, 300 wpm) ---
check("comprehension.", e.word_duration_ms("comprehension.", "Next", 300, fixed=True), 648)
check("hello,", e.word_duration_ms("hello,", "there", 300, fixed=True), 290)
check("Mr.", e.word_duration_ms("Mr.", "Smith", 300, fixed=True), 200)
check("the", e.word_duration_ms("the", "cat", 300, fixed=True), 200)
check("U.S. abbrev", e.punct_pct("U.S.", False), 0)
check("end.", e.punct_pct("end.", False), 135)
check("quoted end", e.punct_pct('end."', False), 135)
check("ellipsis", e.punct_pct("wait...", False), 110)
check("NASA", e.complexity_pct("NASA"), 14)
check("mp3", e.complexity_pct("mp3"), 22)
check("scaled == fixed at 300", e.word_duration_ms("comprehension.", "x", 300), 648)

# --- focus letter ---
check("orp a", e.focus_index("a"), 0)
check("orp hello,", e.focus_index("hello,"), 1)
check("orp (the", e.focus_index("(the"), 2)
check("orp comprehension.", e.focus_index("comprehension."), 3)

# --- sentences ---
check("ends !", e.ends_sentence("Hey!", "You"), True)
check("ends Mr.", e.ends_sentence("Mr.", "Smith"), False)
check("ends etc lower", e.ends_sentence("ok.", "and"), False)
check("ends word.", e.ends_sentence("house.", "The"), True)

# --- tokenizer ---
check("dashes", e.tokenize_line(e.to_ascii("palabra—dijo él—. well-known")),
      ["palabra", "-", "dijo", "el", "-.", "well-known"])
check("dialogue", e.tokenize_line(e.to_ascii("—Hola —dijo—.")),
      ["-", "Hola", "-", "dijo", "-."])
check("ellipsis attach", e.tokenize_line("wait .... and …".replace("…", "...")),
      ["wait...", "and..."])
check("open quote", e.tokenize_line('" Hello there "'), ['"Hello', 'there"'])
check("scene break", e.tokenize_line("* * *"), ["***"])
check("smart quotes", e.to_ascii("“Hi” ¿Qué? año"), '"Hi" ?Que? ano')

# --- chapter headings ---
check("chap 1", e.chapter_title("Chapter 1"), "Chapter 1")
check("cap", e.chapter_title("CAPITULO XII"), "CAPITULO XII")
check("cap words", e.chapter_title("Capitulo uno: El inicio"), "Capitulo uno: El inicio")
check("hash", e.chapter_title("## The End"), "The End")
check("not chap", e.chapter_title("Part of me knew."), None)
check("prologo", e.chapter_title("Prologo"), "Prologo")

# --- utf8 tail trimming ---
check("utf8 cut", e.utf8_safe_len("abé".encode("utf-8")[:-1]), 2)
check("utf8 whole", e.utf8_safe_len("abé".encode("utf-8")), 4)
check("ascii", e.utf8_safe_len(b"abc"), 3)

# --- Book: build a synthetic book and compare chunked vs. whole reading ---
random.seed(7)
VOCAB = ("el la de que y a en un ser se no haber por con su para como estar "
         "tener le lo todo pero mas hacer o poder decir este ir otro ese "
         "corazón mañana ¿qué? ¡ay! café, "
         "well-known “quoted” end. Mr. Smith wait… "
         "palabra—dijo extraordinariamente, U.S. 2026").split(" ")

def make_book(paragraph_sep, wrap):
    parts = []
    for ch in range(1, 9):
        parts.append("Capítulo " + str(ch))
        for _ in range(random.randint(3, 25)):
            words = [random.choice(VOCAB) for _ in range(random.randint(5, 220))]
            if wrap:
                lines, cur = [], ""
                for w in words:
                    if len(cur) + len(w) + 1 > 70:
                        lines.append(cur)
                        cur = w
                    else:
                        cur = cur + " " + w if cur else w
                lines.append(cur)
                parts.append("\n".join(lines))
            else:
                parts.append(" ".join(words))
    return paragraph_sep.join(parts) + "\n"

def reference_words(text, mode):
    """Whole-text tokenization in one go -- what chunked reading must match."""
    words, flags, heads, _, _ = e.tokenize_block(text, True, True, mode)
    return words, flags, heads

class FakeSD:
    def __init__(self, data):
        self.data = data
        self.reads = 0

    def read(self, path, offset, count):
        self.reads += 1
        return self.data[offset:offset + count]

for name, sep, wrap, enc in (("line-mode utf8", "\n", False, "utf-8"),
                             ("blank-mode utf8", "\n\n", True, "utf-8"),
                             ("line-mode latin1", "\r\n", False, "latin-1")):
    text = make_book(sep, wrap)
    data = text.encode(enc, "replace")
    sd = FakeSD(data)
    book = e.Book("b.txt", len(data), sd.read)
    norm = e.to_ascii(text.replace("\r", "")) if enc == "utf-8" else \
        e.to_ascii(data.decode("latin-1").replace("\r", ""))
    ref_words, ref_flags, ref_heads = reference_words(norm, book.mode)
    got, gflags = [], []
    i = 0
    while True:
        g = book.get(i)
        if g is None:
            break
        got.append(g[0])
        gflags.append(g[1])
        book.pin = i
        i += 1
    check(name + " mode", book.mode, e.MODE_LINE if not wrap else e.MODE_BLANK)
    check(name + " word count", len(got), len(ref_words))
    if got != ref_words:
        for k, (a, b) in enumerate(zip(got, ref_words)):
            if a != b:
                print("  first diff at", k, repr(a), repr(b), got[k - 3:k + 3], ref_words[k - 3:k + 3])
                break
        failures += 1
    check(name + " flags", gflags, ref_flags)
    check(name + " chapters", [t for _, t in book.chapters], [t for _, t in ref_heads])
    check(name + " total", book.total, len(ref_words))
    check(name + " window bounded", len(book.words) <= e.Book.MAX_WIN + 1000, True)

    # random access through checkpoints matches sequential order
    for _ in range(200):
        j = random.randrange(len(ref_words))
        book.pin = j
        if book.word(j) != ref_words[j]:
            check(name + " random get " + str(j), book.word(j), ref_words[j])
            break
    # a fresh Book resuming from one saved checkpoint (what .pos stores)
    ck = book.ckpts[len(book.ckpts) // 2]
    b2 = e.Book("b.txt", len(data), sd.read, mode=book.mode, ckpts=[(0, 0, True, True, ""), ck])
    check(name + " resume from ckpt", b2.word(ck[0] + 5), ref_words[ck[0] + 5])

    # index file round trip
    b3 = e.Book("b.txt", len(data), FakeSD(data).read)
    b3.scan_all()
    parsed = e.parse_index(e.index_text(b3), len(data))
    check(name + " index parse", parsed is not None, True)
    mode, ckpts, chapters, total = parsed
    check(name + " index chapters", len(chapters), 8)
    check(name + " index total", total, len(ref_words))
    check(name + " indexed", b3.indexed, True)
    b4 = e.Book("b.txt", len(data), sd.read, mode=mode, ckpts=ckpts, chapters=chapters,
                total=total)
    check(name + " walk cost before", b4.walk_cost(chapters[5][0]) < 1500, True)
    j = chapters[5][0]
    check(name + " chapter jump", b4.word(j), ref_words[j])
    check(name + " chapter flag", b4.flag(j) & e.CHAP, e.CHAP)

    # context words come only from the RAM window
    book.pin = len(ref_words) // 2
    book.get(book.pin)
    before, after = book.context(book.pin, 13, 36)
    check(name + " context lengths", len(before) <= 13 and len(after) <= 36, True)
    check(name + " context outside window", book.context(book.base - 50, 13, 36), ("", ""))

    # page layout: consecutive pages tile the book, prev_page inverts next
    start = len(ref_words) // 3
    items, end = e.layout_page(book, start, 80, 8)
    check(name + " page nonempty", len(items) > 10, True)
    check(name + " page fits", all(c + len(w) <= 80 and r < 8 for _, r, c, w, _ in items), True)
    check(name + " page contiguous", [it[0] for it in items], list(range(start, end)))
    p = e.prev_page_start(book, end, 80, 8)
    check(name + " prev page reaches", e.layout_page(book, p, 80, 8)[1] >= end, True)
    check(name + " prev page minimal", p <= start, True)

    # sentence rewind lands on a sentence start
    j = len(ref_words) // 2
    s = book.rewind_sentence(j)
    check(name + " rewind <= j", s <= j, True)
    if s > 0 and not book.flag(s) & e.PARA:
        check(name + " rewind at boundary", e.ends_sentence(book.word(s - 1), book.word(s)), True)

    print(name, ":", len(ref_words), "words,", len(book.ckpts), "checkpoints,",
          sd.reads, "reads")

print("OK" if not failures else str(failures) + " FAILURE(S)")
sys.exit(1 if failures else 0)
