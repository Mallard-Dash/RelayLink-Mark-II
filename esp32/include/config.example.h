#pragma once
// Wi-Fi and Prometheus values come from esp32/.env (see .env.example). Empty = offline.
// Copy to relaylink_config.h (gitignored) only to override the settings below.
#if __has_include("relaylink_env.h")
#include "relaylink_env.h"
#endif
#ifndef RELAYLINK_WIFI_SSID
#define RELAYLINK_WIFI_SSID ""
#endif
#ifndef RELAYLINK_WIFI_PASSWORD
#define RELAYLINK_WIFI_PASSWORD ""
#endif
#ifndef RELAYLINK_PROMETHEUS_URL
#define RELAYLINK_PROMETHEUS_URL ""
#endif
namespace Config {
constexpr char wifiSsid[] = RELAYLINK_WIFI_SSID;
constexpr char wifiPassword[] = RELAYLINK_WIFI_PASSWORD;
// Plain-HTTP Prometheus on the LAN, no trailing slash, e.g. http://192.168.1.10:9090.
// Empty = DEMO mode: synthetic node data so the UI and alarms can be tried offline.
constexpr char prometheusUrl[] = RELAYLINK_PROMETHEUS_URL;

constexpr unsigned pollMs = 10000;       // Prometheus polling period
constexpr unsigned staleMs = 45000;      // Data older than this shows "--"
constexpr unsigned internetCheckMs = 10000;
constexpr char internetHostA[] = "1.1.1.1";   // TCP connect checks
constexpr unsigned short internetPortA = 443;
constexpr char internetHostB[] = "8.8.8.8";
constexpr unsigned short internetPortB = 53;

// Alarms: warn = trigger at/above, reset = clear at/below (hysteresis),
// debounce = consecutive polls above warn before the alarm triggers.
constexpr float tempWarn = 80.0f, tempReset = 75.0f;   // degrees C
constexpr float cpuWarn = 95.0f, cpuReset = 85.0f;     // percent
constexpr float ramWarn = 92.0f, ramReset = 88.0f;
constexpr float diskWarn = 90.0f, diskReset = 85.0f;
constexpr unsigned char tempDebounce = 2, loadDebounce = 4, downDebounce = 2, internetDebounce = 3;
constexpr unsigned char maxAlertsPerAlarm = 2;  // 3rd+ trigger is muted and noted on the node page
constexpr unsigned holdMs = 2000;               // Hold the knob this long to clear alarms
constexpr float ioActivityBytesPerSec = 1048576.0f;  // Disk activity (all disks of a node) that lights the I/O LED

constexpr bool soundEnabled = true;
constexpr bool encoderReverse = false;
// ST7735 tab type: INITR_BLACKTAB, INITR_GREENTAB, or INITR_REDTAB.
constexpr unsigned char displayTab = INITR_BLACKTAB;
constexpr unsigned char displayRotation = 0; // Portrait. Use 2 to flip 180 degrees.
// The ST7735 RAM is 132x162 but the picture is 128x160. These shift the picture window in RAM
// (rotation 0 is mirrored, so raising them moves the picture right/down). Pixels outside the
// window are cleared to black at start-up, so a wrong value shows as a black strip, not noise.
constexpr unsigned char displayColStart = 4, displayRowStart = 2;
}
