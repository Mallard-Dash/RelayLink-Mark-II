# RelayLink TFT diagnostic

Display-only test for the pictured Unvision M180-128160-RGB-8-V1.0,
labelled ST7735S / 128x160 / 4-line SPI, connected to a NodeMCU-32S.
Diagnostic v3 uses explicit hardware SPI pins at **100 kHz**, including the
initialization commands (the driver's virtual `begin()` is overridden to enforce
this). The previous software SPI test did not impose a specific clock rate.
It starts with BLACKTAB and holds its final image indefinitely, without automatic
resets or variant changes. Other peripherals can remain disconnected.
The RelayLink application and Raspberry Pi code are untouched.

## Wiring

| TFT label | ESP32 |
| --- | --- |
| VCC | 3V3 |
| GND | GND |
| SCL/SCK | GPIO18 |
| SDA/MOSI | GPIO23 |
| CS | GPIO27 |
| A0/DC | GPIO21 |
| RESET/RES | GPIO22 |
| LED / BL | 3V3 |

`SDA` on this SPI display means MOSI; it is not an I2C connection.

## Commands

Run from this directory:

```bash
pio run
pio run --target upload
pio device monitor
```

Or from the repository root:

```bash
pio run -d relaylink-tft-diagnostic -t upload --upload-port /dev/ttyUSB0
pio device monitor -d relaylink-tft-diagnostic -p /dev/ttyUSB0
```

Close any existing serial monitor before uploading. After opening the monitor,
press EN/reset, not BOOT. DTR and RTS default to inactive in this project.
Uploading replaces the running firmware with this diagnostic; restore the app
with `pio run -d esp32 -t upload --upload-port /dev/ttyUSB0` from the repository root.

The serial monitor uses 115200 baud and prints `DIAGNOSTIC v3 - FIXED 100 kHz`.
The display draws red, green, blue, white and black, then text and a border.
At this deliberately low rate each full-screen write takes several seconds;
allow around 30 seconds for the sequence. It then holds the image indefinitely.
A heartbeat every five seconds confirms that the program is alive without
writing pixels or resetting the display.

Type in the serial monitor (Enter is harmless if needed):

- `b`: initialize and redraw with BLACKTAB.
- `g`: initialize and redraw with GREENTAB.
- `r`: initialize and redraw with REDTAB.
- `i`: toggle inversion without resetting or redrawing.
- `t`: repeat the current test.

Commands are processed once the image reaches HOLD. Note whether the corruption
appears while drawing or whether an initially stable image changes during HOLD.
The panel receives no further pixel writes during HOLD unless you request them.

If all three variants leave the display white, a tab change alone has not solved
the issue. Serial progress confirms only that commands were sent: this wiring
has no readback or controller detection. Check continuity and power at the panel,
including CS, DC and RESET, with power disconnected for continuity measurements.
The photo hides the header labels, so verify the replacement panel's printed pin
order rather than assuming it matches the previous module. Do not change to 5 V
based on the appearance of components on the back of the board.

## DesktopBuddy comparison

The supplied DesktopBuddy33 archive uses Adafruit_ST7735, BLACKTAB, hardware SPI,
rotation 3, and two consecutive initializations (setup and DisplayEngine::begin).
The `buddy_reference` environment reproduces that display setup with our pinned
library versions; the archive does not specify its original dependency versions.
It draws colors then holds a labelled landscape image. No network/audio code or
private configuration from the archive is copied.

With USB disconnected and all other peripherals disconnected, move only:

| TFT | Previous ESP32 GPIO | DesktopBuddy test GPIO |
| --- | --- | --- |
| CS | 27 | 5 |
| DC | 21 | 16 |
| RES | 22 | 17 |

Keep SCL=18, SDA=23, VCC/BL=3V3, and GND=GND. From the repository root:

```bash
pio run -d relaylink-tft-diagnostic -e buddy_reference -t upload --upload-port /dev/ttyUSB0
pio device monitor -d relaylink-tft-diagnostic -e buddy_reference -p /dev/ttyUSB0
```

Press EN/reset. Confirm `DESKTOPBUDDY DISPLAY REFERENCE TEST` in serial output.
This comparison changes pins, rotation, clock behavior and initialization count;
a success does not by itself identify which difference matters. Restore the
original control-pin wiring before returning to `nodemcu32s` or the RelayLink app.
The default environment remains the existing 100 kHz diagnostic.
