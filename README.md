<p align="center">
  <img src="assets/relaydynamics-logo.png" alt="RelayDynamics" width="720">
</p>

<h1 align="center">RelayLink Mark II</h1>

<p align="center">
  <strong>A compact rack controller with ESP32 firmware and a preserved Raspberry Pi implementation.</strong><br>
  A RelayDynamics product.
</p>

The new [ESP32 firmware and wiring guide](esp32/README.md) lives in `esp32/` and uses the ESP32 pinout for the TFT, encoder, six LEDs, and passive piezo. It includes optional Wi-Fi/Prometheus monitoring. It targets the GERUI 1.77/1.8-inch 128×160 ST7735 display on an ESP-32S NodeMCU board (USB-C/CH340C); see the guide for setup and feature differences.

The **Raspberry Pi version remains intact** at the repository root. The rest of this README documents that version: RelayLink turns a Raspberry Pi 4 into a self-contained rack status panel. It drives a 128×160 SPI TFT without X11 or Wayland, mirrors the interface to HDMI when available, reads a rotary encoder, controls six status LEDs and a passive piezo, and collects local and Prometheus-backed system data.

> [!IMPORTANT]
> RelayLink takes exclusive ownership of the configured framebuffer and tty1. Read the [installation notes](#installation) before installing it on a Pi that also runs a desktop or local console.

## Highlights

| Area | What RelayLink provides |
| --- | --- |
| Display | One 128×160 logical frame shared by the SPI TFT and an optional HDMI mirror |
| Monitoring | Raspberry Pi health, storage, networking, rack nodes, warnings, fan status, and power state |
| Hardware UI | Rotary navigation, six non-blocking status LEDs, a passive-piezo sound identity, and a lamp-test page |
| Terminal | A real PTY-backed local shell with a black background, ANSI rendering, and USB-keyboard input |
| Converter | Signed 32-bit decimal input with binary and hexadecimal output |
| Remote control | A localhost-only API and an optional browser controller connected through SSH |
| Customization | Persistent sound enable/disable and RelayLink/Gruvbox theme selection on the TFT |
| Reliability | Exclusive display locking, automatic service restart, warning persistence, and installer rollback |

The on-device pages are `OVERVIEW`, `RASPBERRY PI`, `RACK NODES`, `NETWORK`, `WARNINGS`, `CONVERTER`, `LED TEST`, and `SETTINGS`.

## How it fits together

```mermaid
flowchart LR
    GPIO[Encoder, LEDs, and piezo] --> APP[RelayLink service]
    HOST[Pi sensors and OS] --> APP
    PROM[Prometheus] --> APP
    KEYBOARD[USB keyboard] --> APP
    APP --> TFT[128 x 160 TFT]
    APP --> HDMI[Optional HDMI mirror]
    APP --> API[Local control API]
    DESKTOP[Desktop controller] -->|SSH tunnel| API
```

## Requirements

- Raspberry Pi 4 with a 40-pin GPIO header.
- A 128×160 SPI TFT exposed as a Linux framebuffer.
- Raspberry Pi OS or another Debian-based, systemd-enabled distribution.
- The hardware listed in the [GPIO map](#gpio-map).
- A USB keyboard only if the local terminal or converter input is required.
- Prometheus only if remote rack-node telemetry is required.

The installer obtains the required Debian packages: Pillow, psutil, gpiozero, evdev, pyte, and the DejaVu fonts.

## GPIO map

Pin numbering in the application uses **BCM GPIO numbers**. The tables also include physical header pins so that the wiring can be checked directly against the Raspberry Pi 4 header.

> [!WARNING]
> Raspberry Pi GPIO uses 3.3 V logic and is not 5 V tolerant. Power down the Pi before changing wiring. Every status LED requires a 220–330 Ω series resistor.

### TFT display — SPI

| Physical pin | BCM / rail | TFT connection |
| ---: | --- | --- |
| 1 | 3.3 V | VCC |
| 6 | GND | GND |
| 12 | GPIO18 | BL / backlight |
| 18 | GPIO24 | RESET |
| 19 | GPIO10 / MOSI | SDA / MOSI |
| 22 | GPIO25 | DC / A0 |
| 23 | GPIO11 / SCLK | SCL / SCK |
| 24 | GPIO8 / CE0 | CS |

### Rotary encoder

| Physical pin | BCM / rail | Encoder connection |
| ---: | --- | --- |
| 11 | GPIO17 | CLK |
| 13 | GPIO27 | DT |
| 15 | GPIO22 | SW |
| 17 | 3.3 V | `+` |
| 14 | GND | GND |

### Status LEDs

| Physical pin | BCM | Indicator |
| ---: | ---: | --- |
| 37 | GPIO26 | Power |
| 29 | GPIO5 | I/O activity |
| 31 | GPIO6 | Link / network |
| 32 | GPIO12 | Fan status |
| 33 | GPIO13 | Warning |
| 36 | GPIO16 | Temperature |

The fan-status LED is only an indicator; it does not power or switch the fan motor.

### Piezo and fan power

| Physical pin | BCM / rail | Connection | Software status |
| ---: | --- | --- | --- |
| 35 | GPIO19 | Piezo `+` | PWM tone output |
| 39 | GND | Piezo `-` | Ground return |
| 4 | 5 V | Fan `+` | Direct power; not GPIO-controlled |
| 9 | GND | Fan `-` | Direct power; not GPIO-controlled |

RelayLink drives the passive piezo on GPIO19 with non-blocking PWM. Use a transistor driver for a louder buzzer or any sounder that exceeds GPIO current limits.

## Installation

Run the installer from this checkout on the Raspberry Pi:

```bash
./install.sh
sudo reboot
```

The installer validates the source, installs runtime dependencies, creates an unprivileged `relaylink` account, and deploys the application to `/opt/rackpanel`. It also:

- merges existing local settings with [`config.example.json`](config.example.json);
- generates a random control API token when one is not already configured;
- disables competing tty1, fbcon, and desktop display ownership;
- installs and enables `rackpanel.service`; and
- creates a timestamped backup and prints a rollback command.

Existing local configuration is preserved during upgrades. The live `/opt/rackpanel/config.json` contains machine-specific state and must not be committed.

Check the service after reboot:

```bash
sudo systemctl status rackpanel --no-pager
sudo journalctl -u rackpanel -b --no-pager
```

## Controls

| Input | Action |
| --- | --- |
| Rotate encoder | Move between pages with wrap-around |
| Short press | Activate the selected LED test; exit terminal mode immediately |
| Hold for 3 seconds | Acknowledge active warnings in RelayLink mode |
| `Ctrl` + `Shift` + `L` | Open terminal mode from any RelayLink page |
| Type on `CONVERTER` | Enter a decimal `i32`; use Enter to convert and Backspace to edit |
| Rotate on `SETTINGS` | Select `SOUNDS`, `THEME`, or `EXIT` |
| Short press on `SETTINGS` | Toggle all sounds, switch RelayLink/Gruvbox, or leave the menu |

Negative converter values use 32-bit two's-complement output, matching Rust signed-integer binary and hexadecimal formatting.

## Acoustic feedback

All sounds are short, mechanical tone sequences played by a dedicated worker. Display refreshes, monitoring, rotary input, and status LEDs continue while audio is active.

| Event | Acoustic character | Behaviour |
| --- | --- | --- |
| Startup | `DO ... tik ... DING-tik` | Plays while the extended startup splash remains visible |
| Warning | Alternating 740/520 Hz attention pattern | Repeats until the fault clears or is acknowledged |
| USB connected | `tik-tik-tonk` | Plays once when a physical USB device appears |
| USB disconnected | `tonk-tik-tik` | Plays once when a physical USB device disappears |
| Reboot | `dit-DOO ... tik-TIK` | Plays during an actual systemd shutdown/reboot cycle |

Acknowledging warnings, either with a three-second encoder hold or the desktop controller, immediately silences the warning sound and clears the WARN indicator. The underlying active fault remains visible as acknowledged and can re-arm after the configured repeat interval.

Frequencies and timings are centralized in `relaylink_sound.py`. Repeating two-tone patterns are reserved for warnings so future sounds remain consistent with the RelayLink acoustic language. All sound events, including startup, warning, USB, and reboot, can be muted together from `SETTINGS` and restored without restarting the service.

## Configuration

Public defaults live in [`config.example.json`](config.example.json). Edit the installed configuration when the target device needs different Prometheus settings, rack nodes, framebuffer selection, thresholds, network interfaces, sound enablement, USB event polling, or an optional fan tachometer input:

```bash
sudoedit /opt/rackpanel/config.json
sudo systemctl restart rackpanel.service
```

Node states are `online`, `offline`, `maintenance`, `disabled`, or `monitor`. Only nodes explicitly expected to be online produce unreachable alerts.

The configured TFT framebuffer must report 128×160 pixels at 16, 24, or 32 bits per pixel. HDMI and keyboard support are optional; the TFT remains the primary display.

Settings changed on the TFT are saved atomically in `/var/lib/rackpanel/settings.json` with mode `0600`. These preferences override the `sound_enabled` and `theme` defaults from `config.json` and survive service restarts and upgrades. Gruvbox changes the panel and terminal color palette; the terminal canvas remains black in both themes for reliable contrast.

## Desktop controller

Start the optional controller on a desktop or laptop:

```bash
./relaylink-control/start.sh
```

Then open <http://127.0.0.1:8877>. The controller stores its settings in the user XDG configuration directory with mode `0600` and reaches the Pi API through an SSH tunnel. The device API remains bound to localhost.

## Troubleshooting

```bash
# Service logs
sudo journalctl -u rackpanel -b --no-pager

# Framebuffer geometry
cat /sys/class/graphics/fb0/virtual_size
cat /sys/class/graphics/fb0/bits_per_pixel
cat /sys/class/graphics/fb0/stride

# Competing console or framebuffer owners
cat /sys/class/vtconsole/vtcon*/bind
sudo fuser -v /dev/fb0
```

If the service repeatedly restarts, begin with the journal. A wrong framebuffer path or geometry, a GPIO conflict, or another process holding the TFT are the most useful first checks. For piezo issues, look for `SOUND:` messages and confirm physical pin 35 maps to BCM19. Terminal text should render on a pure black background; changing theme affects its ANSI colors but not that background.

## Project structure

```text
relaylink_panel.py          Main application, pages, monitoring, and input state
relaylink_display.py        TFT ownership and optional HDMI mirroring
relaylink_terminal.py       PTY shell and evdev keyboard input
relaylink_sound.py          Non-blocking piezo sequences and playback worker
relaylink_settings.py       Persistent sound and theme preferences
relaylink_core.py           Warning model and LED controller
relaylink_control_api.py    Authenticated localhost device API
relaylink-control/          Optional browser-based desktop controller
system/                     systemd unit, display takeover, setup, and udev rule
config.example.json         Safe public configuration defaults
install.sh                  Validating installer with backup and rollback
tests/                      Unit, configuration, and architecture tests
```

## Development and testing

The unit tests use standard `unittest` discovery:

```bash
python3 -m unittest discover -s tests -v
bash -n install.sh
sh -n system/relaylink-display-takeover.sh
sh -n system/relaylink-system-setup.sh
```

## Security

Do not commit `config.json`, tokens, credentials, generated state, logs, or private deployment data. The control API is intentionally restricted to `127.0.0.1`; use the supplied SSH-tunnel workflow for remote access instead of exposing its port directly.

See [`SECURITY.md`](SECURITY.md) for reporting guidance and the repository secret-handling policy.
