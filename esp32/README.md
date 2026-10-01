# RelayLink Mark II — ESP32

Separate Arduino/PlatformIO firmware for an **ESP-32S NodeMCU board (USB-C, CH340C, 4 MB flash)**
and a **GERUI 1.77/1.8-inch 128×160 ST7735 SPI TFT**. The supplied display listing
explicitly identifies ST7735 and 3.3 V operation, matching the selected driver and
wiring. The exact ST7735 initialization variant still needs checking on hardware.
All existing Raspberry Pi code, installer, and services remain at the repository root.

The board target is `nodemcu-32s`, matching the NodeMCU ESP-32S family shown in
the supplied product listing. See the [PlatformIO board definition](https://docs.platformio.org/en/stable/boards/espressif32/nodemcu-32s.html).
USB-C/CH340C provides the programming and serial connection; the application GPIO
assignments remain exactly as supplied. Match wiring to the GPIO labels printed
on the board, since clone header layouts can differ.

## Wiring

Numbers are ESP32 GPIO numbers, not board header positions.

| Connection | GPIO / rail |
| --- | --- |
| TFT SCL / SCK | GPIO18 |
| TFT SDA / MOSI | GPIO23 |
| TFT CS | GPIO27 |
| TFT A0 / DC | GPIO21 |
| TFT RES / RESET | GPIO22 |
| TFT VCC and BL / LED / backlight | 3V3 |
| TFT GND | GND |
| Encoder CLK | GPIO34 |
| Encoder DT | GPIO35 |
| Encoder SW | GPIO4 (internal pull-up) |
| Encoder + / GND | 3V3 / GND |
| Power LED | GPIO12 |
| I/O LED | GPIO14 |
| Link LED | GPIO16 |
| Fan LED | GPIO17 |
| Warn LED | GPIO25 |
| Temp LED | GPIO26 |
| Passive piezo + / − | GPIO19 / GND |

The pictured display header reads `GND VCC SCL SDA RES DC CS BL`.
Here `SCL` and `SDA` are SPI clock and MOSI, not I²C signals; `RES` is reset,
`DC` is the original A0/DC connection, and `BL` is backlight power.

Each LED connects from its GPIO through a 220–330 Ω resistor and LED to GND
(active high). The fan LED is an indicator; there is no fan motor output or local
tachometer input in this wiring. The backlight is always powered, without PWM.

**GPIO34/35 are input-only and have no internal pull-ups.** The KY-040 module's on-board pull-ups
supply them, so its `+` pin must be on 3V3. SW on GPIO4 uses the internal pull-up.
If rotation always counts one way, DT is floating: check `+`.
Encoder contacts pull signals to GND.
Use 3.3 V logic throughout. This map requires GPIO16/17 to be available: ESP32-WROVER
modules reserve them for PSRAM. It is not a pin map for ESP32-C3/S2/S3 boards.
See [Espressif's hardware notes](https://docs.espressif.com/projects/esp-faq/en/latest/hardware-related/hardware-design.html).

## Build and flash

Install PlatformIO Core or its VS Code extension. From the repository root:

```bash
cp esp32/.env.example esp32/.env   # then fill in WIFI_SSID / WIFI_PASSWORD (2.4 GHz only)
pio run -d esp32
pio run -d esp32 -t upload --upload-port /dev/ttyUSB0
pio device monitor -b 115200 -p /dev/ttyUSB0
```

Choose the serial port for your board. Without `.env` the firmware builds and runs
offline. `.env`, `relaylink_config.h` and `.pio/` are gitignored. Display and
telemetry thresholds live in `include/config.example.h`; to change them, copy it to
`include/relaylink_config.h`, which then takes precedence.
Wi-Fi credentials are compiled into the firmware; keep firmware binaries private.
The platform is pinned to Espressif32 6.9.0 / Arduino-ESP32 2.0.17, including its
channel-based LEDC API. Upgrading to Arduino 3.x requires adapting that API.

Default display initialization is `INITR_BLACKTAB`, rotation 0 (portrait).
The product photo does not establish the initialization variant; the blue PCB
does not determine the driver's tab setting. Verify colors and image alignment
on the physical display before choosing a different `displayTab` value.
Change `displayTab` for your panel's ST7735 variant and rotation to 2 if upside down.
Adjust `encoderReverse` or `encoderTransitionsPerDetent` if direction or detents
do not match your encoder. SPI has no MISO connection.

## Interface and monitoring

On boot the RelayDynamics logo fades in and out while a short melody plays and the
LEDs chase. The panel then shows one page per rack node (`include/nodes.h`), followed by
an Internet page. **Rotate** to change page; the dots at the bottom show where you are.

Each node page has four gauges (CPU, RAM, disk, temperature), plus uptime and disk
throughput. Gauges turn green, amber, or red. Hosts that are down show `NO RESPONSE`.
Nodes marked `hostMetrics=false` in `nodes.h` show status only.
The Internet page shows TCP connect time to 1.1.1.1:443 and 8.8.8.8:53, Wi-Fi
signal, and recent failed-check percentage.

Data comes from Prometheus over plain HTTP (`PROMETHEUS_URL` in `.env`, e.g.
`http://192.168.1.10:9090`), queried every 10 s with one query per metric; the PromQL
is in `kQueries` in `src/main.cpp`. With `PROMETHEUS_URL` empty the panel runs in
**DEMO** mode with synthetic data, including a repeating Atlas overheat.

### LEDs

| LED | Meaning |
| --- | --- |
| Power | Firmware running |
| I/O | Flickers while any node's disks are busy (above 1 MB/s) |
| Link | Solid: Wi-Fi up and internet reachable. Slow blink: Wi-Fi up, internet down. Off: no Wi-Fi |
| Warn | Blinks while any alert is unacknowledged |
| Temp | Blinks for an unacknowledged temperature alert; steady while an acknowledged one persists |
| Fan | Reserved (off) |

### Alerts

An alarm triggers after its condition holds for several polls (`debounce` in
`include/config.example.h`) and clears with hysteresis. A new alert shows a full-screen
message (what, which node, value and limit), plays a short chirp once, and blinks Warn
(and Temp). **Rotate or click** to dismiss the popup (a red strip stays at the bottom);
**hold the knob 2 s** to clear all alerts (a progress bar fills while you hold).

To avoid spam, each alarm may alert at most twice (`maxAlertsPerAlarm`). Further
triggers are muted: no popup, sound, or blinking. The node page shows a red
`! TEMP x3 MUTED` note instead. On that node page, **hold 2 s** with no popup showing to
reset its muted counters. Counters are kept in RAM and reset on reboot.
Alarm kinds: node down, temperature, CPU, RAM, disk, internet down, Wi-Fi lost, and
Prometheus unreachable.

## Validation

Host tests for encoder/button handling, the alarm engine (debounce, hysteresis,
acknowledge, mute-after-two), and melody timing:

```bash
for t in controls alarms melody; do
  g++ -std=c++11 -Wall -Wextra -Werror -Iesp32/include esp32/tests/${t}_test.cpp -o /tmp/relaylink-$t-test && /tmp/relaylink-$t-test
done
pio run -d esp32
```

After PlatformIO has downloaded ArduinoJson, test Prometheus vector parsing:

```bash
g++ -std=c++11 -Wall -Wextra -Werror -Iesp32/include -Iesp32/.pio/libdeps/nodemcu32s/ArduinoJson/src esp32/tests/telemetry_test.cpp -o /tmp/relaylink-telemetry-test
/tmp/relaylink-telemetry-test
```

On hardware, confirm the screen orientation/colors, one page per encoder detent,
the LEDs, the startup logo and melody, and two-second holds.
With telemetry configured, disconnect Wi-Fi and stop Prometheus to verify fault,
stale-data, acknowledgement, and recovery behavior. Physical hardware validation
is required before relying on the indicators.
