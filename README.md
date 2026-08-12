# Yaga

An RSVP (Rapid Serial Visual Presentation) speed-reader for the [Waveshare RP2350-Touch-LCD-3.49](https://www.waveshare.com/rp2350-touch-lcd-3.49.htm) board, written in MicroPython. Flashes one word at a time with the optimal recognition point highlighted, controlled entirely by touch, reading books straight off an SD card.

## Features

- RSVP word-flashing with ORP (optimal recognition point) letter highlighting
- Adaptive per-word timing — longer words and punctuation get a little more time on screen
- Touch gesture controls: tap to change speed or pause, swipe to rewind/skip ~10 words
- Streams books directly from `.txt` files on an SD card (no need to fit the whole book in RAM), with position saved automatically so you resume where you left off
- Settings menu: color theme, device name, and font style (bold / wide / outline)
- Self-calibrating battery indicator
- Renders accented characters and Spanish punctuation (á, é, í, ó, ú, ñ, ¡, ¿, ...) even though the device's built-in bitmap font is ASCII-only

## Repository layout

```
yaga/
├── ereader/            Device application code
│   ├── boot.py         Runs first — power latch + LCD pin setup
│   ├── main.py         Entry point (imports and runs ereader.rsvp)
│   ├── rsvp.py         The app: book menu, RSVP loop, gestures, settings, persistence
│   └── rsvp_lcd.py     Landscape-rotation wrapper around the native LCD driver
├── MicroPython/        Native C modules compiled into the firmware (mirror of the build source)
│   ├── waveshare_lcd/
│   ├── waveshare_sd/
│   ├── waveshare_touch/
│   ├── waveshare_battery/
│   └── waveshare_qmi/
├── builds/              Prebuilt firmware image
└── tools/                Firmware build helper scripts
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

`main.py` and `boot.py` go at the device's filesystem root; `rsvp.py` and `rsvp_lcd.py` go into an `ereader/` directory on the device (the app is imported as a package — `main.py` does `import ereader.rsvp`).

1. Open Thonny, and set its interpreter to **MicroPython (Raspberry Pi Pico)** with the board's serial port selected (Thonny → Tools → Options → Interpreter).
2. Open Thonny's **Files** panel (View → Files) — it shows your computer's files on top and the device's files on the bottom.
3. On the device side, create a directory named `ereader`.
4. Right-click `ereader/main.py` and `ereader/boot.py` in this repo and choose **Upload to /** to copy them to the device's root.
5. Right-click `ereader/rsvp.py` and `ereader/rsvp_lcd.py` and choose **Upload to /ereader** to copy them into the device's `ereader` directory.

If you prefer the command line, [`mpremote`](https://docs.micropython.org/en/latest/reference/mpremote.html) works too:

```sh
mpremote cp ereader/main.py :main.py
mpremote cp ereader/boot.py :boot.py
mpremote mkdir :ereader
mpremote cp ereader/rsvp.py :ereader/rsvp.py
mpremote cp ereader/rsvp_lcd.py :ereader/rsvp_lcd.py
```

### 3. Add some books

Insert the SD card and drop `.txt` files into a `books/` folder at its root — the app creates `books/` and `positions/` itself on first run if they're missing.

### 4. Reset

Power-cycle the board. `main.py` runs automatically and starts the reader.

## Controls

| Gesture | Action |
|---|---|
| Tap left third of the screen | Slow down |
| Tap right third | Speed up |
| Tap center | Pause / resume |
| Swipe left / right | Rewind / skip ~10 words |
| Long-press while paused | Return to the book menu |

From the book menu, select **Settings** to change the color theme, device name, or font style.

## Building the firmware

The firmware is Waveshare's official MicroPython build for this board, targeting the RP2350B (48-GPIO) chip variant, with two fixes applied to `waveshare_sd.c` (mirrored under `MicroPython/waveshare_sd/` in this repo):

1. A stack buffer overflow in `waveshare_sd_read()` — an unused null-terminator write landing one byte past the end of the read buffer on every full (non-EOF) read.
2. An argument-parsing bug where the read offset was silently ignored whenever a byte count was also passed, causing every chunked read after the first to re-read from the start of the file instead of the requested position.

To rebuild from source, apply the same fixes on top of Waveshare's official MicroPython + module sources for this board, using a proper RP2350B board definition (the stock build target is the wrong 30-GPIO RP2350A variant), then build with the `waveshare_modules` `USER_C_MODULES` CMake config for `BOARD=WAVESHARE_RP2350_TOUCH_LCD_3_49`.

## Acknowledgments

This project is based on:

- [rsvpnano](https://github.com/ionutdecebal/rsvpnano) by [ionutdecebal](https://github.com/ionutdecebal)
- [Waveshare](https://github.com/jblanked/Waveshare) by [jblanked](https://github.com/jblanked)
