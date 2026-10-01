#include <Arduino.h>

// Detects shorts between header pins: drive one pin, read the rest with pull-downs.
// Right-hand NodeMCU-32S header (TX0/RX0 excluded) plus the RelayLink LED pins.
const uint8_t pins[] = {23, 22, 21, 19, 18, 5, 17, 16, 4, 2, 15, 13, 12, 14, 27, 26, 25, 33, 32};
constexpr size_t pinCount = sizeof(pins) / sizeof(pins[0]);

void releaseAll() {
    for (uint8_t pin : pins) pinMode(pin, INPUT_PULLDOWN);
}

void runTest() {
    Serial.println("\n--- PIN BRIDGE TEST ---");
    releaseAll();
    delay(5);
    for (uint8_t pin : pins) {
        if (digitalRead(pin)) Serial.printf("GPIO%d reads HIGH while idle (external pull-up or short to 3V3)\n", pin);
    }
    bool bridged = false;
    for (uint8_t driven : pins) {
        releaseAll();
        pinMode(driven, OUTPUT);
        digitalWrite(driven, HIGH);
        delay(2);
        for (uint8_t other : pins) {
            if (other != driven && digitalRead(other)) {
                Serial.printf("GPIO%d HIGH follows GPIO%d -> possible bridge\n", other, driven);
                bridged = true;
            }
        }
        digitalWrite(driven, LOW);
        delay(2);
        if (digitalRead(driven)) Serial.printf("GPIO%d cannot be driven LOW (short to 3V3?)\n", driven);
        pinMode(driven, INPUT_PULLDOWN);
        delay(2);
        pinMode(driven, INPUT_PULLUP);
        delay(2);
        bool canPullUp = digitalRead(driven);
        pinMode(driven, INPUT_PULLDOWN);
        if (!canPullUp) Serial.printf("GPIO%d stays LOW with pull-up (short to GND?)\n", driven);
    }
    Serial.println(bridged ? "RESULT: bridges found" : "RESULT: no bridges between tested pins");
}

void setup() {
    Serial.begin(115200);
    delay(500);
}

void loop() {
    runTest();
    delay(3000);
}
