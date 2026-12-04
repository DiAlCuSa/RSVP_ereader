# Yaga

An RSVP (Rapid Serial Visual Presentation) speed-reader for the [Waveshare RP2350-Touch-LCD-3.49](https://www.waveshare.com/rp2350-touch-lcd-3.49.htm) board, written in MicroPython. Flashes one word at a time with the optimal recognition point highlighted, controlled entirely by touch, reading books straight off an SD card.

## Features

See the [User manual](#user-manual) for how to use each one.


- RSVP word-flashing with the focus letter (ORP) pinned to a fixed anchor point, framed by guide marks, so your eye never moves
- Adaptive per-word timing ported from RSVP Nano: extra time for long, complex (syllables, numbers, ALL CAPS) and punctuated words, with no full-stop pause after abbreviations like "Mr." or "U.S."
- 150–500 wpm in 5 wpm steps, with a large speed overlay on every change
- Tap to pause right on the current word; hold to open the page view: the paragraph around your current word, so you can see where you are, tap any word to move there, and scroll page by page
- Sentence rewind, optional pause at the end of the sentence, optional faded neighbouring words, time left in the book
- Reads **EPUB** files directly: copy the `.epub` to the SD card and the device converts it the first time you open it, keeping the book's chapters
- Chapter detection ("Chapter 1", "Capítulo XII", "# Title", "Prólogo", ...) with a jump-to-chapter list
- Streams books directly from `.txt` files on an SD card (no need to fit the whole book in RAM), with position saved automatically and instant resume/rewind via saved read checkpoints
- Settings menu: color theme, device name, font style (bold / wide / outline), timing model, pause mode, context words
- Self-calibrating battery indicator
- Renders accented characters and Spanish punctuation (á, é, í, ó, ú, ñ, ¡, ¿, ...) even though the device's built-in bitmap font is ASCII-only

## Repository layout

```
yaga/
├── ereader/            Device application code
│   ├── boot.py         Runs first — power latch + LCD pin setup
│   ├── main.py         Entry point (imports and runs rsvp)
│   ├── rsvp.py         The app: menus, RSVP loop, page view, gestures, settings, persistence
│   ├── rsvp_engine.py  Hardware-free reading engine: text cleanup, tokenizer, timing, book stream, page layout
│   ├── rsvp_lcd.py     Landscape-rotation wrapper around the native LCD driver
│   └── epub.py         On-device EPUB → .txt conversion (zip, inflate, XHTML, table of contents)
├── MicroPython/        Native C modules compiled into the firmware (mirror of the build source)
│   ├── waveshare_lcd/
│   ├── waveshare_sd/
│   ├── waveshare_touch/
│   ├── waveshare_battery/
│   └── waveshare_qmi/
├── builds/              Prebuilt firmware image
└── tools/                Firmware build helper scripts, plus off-device checks:
                          test_engine.py (engine unit checks), test_epub.py (EPUB
                          import checks) and sim_rsvp.py
                          (runs the whole app against stubbed hardware)
```

## Hardware

- Waveshare RP2350-Touch-LCD-3.49
- A microSD card (FAT32) for book storage

## Getting started

### 1. Flash the firmware

> **Updating from an earlier version?** Flash the firmware again: the current build fixes an SD-card bug that EPUB support depends on. With an older firmware, the reader refuses to convert EPUBs and asks you to update.

You'll need [Thonny](https://thonny.org/) (a free Python IDE with built-in MicroPython/BOOTSEL support) installed on your computer — it's used both to flash the firmware and to copy the app files onto the device.

This repo ships a firmware build (`builds/Waveshare-RP2350-Touch-LCD-3.49-forereader.uf2`) based on Waveshare's official MicroPython firmware for this board, with a couple of SD-driver bugfixes applied — see [Building the firmware](#building-the-firmware) below.

1. Hold the board's **BOOTSEL** button while plugging it into your computer (or while powering it on / resetting it). It should show up as a mass-storage drive named `RPI-RP2`.
2. Drag `builds/Waveshare-RP2350-Touch-LCD-3.49-forereader.uf2` onto that `RPI-RP2` drive. The board flashes itself and reboots automatically — `RPI-RP2` disappears once it's done.

### 2. Copy the app onto the device with Thonny

All six files in `ereader/` (`boot.py`, `main.py`, `rsvp.py`, `rsvp_engine.py`, `rsvp_lcd.py`, `epub.py`) go at the device's filesystem root — `main.py` does a plain `import rsvp`.

1. Open Thonny, and set its interpreter to **MicroPython (Raspberry Pi Pico)** with the board's serial port selected (Thonny → Tools → Options → Interpreter).
2. Open Thonny's **Files** panel (View → Files) — it shows your computer's files on top and the device's files on the bottom.
3. Select the six files in this repo's `ereader/` folder, right-click and choose **Upload to /**.

If you prefer the command line, [`mpremote`](https://docs.micropython.org/en/latest/reference/mpremote.html) works too:

```sh
cd ereader
mpremote cp boot.py main.py rsvp.py rsvp_engine.py rsvp_lcd.py epub.py :
```

### 3. Add some books

Insert the SD card and drop `.epub` or `.txt` files into a `books/` folder at its root — the app creates `books/` and `positions/` itself on first run if they're missing. See [Preparing books](#preparing-books).

### 4. Reset

Power-cycle the board. `main.py` runs automatically and starts the reader.

## User manual

### Turning it on and off

- **On:** press the power button. The boot screen shows the device name (pick it in Settings) and the battery level, then the book menu opens.
- **Off:** press the **refresh** button. This board uses a separate button to cut power. Your reading position is already saved (see [Progress and saving](#progress-and-saving)), so you can turn it off at any time.

### Gesture basics

Everything is controlled by touch, holding the device in landscape. The screen is split into three vertical zones:

```
┌──────────────┬──────────────┬──────────────┐
│     LEFT     │    CENTER    │    RIGHT     │
│    third     │    third     │    third     │
└──────────────┴──────────────┴──────────────┘
```

| Gesture | How |
|---|---|
| **Tap** | Quick touch in one of the three zones |
| **Swipe left / right** | Drag horizontally at least ~⅛ of the screen width |
| **Swipe up / down** | Drag vertically (only used in the page view) |
| **Hold** | Keep your finger down: about 1 s while reading (opens the page view), 1.5 s in the page view and menus (goes back) |

### Book menu

Lists every `.txt` and `.epub` file in `books/` on the SD card. Books you have already started end with `...`. **Settings** is always the last entry.

| Gesture | Action |
|---|---|
| Tap left / right | Previous / next entry |
| Swipe left / right | Jump a full screen of entries up / down |
| Tap center | Open the selected book (or Settings) |

Opening a book you've started resumes exactly where you left off, at the speed you were reading.

### Reading screen

```
 Book title | Chapter 3                                         ▮▮▮▯ 74%
 ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━  ← progress bar
                       ▼
                 extra│o│rdinary                                    ← focus letter in the accent color
                       ▲
 << slower        > 300 wpm   42%   1h05m left              faster >>
```

- **Header:** book title (plus the current chapter, once chapters have been found), battery, and a progress bar across the screen.
- **Word:** one word at a time. Its focus letter (the optimal recognition point) is always at the same spot, between the guide marks, so your eyes stay still.
- **Status line:** state (`>` reading, `II` paused, `..II` pausing at the end of the sentence), speed, percentage read and estimated time left at the current speed.

| Gesture | Action |
|---|---|
| Tap left | Slower (−5 wpm) |
| Tap right | Faster (+5 wpm) |
| Tap center | Pause on the current word (see below) |
| Hold | Pause and open the page view (the text around your position) |
| Swipe left | Go back to the start of the current sentence and pause |
| Swipe right | Skip 10 words ahead |

**Paused on a word.** A center tap stops the words right away and keeps the current word on screen, with `II` in the status line. From there:

| Gesture | Action |
|---|---|
| Tap center | Resume reading |
| Tap left / right | Slower / faster |
| Swipe left | Back to the start of the sentence (again: the previous sentence) |
| Swipe right | 10 words ahead |
| Hold | Open the page view |

If you prefer the reader to finish the sentence before pausing, set **Pause** to *Sentence end* in Settings: `..II` shows while it finishes, and a second center tap pauses at once.

Speed goes from **150 to 500 wpm** (150 for a new book). Each change briefly shows the new speed in large text and restarts the current word at the new pace.

Words aren't all shown for the same time: long or complex words (many syllables, numbers, ALL CAPS) and punctuation (commas, sentence ends, dashes) get extra time, so the rhythm follows the text. Abbreviations like "Mr." or "U.S." don't get a full-stop pause.

### Page view

Hold while reading (or while paused on a word) to see the page of text around your position, with the current word highlighted. Use it to see the context, move to a different word, or change page or chapter.

| Gesture | Action |
|---|---|
| Tap a word | Move your position to that word |
| Tap the highlighted word again, or the footer | Resume reading from there |
| Swipe up | Next page (like scrolling on a phone) |
| Swipe down | Previous page |
| Swipe left or right | Open the chapter list |
| Hold | Save and go back to the book menu |

The footer is a reminder of these gestures: `tap word=move, again=read  swipe ^v=page  swipe </>=chapters  hold=exit`.

### Chapters

The first time you open the chapter list for a book, the reader asks **Find chapters?**: tap to scan the book, hold to cancel. The scan reads the whole book once and shows a progress bar. Touch the screen to cancel it. The result is saved to `positions/<book>.idx`, so it only happens once per book (and again only if the file changes). After the scan, the header shows the current chapter and the time-left estimate becomes exact.

Lines are recognized as chapter headings when they are short and look like `Chapter 1`, `Capítulo XII`, `Part Two`, `Libro 3`, `# Any title`, or a lone `Prologue` / `Prólogo` / `Epilogue` / `Epílogo`.

| Gesture | Action |
|---|---|
| Tap left / right | Previous / next chapter |
| Swipe left / right | Jump a full screen of chapters |
| Tap center | Go to the selected chapter (opens the page view there) |
| Hold | Back to the page view |

The list opens with the chapter you're currently in selected.

### Settings

Open **Settings** from the end of the book menu.

| Gesture | Action |
|---|---|
| Tap left / right | Previous / next setting |
| Tap center | Change the selected setting to its next value (saved immediately) |
| Hold | Back to the book menu |

| Setting | Options (first = default) | What it does |
|---|---|---|
| **Theme** | Blue, Purple, Pink, Green | Accent color for the highlighted focus letter of each word, the progress bar, highlights and the speed overlay |
| **Name** | Baba-Yaga, La Paca, Fata Morgana, Don Roberto | Name shown on the boot screen |
| **Font** | Normal, Bold, Wide, Outline | Style of the flashed word: thicker strokes, wider letters, or a colored outline around each letter |
| **Timing** | Scaled, Fixed | How extra time for long words and punctuation is calculated. *Scaled*: proportional to your speed. *Fixed*: a fixed amount per bonus (longer pauses at slow speeds, relatively longer at high speeds). Both are identical at 300 wpm |
| **Pause** | Instant, Sentence end | What a center tap does while reading: stop right away, or finish the sentence first |
| **Context** | Off, On | Shows the neighbouring words faded on both sides of the current word. Can slightly slow rendering at high speeds |

Settings are saved to `settings.txt` on the SD card.

### Progress and saving

- Your position and speed are saved every 10 words and every time you pause, in `positions/<book>.pos`. Turning off the device without pausing loses at most a few words.
- Resuming is instant, even deep into a long book: the reader saves a checkpoint of where it is in the file, not just a word count.
- When you reach the end of a book, the screen shows **Finished!** and the saved position is cleared, so the next time it starts from the beginning.
- If you replace a book's file with a different version, the reader detects the change and starts over (or from the saved word, if it still exists).

### Battery indicator

The battery percentage in the top-right corner calibrates itself: it learns this device's real full and empty levels over time (saved in `battery_cal.txt`). Until it has seen a wide enough range, it shows 100%. It becomes accurate after a few full charge/discharge cycles. The bar turns red at 20% or less.

### Preparing books

Copy books into a `books/` folder at the root of the SD card. Two formats work:

- **EPUB** (`.epub`): just copy the file. The first time you open it, the device shows **Preparing book...** with a progress bar while it converts it to text (touch the screen to cancel). It keeps the book's chapters from its table of contents. This happens once per book: afterwards the menu shows the converted `.txt` instead, and it opens instantly. EPUBs with DRM (bought from stores that lock their files) can't be opened.
- **Text** (`.txt`): UTF-8 and Latin-1/Windows-1252 encodings both work.

Other notes:
- Accented letters and Spanish punctuation (á, é, ñ, ü, ¡, ¿, ...) are displayed without accents (a, e, n, u, !, ?), because the device's font only has ASCII characters.
- For best results, use one paragraph per line with a blank line between paragraphs, and put chapter titles on their own line (for example `# Chapter 1`).

**PDF** files can't be opened on the device. Convert them to EPUB first (for example with [Calibre](https://calibre-ebook.com/), free), or to `.txt` with `tools/book2txt.py` on your computer.

`tools/book2txt.py` also converts EPUBs, if you prefer to do it on a computer (faster for very large books). It extracts the text in reading order, detects chapters (from the table of contents when there is one), cleans up PDF headers, footers and page numbers, and writes a `.txt` in the format above:

```sh
python3 tools/book2txt.py my_book.epub                          # writes my_book.txt here
python3 tools/book2txt.py book1.pdf book2.epub -d /Volumes/SD/books   # straight to the SD card
```

Options: `-o FILE` (output name, single input only), `--format plain|rsvp|none` (how chapter titles are marked; `plain` is the default), `--keep-unicode` (keep accents instead of converting to ASCII), `--no-chapters`. PDFs need `pip install pymupdf` (or `pypdf`). EPUBs need nothing extra.

Chapters from an EPUB's table of contents (or a PDF's bookmarks) are written as `# Title` lines, which the reader recognizes as chapters. The chapter list on the device then shows the same chapters as the original book.

### Troubleshooting

| Problem | What to do |
|---|---|
| **No SD card!** on startup | Insert a FAT32 microSD card and restart |
| The book menu only shows Settings | Put `.epub` or `.txt` files in the `books/` folder at the root of the SD card |
| **Update the firmware** when opening an EPUB | Flash the `.uf2` from `builds/` again (see [Flash the firmware](#1-flash-the-firmware)). Older firmware has an SD bug that EPUB conversion would hit |
| **Can't open this book** when opening an EPUB | The message says why: DRM-protected, damaged file, or not enough memory (possible with very large, illustrated books). Convert it on a computer with `tools/book2txt.py` and copy the `.txt` instead |
| The board turns off when you release the power button | `boot.py` is missing from the device. Copy it again (it keeps the power on) |
| Touch doesn't respond after running from Thonny | Thonny's Run / soft reset doesn't fully reset the touch controller. Unplug the board and turn it on again |
| Tapping a word in the page view selects the line mirrored top ↔ bottom | Set `_TOUCH_FLIP_Y = False` in `rsvp.py` and copy it to the device again |


## Building the firmware

The firmware is Waveshare's official MicroPython build for this board, targeting the RP2350B (48-GPIO) chip variant, with these fixes applied to `waveshare_sd.c` and `sdcard.c` (mirrored under `MicroPython/waveshare_sd/` in this repo):

1. A stack buffer overflow in `waveshare_sd_read()` — an unused null-terminator write landing one byte past the end of the read buffer on every full (non-EOF) read.
2. An argument-parsing bug where the read offset was silently ignored whenever a byte count was also passed, causing every chunked read after the first to re-read from the start of the file instead of the requested position.
3. `file_read()`, `file_seek()` and `file_write()` cast the file object pointer straight to the FAT file struct, skipping the MicroPython object header, so every field was read 4 bytes off: `file_write()` wrote to the wrong sectors (and left the driver unable to find directories until a reset). These builds also export `waveshare_sd.FILE_HANDLES_OK`; the app only uses file handles (to write converted EPUBs) when it's present.

4. `sdcard.c` waited only a few milliseconds for the card to finish programming a written block (an SD card may take up to 250 ms), ignored that timeout, and sent the next command without checking the card was ready. Single writes (positions, settings) never noticed; long runs of writes failed at random with `EIO`. It now waits up to 500 ms, before every command and after every write, and reports a write that never finishes.

Separately, the FAT driver's `rename()` leaves an invalid long-filename entry (macOS's `fsck_msdos` flags it), so the app never renames files.

To rebuild from source, apply the same fixes on top of Waveshare's official MicroPython + module sources for this board, using a proper RP2350B board definition (the stock build target is the wrong 30-GPIO RP2350A variant), then build with the `waveshare_modules` `USER_C_MODULES` CMake config for `BOARD=WAVESHARE_RP2350_TOUCH_LCD_3_49`.

## Acknowledgments

This project is based on:

- [rsvpnano](https://github.com/ionutdecebal/rsvpnano) by [ionutdecebal](https://github.com/ionutdecebal)
- [Waveshare](https://github.com/jblanked/Waveshare) by [jblanked](https://github.com/jblanked)
