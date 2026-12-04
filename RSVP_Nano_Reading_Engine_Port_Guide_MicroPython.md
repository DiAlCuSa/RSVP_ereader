# RSVP Nano Reading Engine — Port Guide for MicroPython

Oct 15, 2026 · @Alejandra Cuevas

## Overview

RSVP Nano (an ESP32 speed reader) shows one word at a time, pinned to a fixed focus point, and holds each word on screen for a time computed from WPM plus extra delays for long, complex and punctuated words. This guide pulls that logic out of the C++ firmware so it can be rebuilt in MicroPython on a Raspberry Pi board (Pico / RP2040 / RP2350 class).

The engine has four stages, each portable on its own:

1.  **Normalize and tokenize** the source text into a flat list of words, with paragraph and chapter start indices.

2.  **Time** each word: base interval from WPM plus length, complexity and punctuation bonuses.

3.  **Present** the word: pick its focus letter, align that letter to a fixed anchor, draw guides and faded context words.

4.  **Control**: play/pause, scrubbing, speed changes and sentence rewind driven by touch or buttons.

![reading engine pipeline · 4 stages + controls](media/image1.png)

reading engine pipeline · 4 stages + controls

Controls only change the word index and WPM. Timing reads both and decides when the next word appears.

Everything in this guide (constants, tables, rules) is taken directly from the source. Hardware details (display driver, fonts, touch controller) are left to your board.

## Tokenization

Text is normalized first, then split on whitespace into display tokens; punctuation stays attached to the word it follows, because the timing step reads it.

**Normalization** (before splitting):

