#pragma once
#include <stdint.h>

namespace Pins {
constexpr uint8_t tftSck = 18, tftMosi = 23, tftCs = 27, tftDc = 21, tftReset = 22;
// CLK/DT are input-only pins with NO internal pull-ups: the KY-040 module's own pull-ups
// (powered from its + pin, which must be on 3V3) are required. SW (GPIO4) uses INPUT_PULLUP.
constexpr uint8_t encoderClk = 34, encoderDt = 35, encoderSw = 4;
// power is on GPIO12 (a strapping pin: the LED must not pull it high at boot); the fan LED is on 17.
constexpr uint8_t power = 12, io = 14, link = 16, fan = 17, warn = 25, temp = 26;
constexpr uint8_t leds[] = {power, io, link, fan, warn, temp};
constexpr uint8_t piezo = 19;
}
