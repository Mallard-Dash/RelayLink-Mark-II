# DesktopBuddy USB probe

Read-only identification of the DesktopBuddy board over USB (2026-09-28).
Nothing was flashed or erased. Raw output: `chip-info.txt` (esptool `flash_id`)
and `boot-log.txt` (20 s of serial at 115200 baud).

## Hardware

| Item | Value |
| --- | --- |
| USB-serial bridge | Silicon Labs CP2102 (`10c4:ea60`) — the RelayLink NodeMCU uses a CH340C |
| Chip | ESP32-D0WD-V3, revision v3.1, dual core 240 MHz, Wi-Fi + BT |
| Crystal | 40 MHz |
| Flash | 4 MB (manufacturer 0x5e, device 0x4016) |

## Firmware (from the serial log)

- Serial runs at **115200 baud**; opening the port resets the board.
- `[AUDIO]` I2S input: DIN=GPIO22, BCLK=GPIO14, LRC=GPIO32, 8000 Hz.
- `[SPEAKER]` MAX98357A I2S amplifier plays a start-up melody.
- `[MIC]` level/trigger logging, then Wi-Fi connects and it prints `RSSI=` continuously.
- Display pins per the DesktopBuddy source archive: CS=5, DC=16, RES=17, SCL=18, SDA=23,
  ST7735 BLACKTAB, rotation 3. GPIO22 is used for audio, so this board cannot use the
  RelayLink RES=22 mapping.

## Observed

During one capture the log showed ~80 consecutive `POWERON_RESET` boots. On the
ESP32 an EN-pin reset reports the same code, and the probe's serial opens toggle the
CP2102 reset lines, so these were most likely caused by the probing itself. The
owner saw no restarts on the device, and its display works normally.
