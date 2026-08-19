# RelayLink Mark II

RelayLink is a lightweight Raspberry Pi rack controller built around a native 128×160 display. It renders system status, rack telemetry, warnings, LED diagnostics, a number converter, and a real PTY-backed local terminal without X11 or Wayland.

## Features

- One logical 128×160 frame shared by the SPI TFT and optional HDMI mirror.
- Exclusive TFT ownership with fbcon/getty cleanup and duplicate-writer detection.
- HDMI hotplug, nearest-neighbor scaling, preserved aspect ratio, and black borders.
- Real local shell with ANSI rendering and USB keyboard input.
- `CTRL+SHIFT+L` enters terminal mode from any page; a short rotary press exits it.
- Raspberry Pi, network, Prometheus node, warning, fan, power, and storage monitoring.
- Six non-blocking status LEDs plus a dedicated hardware-test page.
- Decimal `i32` to binary and hexadecimal conversion on the `CONVERTER` page.
- Localhost-only control API and an optional desktop control application over SSH.

## Repository layout

- `relaylink_panel.py` — application entry point, pages, monitoring, and input state.
- `relaylink_display.py` — single-frame TFT and HDMI output pipeline.
- `relaylink_terminal.py` — PTY shell and Linux evdev keyboard handling.
- `relaylink_core.py` — warnings and LED controller.
- `relaylink_control_api.py` — authenticated localhost device API.
- `relaylink-control/` — optional browser-based desktop controller.
- `system/` — systemd unit, display takeover, system setup, and udev rule.
- `config.example.json` — public defaults without machine-specific credentials.
- `tests/` — unit and architecture tests.

## Installation

Run on the Raspberry Pi:

```bash
./install.sh
sudo reboot
```

The installer:

1. Installs the application in `/opt/rackpanel`.
2. Creates the unprivileged `relaylink` service account.
3. Merges existing local settings with `config.example.json`.
4. Generates a random control API token if none exists.
5. Disables competing tty1/fbcon and desktop display ownership.
6. Creates a timestamped backup and prints a rollback command.

The installed `/opt/rackpanel/config.json` is local state and must never be committed. See [SECURITY.md](SECURITY.md) for the repository's secret-handling policy.

## Hardware mapping (BCM)

The existing SPI display wiring remains unchanged: MOSI 10, SCLK 11, CS 8, DC 25, RESET 24, and optional backlight 18.

| Function | GPIO |
| --- | ---: |
| Encoder CLK | 17 |
| Encoder DT | 27 |
| Encoder SW | 22 |
| Power LED | 26 |
| I/O LED | 5 |
| Link LED | 6 |
| Fan LED | 12 |
| Warning LED | 13 |
| Temperature LED | 16 |

## Controls

- Rotate: move between pages with wrap-around.
- Short press: activate the selected LED test; in terminal mode, exit immediately.
- Hold for at least three seconds: acknowledge active warnings in RelayLink mode.
- `CTRL+SHIFT+L`: open terminal mode from any RelayLink page.
- `CONVERTER`: type a decimal `i32`, press Enter, and use Backspace to edit.

Negative converter values use 32-bit two's-complement binary and hexadecimal formatting, matching Rust's signed integer formatting.

## Configuration

Copy values from `config.example.json` into the installed configuration only when customization is required. In particular, set `prometheus_url`, expected rack nodes, framebuffer selection, and any optional fan tachometer GPIO for the target device.

Node states are `online`, `offline`, `maintenance`, `disabled`, or `monitor`. Only nodes explicitly expected to be online produce unreachable alerts.

## Desktop control application

```bash
./relaylink-control/start.sh
```

Open `http://127.0.0.1:8877`. The controller stores its settings under the user's XDG configuration directory with mode `0600`, opens an SSH tunnel, and never exposes the device API beyond localhost.

## Diagnostics

```bash
sudo systemctl status rackpanel --no-pager
sudo journalctl -u rackpanel -b --no-pager
cat /sys/class/graphics/fb0/virtual_size
cat /sys/class/graphics/fb0/bits_per_pixel
cat /sys/class/graphics/fb0/stride
cat /sys/class/vtconsole/vtcon*/bind
sudo fuser -v /dev/fb0
```

The configured TFT framebuffer must be 128×160 at 16, 24, or 32 bits per pixel. HDMI and keyboard support are optional; the TFT remains the primary display.

## Testing

```bash
python3 -m unittest discover -s tests -v
bash -n install.sh
sh -n system/relaylink-display-takeover.sh
sh -n system/relaylink-system-setup.sh
```
