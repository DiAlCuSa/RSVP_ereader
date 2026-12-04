# Yaga

An RSVP (Rapid Serial Visual Presentation) speed-reader for the [Waveshare RP2350-Touch-LCD-3.49](https://www.waveshare.com/rp2350-touch-lcd-3.49.htm) board, written in MicroPython. Flashes one word at a time with the optimal recognition point highlighted, controlled entirely by touch, reading books straight off an SD card.

## Features

- RSVP word-flashing with the focus letter (ORP) pinned to a fixed anchor point, framed by guide marks, so your eye never moves
- Adaptive per-word timing ported from RSVP Nano: extra time for long, complex (syllables, numbers, ALL CAPS) and punctuated words, with no full-stop pause after abbreviations like "Mr." or "U.S."
- 150–500 wpm in 5 wpm steps, with a large speed overlay on every change
- Page view on pause: the paragraph around your current word, so you can see where you are, tap any word to move there, and page back and forth
- Sentence rewind, pause at the end of the sentence, optional faded neighbouring words, time left in the book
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
│   └── rsvp_lcd.py     Landscape-rotation wrapper around the native LCD driver
├── MicroPython/        Native C modules compiled into the firmware (mirror of the build source)
│   ├── waveshare_lcd/
│   ├── waveshare_sd/
│   ├── waveshare_touch/
│   ├── waveshare_battery/
│   └── waveshare_qmi/
├── builds/              Prebuilt firmware image
└── tools/                Firmware build helper scripts, plus off-device checks:
                          test_engine.py (engine unit checks) and sim_rsvp.py
                          (runs the whole app against stubbed hardware)
```

## Hardware

- Waveshare RP2350-Touch-LCD-3.49
- A microSD card (FAT32) for book storage

## Getting started

### 1. Flash the firmware

You'll need [Thonny](https://thonny.org/) (a free Python IDE with built-in MicroPython/BOOTSEL support) installed on your computer — it's used both to flash the firmware and to copy the app files onto the device.

This repo ships a firmware build (`builds/Waveshare-RP2350-Touch-LCD-3.49-forereader.uf2`) based on Waveshare's official MicroPython firmware for this board, with a couple of SD-driver bugfixes applied — see [Building the firmware](#building-the-firmware) below.

1. Hold the board's **BOOTSEL** button while plugging it into your computer (or while powering it on / resetting it). It should show up as a mass-storage drive named `RPI-RP2`.
2. Drag `builds/Waveshare-RP2350-Touch-LCD-3.49-forereader.uf2` onto that `RPI-RP2` drive. The board flashes itself and reboots automatically — `RPI-RP2` disappears once it's done.

### 2. Copy the app onto the device with Thonny

All five files in `ereader/` (`boot.py`, `main.py`, `rsvp.py`, `rsvp_engine.py`, `rsvp_lcd.py`) go at the device's filesystem root — `main.py` does a plain `import rsvp`.

1. Open Thonny, and set its interpreter to **MicroPython (Raspberry Pi Pico)** with the board's serial port selected (Thonny → Tools → Options → Interpreter).
2. Open Thonny's **Files** panel (View → Files) — it shows your computer's files on top and the device's files on the bottom.
3. Select the five files in this repo's `ereader/` folder, right-click and choose **Upload to /**.

If you prefer the command line, [`mpremote`](https://docs.micropython.org/en/latest/reference/mpremote.html) works too:

```sh
cd ereader
mpremote cp boot.py main.py rsvp.py rsvp_engine.py rsvp_lcd.py :
```

### 3. Add some books

Insert the SD card and drop `.txt` files into a `books/` folder at its root — the app creates `books/` and `positions/` itself on first run if they're missing.

### 4. Reset

Power-cycle the board. `main.py` runs automatically and starts the reader.

## Controls

| Gesture | Action |
|---|---|
While reading:

| Gesture | Action |
|---|---|
| Tap left third of the screen | Slow down (5 wpm) |
| Tap right third | Speed up (5 wpm) |
| Tap center | Pause at the end of the sentence (tap again to pause right away) |
| Swipe left | Back to the start of the sentence, and pause |
| Swipe right | Skip 10 words ahead |

While paused (page view):

| Gesture | Action |
|---|---|
| Tap a word | Move your reading position there |
| Tap the highlighted word again, or the footer | Resume reading |
| Swipe left / right | Previous / next page |
| Swipe up or down | Chapter list (the first time, the book is scanned once and the result saved) |
| Long-press | Return to the book menu |

From the book menu, select **Settings** to change the color theme, device name, font style, timing model (Scaled / Fixed), pause mode (Sentence end / Instant) and context words (Off / On).

## Building the firmware

The firmware is Waveshare's official MicroPython build for this board, targeting the RP2350B (48-GPIO) chip variant, with two fixes applied to `waveshare_sd.c` (mirrored under `MicroPython/waveshare_sd/` in this repo):

1. A stack buffer overflow in `waveshare_sd_read()` — an unused null-terminator write landing one byte past the end of the read buffer on every full (non-EOF) read.
2. An argument-parsing bug where the read offset was silently ignored whenever a byte count was also passed, causing every chunked read after the first to re-read from the start of the file instead of the requested position.

To rebuild from source, apply the same fixes on top of Waveshare's official MicroPython + module sources for this board, using a proper RP2350B board definition (the stock build target is the wrong 30-GPIO RP2350A variant), then build with the `waveshare_modules` `USER_C_MODULES` CMake config for `BOARD=WAVESHARE_RP2350_TOUCH_LCD_3_49`.

## Acknowledgments

This project is based on:

- [rsvpnano](https://github.com/ionutdecebal/rsvpnano) by [ionutdecebal](https://github.com/ionutdecebal)
- [Waveshare](https://github.com/jblanked/Waveshare) by [jblanked](https://github.com/jblanked)