- Decode HTML entities (named like &mdash;, numeric like &#8212; / &#x2014;).

- Map smart quotes, dashes, ellipses, non-breaking spaces and ligatures to plain forms.

- Collapse repeated whitespace to one space.

**Splitting rules:**

| Input                      | Result                         | Note                                                 |
|----------------------------|--------------------------------|------------------------------------------------------|
| Any char with code ≤ space | word boundary                  | spaces, tabs, newlines, control chars                |
| well-known                 | one token                      | hyphen kept when a word character sits on both sides |
| word - word, --            | \- becomes its own token       | runs of - collapse to one                            |
| — (em dash)                | its own token                  | always split out                                     |
| wait... / wait....         | wait...                        | 4+ dots collapse to ... and stay attached            |
| standalone ...             | appended to the previous token | never shown alone                                    |
| CJK run 今天天气很好       | 今天 天气 很好                 | 2-character phrases                                  |
| CJK with ， 、 。 ： ！ ？ | phrase break after the mark    | punctuation ends a phrase early                      |

A token counts as a word only if it contains at least one letter or digit.

**Structure markers** (from .rsvp files; optional for your port):

- @chapter \<title\> starts a chapter; @para marks the next word as a paragraph start.

- @title, @author, @language, @direction ltr\|rtl, @writing-mode vertical-rl set metadata.

- In plain text, a short line starting with \#, Chapter, Part or Book (≤ 64 chars) is a chapter title; blank lines separate paragraphs.

Keep paragraph_starts and chapters as sorted lists of word indices. Page view, paragraph seeking, context words and "time left in chapter" all depend on them.

## Word presentation

Every word is shifted horizontally so its focus letter sits on a fixed vertical anchor at 30% of the screen width; the eye never moves.

![RSVP word layout · 13-letter word, focus on the 4th letter](media/image2.png)

RSVP word layout · 13-letter word, focus on the 4th letter

comprehension. has 13 readable characters, so its 4th letter p is centred on the anchor and drawn in the accent colour.

**Focus letter (Optimal Recognition Point).** Count only letters and digits (skip punctuation), then pick:

| Readable chars | Focus letter (1-based) |
|----------------|------------------------|
| 1              | 1st                    |
| 2–5            | 2nd                    |
| 6–9            | 3rd                    |
| 10–13          | 4th                    |
| 14+            | 5th                    |

**Placement:**

- anchor_x = screen_width × anchor% / 100 (anchor 30–40, default 30).

- focus_center = pixel width of the glyphs before the focus letter + half the focus glyph's advance (letter spacing tracking added between glyphs, −2 to +3 px).

- word_x = anchor_x − focus_center.

- Vertically centred on the font's ink height: baseline = (screen_h − ink_h) / 2 − ink_top.

- With focus_highlight on (default), the focus letter uses the accent colour; the rest uses the text colour.

**Guides.** Four short horizontal lines frame the anchor, 6 px above the ink top and 6 px below the ink bottom:

- Each side runs from anchor ± guide_gap outward to anchor ± guide_width (width 12–30 px in steps of 2, default 30; gap 2–8 px, default 5).

- A 5 px vertical tick at the anchor, top and bottom, in the accent colour when highlighting is on.

- Guide colour = text colour at 96/255 opacity.

**Context ("phantom") words.** The previous and next words are drawn faintly (text colour at 62/255 opacity), 24 px from the current word's edges. They help with comprehension without pulling the eye:

| Font size index | Chars before | Chars after |
|-----------------|--------------|-------------|
| 0               | 64           | 96          |
| 1               | 96           | 144         |
| 2+              | 144          | 208         |

They stop at the paragraph boundary, at a change of text direction and at a font change.

**On-screen text around the word:**

- Speed overlay 350 WPM (or CPM for CJK) in the accent colour, centred near the bottom, for 900 ms after a speed change.

- Footer: progress %, or time left in chapter / book = ceil(remaining_words / wpm) minutes. While playing it always shows %.

- Chapter title, battery and \<\< arrows each have a visibility of always, reading, paused or never.

**Page mode** is the alternative: full lines in paragraphs, up to 24 lines, with the current word in the accent colour. The page starts 12 words before the current word. The RSVP view also switches to it temporarily while you scrub.

**Redraw only on change.** The firmware hashes word, index, WPM and typography into a frame signature and skips the redraw when it matches. On a Pico, redraw only the reading band, not the full frame.

## Speed and timing

Each word lasts 60000 / wpm ms plus three percentage bonuses, each scaled by its own user-set delay (0–600 ms, step 50, default 200 ms).

$$
t_{word} = \frac{60000}{wpm} + \frac{L\% \cdot D_{long} + C\% \cdot D_{complex} + P\% \cdot D_{punct}}{100}
$$

WPM ranges 10–1000, default 300.

![per-word timing and playback loop](media/image3.png)

per-word timing and playback loop

The loop runs on every main-loop tick: compute the current word's duration, then advance only once that much time has passed since the last advance.

**Length bonus L% (cap 170%)**, counting letters and digits only:

| Rule                                                       | Bonus     |
|------------------------------------------------------------|-----------|
| each char beyond 6                                         | +6%       |
| each char beyond 10                                        | +9% more  |
| each char beyond 14                                        | +12% more |
| each - / \_ between word chars                             | +14%      |
| …and word has ≥ 10 chars with a joiner                     | +18% once |
| each extra technical connector (. + \\) beyond the joiners | +8%       |

**Complexity bonus C% (cap 85%):**

| Rule                                          | Bonus          |
|-----------------------------------------------|----------------|
| each vowel group beyond 2 (syllable estimate) | +10%, max +50% |
| letters and digits mixed (B2B, mp3)           | +22%           |
| else 3+ digits (2026)                         | +10%           |
| all caps, ≥ 2 letters (NASA)                  | +14%           |
| each technical connector beyond the first     | +12%           |

Syllable estimate: count runs of vowels (aeiouy plus accented forms). Subtract one for a final e when there are \> 1 groups, \> 3 letters and the letter before isn't l or y. Minimum 1.

**Punctuation pause P%**, from the last character after skipping closing " ' ) \] }:

| Ends with        | Pause |
|------------------|-------|
| ,                | 45%   |
| \- or —          | 60%   |
| ; :              | 80%   |
| … or ...         | 110%  |
| . (sentence end) | 135%  |
| ! ?              | 150%  |

Full-width CJK marks map to their ASCII equivalents (、 ， → ,, 。 → .).

**Abbreviations get no . pause.** These count as abbreviations: mr. mrs. ms. dr. prof. sr. jr. st. vs. etc. e.g. i.e. cf. no. fig. eq. inc. ltd. co. dept. mt. ft., dotted initials (U.S.), words with ≤ 2 letters, and words with ≤ 4 letters when the next word starts lowercase.

**Worked example**, comprehension. at 300 WPM with default delays: base 200 ms + length 69% (138 ms) + complexity 20% (40 ms) + full stop 135% (270 ms) = **648 ms**. A plain the gets 200 ms.

**CJK pacing.** The speed is read as characters per minute: ceil(60000 × chars / wpm) + punctuation pause only, with no length or complexity bonus.

**Drift-free scheduling.** Advance the stored timestamp by the word's duration, not to now. If the loop fell behind, advance at most 4 words in one update.

**Pausing.** In sentence_end mode (default), a pause request waits until the current sentence-ending word has finished. instant pauses at once. A waiting pause also completes at the last word.

**Changing speed.** Steps are ±10 WPM below 100 and ±25 above. Crossing 100 always lands exactly on 100 first. Show the overlay for 900 ms.

## Controls

The reader is a small state machine (paused, held, locked, pause pending) driven by gestures. On a board with buttons instead of touch, map each gesture to a button.

![play/pause states · 4 states](media/image4.png)

play/pause states · 4 states

Held playback is for quick bursts. Locked playback continues hands-free until you ask it to stop.

| Gesture                    | Action                                                        | Thresholds                               |
|----------------------------|---------------------------------------------------------------|------------------------------------------|
| Press and hold             | play while held, pause on release                             | hold detected by the touch driver        |
| Double-tap                 | start locked playback; double-tap again to request pause      | within 520 ms and 92 px                  |
| Horizontal swipe           | scrub words from the start position; shows page view          | 40 px to start, 1 word per 22 px, max 96 |
| Vertical swipe (RSVP)      | WPM up (swipe up) or down                                     | 40 px, must beat the other axis by 12 px |
| Vertical drag (page view)  | jump paragraphs, faster further from centre                   | continuous                               |
| Tap previous-sentence zone | rewind to sentence start (again: previous sentence) and pause | tap slop 26 px                           |
| Tap footer                 | cycle %, chapter time, book time                              |                                          |
| Tap / hold battery         | cycle label / toggle icon                                     |                                          |

**Sentence rewind.** Walk back from the current word until the previous word ends a sentence (!, ?, or a . that isn't an abbreviation). If you are already at a sentence start, go to the start of the sentence before.

**Paragraph seek.** Binary-search paragraph_starts for the current paragraph, add the step count, clamp, and jump there.

**Progress saving.** Save the word index on pause, after scrubbing and at chapter transitions. Don't save on every word; flash wears out.

## MicroPython port

The module below reimplements tokenizing, the focus letter, word timing and playback in about 300 lines with no dependencies. It reproduces the firmware's numbers: comprehension. = 648 ms, hello, = 290 ms, Mr. = 200 ms at 300 WPM. It was tested under CPython, which it detects through the ticks_ms fallback.

**Pico constraints to plan for:**

- **RAM (264 KB on RP2040, 520 KB on RP2350).** A novel as a Python list of strings won't fit. Convert offline (for example to the .rsvp format, one paragraph per line) and stream one paragraph at a time from flash or SD, keeping only the global word index.

- **Unicode.** MicroPython's str.isalpha(), isupper() and lower() are ASCII-only. Accented letters then count as non-letters, which slightly lowers bonuses. Extend is_word_char with ranges if you read non-English text.

- **Timing.** Always use ticks_ms / ticks_diff / ticks_add (wrap-safe), and advance by duration, never to now. Run update() at 100 Hz or more; at 1000 WPM a word lasts 60 ms.

- **Display.** Pick a fixed-pitch or bitmap font so focus_center is easy: x = anchor_x − (focus_index × char_w + char_w // 2). Redraw only the word band when update() returns True.

- **Persistence.** Write the word index to a small file on pause only.

```python
# rsvp_engine.py - MicroPython port of the RSVP Nano reading engine
# (tokenizer, focus letter, word timing, playback loop). Display-agnostic.
try:
    from time import ticks_ms, ticks_diff, ticks_add
except ImportError:  # CPython, for desktop testing
    import time
    def ticks_ms(): return int(time.monotonic() * 1000)
    def ticks_diff(a, b): return a - b
    def ticks_add(a, b): return a + b

VOWELS = "aeiouyàáâãäåæèéêëìíîïòóôõöøùúûüýÿœ"
JOINERS = "-/_"
TECH = "-/_.+\\"
CLOSERS = "\"')]}’”"
CJK_MAP = {"、": ",", "，": ",", "。": ".", "！": "!",
           "：": ":", "；": ";", "？": "?"}
CJK_BREAK = ",;:!?、。！，：；？"
ABBREV = ("mr.", "mrs.", "ms.", "dr.", "prof.", "sr.", "jr.", "st.", "vs.",
          "etc.", "e.g.", "i.e.", "cf.", "no.", "fig.", "eq.", "inc.", "ltd.",
          "co.", "dept.", "mt.", "ft.")
PUNCT_PCT = {",": 45, "-": 60, "—": 60, ";": 80, ":": 80, "!": 150, "?": 150}


def is_cjk(c):
    o = ord(c)
    return 0x3040 <= o <= 0x30FF or 0x3400 <= o <= 0x9FFF or 0xAC00 <= o <= 0xD7AF


def is_word_char(c):
    return c.isalpha() or c.isdigit() or is_cjk(c)


def readable_len(w):
    return sum(1 for c in w if is_word_char(c))


# ---------- tokenizer ----------
def _cjk_phrases(tok):
    out, cur, n, brk = [], "", 0, False
    for c in tok:
        if is_word_char(c):
            if n >= 2 or brk:
                out.append(cur)
                cur, n, brk = "", 0, False
            n += 1
        cur += c
        if c in CJK_BREAK:
            brk = True
    if cur:
        out.append(cur)
    return out


def tokenize_line(line):
    words = []
    pending = None

    def queue(tok):
        nonlocal pending
        if tok == "...":
            if pending is not None:
                pending += "..."
            return
        if pending is not None:
            words.append(pending)
            pending = None
        if tok in ("-", "—"):
            words.append(tok)
        else:
            pending = tok

    def finish(tok):
        if any(is_cjk(c) for c in tok):
            for p in _cjk_phrases(tok):
                queue(p)
        else:
            queue(tok)

    cur, i, n = "", 0, len(line)
    while i < n:
        c = line[i]
        if ord(c) <= 32:
            if cur:
                finish(cur); cur = ""
        elif c == "—":
            if cur:
                finish(cur); cur = ""
            finish(c)
        elif c == "-":
            inline = (0 < i < n - 1 and line[i - 1] != "-" and line[i + 1] != "-"
                      and is_word_char(line[i - 1]) and is_word_char(line[i + 1]))
            if inline:
                cur += c
            else:
                if cur:
                    finish(cur); cur = ""
                finish("-")
                while i + 1 < n and line[i + 1] == "-":
                    i += 1
        elif c == "." and line[i:i + 3] == "...":
            cur += "..."
            i += 2
            while i + 1 < n and line[i + 1] == ".":
                i += 1
            finish(cur); cur = ""
        else:
            cur += c
        i += 1
    if cur:
        finish(cur)
    if pending is not None:
        words.append(pending)
    return words


def tokenize(text):
    """Returns (words, paragraph_starts). Blank lines separate paragraphs."""
    words, paras, new_para = [], [], True
    for line in text.split("\n"):
        line = " ".join(line.split())
        if not line:
            new_para = True
            continue
        toks = tokenize_line(line)
        if toks and new_para:
            paras.append(len(words))
            new_para = False
        words.extend(toks)
    return words, paras


# ---------- focus letter (ORP) ----------
def focus_index(word):
    """Character index of the focus letter, or -1 for an empty word."""
    idx = [i for i, c in enumerate(word) if is_word_char(c)]
    if not idx:
        return 0 if word else -1
    n = len(idx)
    ordinal = 0 if n <= 1 else 1 if n <= 5 else 2 if n <= 9 else 3 if n <= 13 else 4
    return idx[min(ordinal, n - 1)]


# ---------- timing ----------
def _connectors(word, chars):
    return sum(1 for i in range(1, len(word) - 1)
               if word[i] in chars and is_word_char(word[i - 1]) and is_word_char(word[i + 1]))


def _syllables(word):
    groups, letters, prev_v, prev_l, last_l = 0, 0, False, "", ""
    for c in word:
        if not c.isalpha():
            prev_v = False
            continue
        letters += 1
        lc = c.lower()
        prev_l, last_l = last_l, lc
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
    if n > 6: p += (n - 6) * 6
    if n > 10: p += (n - 10) * 9
    if n > 14: p += (n - 14) * 12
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
    letters = sum(1 for c in word if c.isalpha())
    digits = sum(1 for c in word if c.isdigit())
    upper = sum(1 for c in word if c.isupper())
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


def _trailing(word):
    w = word.rstrip(CLOSERS)
    if not w:
        return ""
    return CJK_MAP.get(w[-1], w[-1])


def _starts_lower(word):
    for c in word:
        if c.isalpha():
            return c.islower()
    return False


def is_abbreviation(word, next_lower):
    lw = word.lower()
    if lw in ABBREV:
        return True
    if not word.endswith("."):
        return False
    core = word.rstrip(CLOSERS)
    parts = core.split(".")
    if len(parts) >= 3 and parts[-1] == "" and all(len(x) == 1 and x.isalpha() for x in parts[:-1]):
        return True  # dotted initialism like U.S.
    n = readable_len(word)
    return n <= 2 or (next_lower and n <= 4)


def punct_pct(word, next_lower):
    w = word.rstrip(CLOSERS)
    if w.endswith("…") or w.endswith("..."):
        return 110
    t = _trailing(word)
    if t == ".":
        return 0 if is_abbreviation(word, next_lower) else 135
    return PUNCT_PCT.get(t, 0)


def ends_sentence(word, next_word):
    t = _trailing(word)
    if t in ("!", "?"):
        return True
    return t == "." and not is_abbreviation(word, bool(next_word) and _starts_lower(next_word))


class Pacing:
    def __init__(self, long_ms=200, complex_ms=200, punct_ms=200):
        self.long_ms, self.complex_ms, self.punct_ms = long_ms, complex_ms, punct_ms


def word_duration_ms(word, next_word, wpm, pacing):
    if not word:
        return 0
    next_lower = bool(next_word) and _starts_lower(next_word)
    if any(is_cjk(c) for c in word):  # characters-per-minute pacing
        chars = max(1, readable_len(word))
        return (60000 * chars + wpm - 1) // wpm + punct_pct(word, False) * pacing.punct_ms // 100
    return (60000 // wpm
            + length_pct(word) * pacing.long_ms // 100
            + complexity_pct(word) * pacing.complex_ms // 100
            + punct_pct(word, next_lower) * pacing.punct_ms // 100)


def adjust_wpm(wpm, up):
    if up:
        n = wpm + (10 if wpm < 100 else 25)
        if n > 100 and wpm < 100:
            n = 100
    else:
        n = wpm - (10 if wpm <= 100 else 25)
        if n < 100 and wpm > 100:
            n = 100
    return max(10, min(1000, n))


# ---------- playback ----------
class Reader:
    MAX_CATCH_UP = 4

    def __init__(self, words, paragraph_starts=(), wpm=300, pacing=None, pause_at_sentence=True):
        self.words = words
        self.paras = list(paragraph_starts)
        self.wpm = wpm
        self.pacing = pacing or Pacing()
        self.pause_at_sentence = pause_at_sentence
        self.index = 0
        self.playing = False
        self.pause_requested = False
        self.last_ms = ticks_ms()

    def word(self, i=None):
        i = self.index if i is None else i
        return self.words[i] if 0 <= i < len(self.words) else ""

    def duration(self):
        return word_duration_ms(self.word(), self.word(self.index + 1), self.wpm, self.pacing)

    def play(self):
        self.playing, self.pause_requested = True, False
        self.last_ms = ticks_ms()

    def request_pause(self):
        if not self.playing:
            return
        if self.pause_at_sentence:
            self.pause_requested = True
        else:
            self.playing = False

    def update(self):
        """Call often from the main loop. Returns True when the word changed."""
        if not self.playing:
            return False
        now = ticks_ms()
        changed = False
        for _ in range(self.MAX_CATCH_UP):
            d = self.duration()
            if d == 0 or ticks_diff(now, self.last_ms) < d:
                break
            if self.pause_requested and (ends_sentence(self.word(), self.word(self.index + 1))
                                         or self.index + 1 >= len(self.words)):
                self.playing = self.pause_requested = False
                break
            self.last_ms = ticks_add(self.last_ms, d)
            if self.index + 1 >= len(self.words):
                break
            self.index += 1
            changed = True
        return changed

    def seek(self, i):
        self.index = max(0, min(len(self.words) - 1, i))

    def rewind_sentence(self):
        def start_at(i):
            while i > 0 and not ends_sentence(self.word(i - 1), self.word(i)):
                i -= 1
            return i
        s = start_at(self.index)
        self.seek(start_at(self.index - 1) if s == self.index and self.index > 0 else s)
        self.playing = self.pause_requested = False

    def seek_paragraph(self, steps):
        if not self.paras:
            return
        cur = 0
        for k, p in enumerate(self.paras):
            if p <= self.index:
                cur = k
        self.seek(self.paras[max(0, min(len(self.paras) - 1, cur + steps))])

    def context(self, before_chars=64, after_chars=96):
        """Faint words to draw left and right of the current word (same paragraph)."""
        lo = max([p for p in self.paras if p <= self.index] or [0])
        hi = min([p for p in self.paras if p > self.index] or [len(self.words)])
        b, n, i = [], 0, self.index
        while i > lo and n < before_chars:
            i -= 1; b.insert(0, self.words[i]); n += len(self.words[i]) + 1
        a, n, i = [], 0, self.index + 1
        while i < hi and n < after_chars:
            a.append(self.words[i]); n += len(self.words[i]) + 1; i += 1
        return " ".join(b), " ".join(a)
```

**Main loop sketch** (replace draw_word with your display driver):

```python
from rsvp_engine import Reader, tokenize, focus_index
import time

words, paras = tokenize(open("book.txt").read())
reader = Reader(words, paras, wpm=300)
ANCHOR_X = int(SCREEN_W * 0.30)

def draw_word(word, before, after):
    f = focus_index(word)
    x = ANCHOR_X - (f * CHAR_W + CHAR_W // 2)
    # clear band, draw guides at ANCHOR_X, draw `word` at x,
    # char f in accent colour, `before`/`after` dimmed 24 px away

reader.play()
draw_word(reader.word(), *reader.context())
while True:
    if reader.update():
        draw_word(reader.word(), *reader.context())
    time.sleep_ms(5)
```

## Source reference

All rules come from the RSVP Nano firmware ([ionutdecebal/rsvpnano](https://github.com/ionutdecebal/rsvpnano)).

| Concern                 | File                                                 | Key symbols                                         |
|-------------------------|------------------------------------------------------|-----------------------------------------------------|
| Tokenizer               | src/text/RsvpTokenizer.h                             | appendNormalizedLineWords, kCjkPhraseCharacters     |
| Normalization           | src/text/TextNormalizer.cpp                          | entity table, quote and dash mapping                |
| Directives and chapters | src/text/RsvpDirectives.cpp, docs/conversion/spec.md | chapterTitleFromLine                                |
| Timing and playback     | src/reader/ReadingLoop.cpp                           | durationForWord, update, adjustWpm, rewindSentence  |
| Settings and ranges     | src/settings/SettingsModel.h                         | ReadingSettings, PacingSettings, TypographySettings |
| Word rendering          | src/ui/screens/ReaderScreen.cpp                      | focusOrdinal, drawGuides, phantomBefore/After, draw |
| Gestures and pausing    | src/ui/screens/ReaderScreen.cpp                      | handleTouch, requestPause, shouldFinishPause        |
| Page view               | src/ui/screens/PageReaderScreen.cpp                  | kAnchorLeadWords, kMaximumLines                     |
