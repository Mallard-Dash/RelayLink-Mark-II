#include <Arduino.h>
#include <SPI.h>
#include <Adafruit_GFX.h>
#include <Adafruit_ST7735.h>

// Explicit hardware SPI pins; clock capped even during initialization.
// Control pins and clock can be overridden per environment via build flags.
#ifndef TFT_CS_PIN
#define TFT_CS_PIN 27
#endif
#ifndef TFT_DC_PIN
#define TFT_DC_PIN 21
#endif
#ifndef TFT_RST_PIN
#define TFT_RST_PIN 22
#endif
#ifndef TFT_SPI_HZ
#define TFT_SPI_HZ 100000
#endif
constexpr int8_t tftSck = 18, tftMosi = 23, tftCs = TFT_CS_PIN, tftDc = TFT_DC_PIN, tftReset = TFT_RST_PIN;

class SlowTft : public Adafruit_ST7735 {
public:
    SlowTft() : Adafruit_ST7735(&SPI, tftCs, tftDc, tftReset) {}
    void begin(uint32_t = 0) override {
        // commonInit() calls this virtually: initialization also runs at the fixed rate.
        Adafruit_ST77xx::begin(TFT_SPI_HZ);
        Serial.printf("SPI initialized at %d Hz\n", TFT_SPI_HZ);
    }
};
uint8_t selectedTab = INITR_BLACKTAB;
const char* selectedName = "BLACKTAB";

void fill(Adafruit_ST7735& tft, uint16_t color) {
    // Yield between rows during slow transfers.
    for (int y = 0; y < 160; ++y) {
        tft.drawFastHLine(0, y, 128, color);
        yield();
    }
}

void runVariant(uint8_t tab, const char* name) {
    // Fresh instance avoids carrying address offsets between tab variants.
    SlowTft tft;
    Serial.printf("\nTEST %s: reset and initialize (hardware SPI, %d Hz)\n", name, TFT_SPI_HZ);
    tft.initR(tab);
    tft.setRotation(0);
    tft.invertDisplay(false);
    Serial.println("Initialization commands sent; this is NOT a display acknowledgement.");

    const uint16_t colors[] = {ST77XX_RED, ST77XX_GREEN, ST77XX_BLUE, ST77XX_WHITE, ST77XX_BLACK};
    const char* names[] = {"RED", "GREEN", "BLUE", "WHITE", "BLACK"};
    for (unsigned i = 0; i < 5; ++i) {
        Serial.printf("%s: filling %s\n", name, names[i]);
        fill(tft, colors[i]);
        delay(1200);
    }
    tft.drawRect(0, 0, 128, 160, ST77XX_WHITE);
    tft.drawFastHLine(0, 79, 128, ST77XX_GREEN);
    tft.drawFastVLine(63, 80, 80, ST77XX_BLUE);
    tft.setTextColor(ST77XX_WHITE, ST77XX_BLACK);
    tft.setTextSize(1);
    tft.setCursor(8, 12);
    tft.println("RELAYLINK TFT TEST");
    tft.setCursor(8, 30);
    tft.println(name);
    tft.setCursor(8, 48);
    tft.println("128x160 ST7735S");
    tft.setCursor(8, 64);
    tft.printf("SPI %d Hz", TFT_SPI_HZ);
    Serial.printf("%s: HOLDING image; b/g/r selects tab, i toggles inversion, t redraws.\n", name);
    bool inverted = false;
    uint32_t lastHeartbeat = millis();
    for (;;) {
        if (Serial.available()) {
            char command = Serial.read();
            if (command == 'i') {
                inverted = !inverted;
                tft.invertDisplay(inverted);
                Serial.printf("Inversion %s\n", inverted ? "ON" : "OFF");
            }
            if (command == 'b' || command == 'g' || command == 'r' || command == 't') {
                if (command == 'b') { selectedTab = INITR_BLACKTAB; selectedName = "BLACKTAB"; }
                if (command == 'g') { selectedTab = INITR_GREENTAB; selectedName = "GREENTAB"; }
                if (command == 'r') { selectedTab = INITR_REDTAB; selectedName = "REDTAB"; }
                return;
            }
        }
        if (uint32_t(millis() - lastHeartbeat) >= 5000) {
            lastHeartbeat = millis();
            Serial.printf("HOLD %s, inversion %s; no pixel writes or resets\n", name, inverted ? "ON" : "OFF");
        }
        delay(10);
    }
}

void setup() {
    Serial.begin(115200);
    delay(1000);
    Serial.printf("\nRELAYLINK DISPLAY-ONLY DIAGNOSTIC v3 - FIXED %d Hz\n", TFT_SPI_HZ);
    Serial.printf("SCL=18 SDA=23 CS=%d DC=%d RES=%d; VCC/BL=3V3; GND=GND\n", tftCs, tftDc, tftReset);
    Serial.println("No Wi-Fi, encoder, LEDs or piezo are used.");
    SPI.begin(tftSck, -1, tftMosi, tftCs);
}

void loop() {
    runVariant(selectedTab, selectedName);
}
