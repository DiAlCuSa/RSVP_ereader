# boot.py - Power hold for Waveshare RP2350-Touch-LCD-3.49
from machine import Pin
import time

def _try_pin(num, value):
    """Create an output Pin, or return None and print a warning on failure.

    Confirmed on hardware (2026-07-30, post firmware-migration): Pin(39, ...)
    raises ValueError: invalid pin. The new Waveshare firmware's build script
    (Waveshare/RP2350-Touch-LCD-3.49/tools/micropython.sh) compiles with
    `make BOARD=RPI_PICO2` -- the STOCK, generic Raspberry Pi Pico 2 board
    target (RP2350A, GPIO 0-29 only), not a custom board definition for this
    module's actual chip/pinout. That's almost certainly why: MicroPython's
    Python-level machine.Pin() only recognizes pins in that stock board's
    table. The native waveshare_lcd driver still works fine with GPIO 37/34
    (it calls the Pico SDK's raw gpio_init() directly in C, bypassing
    machine.Pin's validation entirely) -- this is Python-level-only.
    Every pin creation here is wrapped so one invalid pin doesn't crash
    boot.py and block main.py from running at all -- but if GPIO 39
    specifically fails, the power latch is NOT actually asserted on this
    firmware build, and the original "only powered while holding the
    button" symptom this file was written to fix may be back. Real fix
    needs either a different machine.Pin-valid GPIO if PIN_SYS_EN is
    actually wired to one (unconfirmed), or rebuilding this firmware with
    a proper board definition for the real chip instead of RPI_PICO2."""
    try:
        return Pin(num, Pin.OUT, value=value)
    except ValueError as e:
        print("boot.py: GPIO", num, "unavailable:", e)
        return None

# Hold system power latch HIGH immediately (GPIO 39 per board schematic,
# confirmed correct under the old Picoware firmware -- see _try_pin's
# docstring for why this may now fail on the new firmware).
_sys_en = _try_pin(39, 1)

# Hold LCD panel power enable HIGH immediately. These pins (37/25/34/20-24)
# match PIN_PWR_EN/PIN_CS/PIN_RST/PIN_SCLK/PIN_DIO0-3 in the currently-flashed
# firmware's own source (Waveshare/RP2350-Touch-LCD-3.49/src/MicroPython/
# waveshare_lcd/qspi_pio.h). The native waveshare_lcd driver re-inits these
# itself in its own init() (via raw SDK calls, not machine.Pin), so this is
# just pre-driving them during the boot.py window before that happens.
_pwr = _try_pin(37, 1)

# Also init LCD power pins to create load on power rail
_cs  = _try_pin(25, 1)
_rst = _try_pin(34, 1)

# Keep all data pins low (not floating)
for p in [20, 21, 22, 23, 24]:
    _try_pin(p, 0)

time.sleep_ms(100)
