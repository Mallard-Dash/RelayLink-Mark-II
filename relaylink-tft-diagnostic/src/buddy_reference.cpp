#include <Arduino.h>
#include <SPI.h>
#include <Adafruit_GFX.h>
#include <Adafruit_ST7735.h>

// Display configuration from DesktopBuddy33_animated_voice_fix.
// This environment requires different control-pin wiring from RelayLink.
constexpr uint8_t TFT_CS = 5, TFT_DC = 16, TFT_RST = 17;
constexpr uint8_t TFT_SCLK = 18, TFT_MOSI = 23, TFT_ROTATION = 3;
Adafruit_ST7735 tft(TFT_CS, TFT_DC, TFT_RST);

void setup() {
    Serial.begin(115200);
    delay(300);
    Serial.println("\nDESKTOPBUDDY DISPLAY REFERENCE TEST");
    Serial.println("REWIRE: CS=5 DC=16 RES=17; SCL=18 SDA=23");
    SPI.begin(TFT_SCLK, -1, TFT_MOSI, TFT_CS);
    tft.initR(INITR_BLACKTAB);
    tft.setRotation(TFT_ROTATION);
    // Original setup calls face.begin(), which repeats these two operations.
    tft.initR(INITR_BLACKTAB);
    tft.setRotation(TFT_ROTATION);

    const uint16_t colors[] = {ST77XX_RED, ST77XX_GREEN, ST77XX_BLUE,
                               ST77XX_WHITE, ST77XX_BLACK};
    const char* names[] = {"RED", "GREEN", "BLUE", "WHITE", "BLACK"};
    for (unsigned i = 0; i < 5; ++i) {
        Serial.println(names[i]);
        tft.fillScreen(colors[i]);
        delay(1500);
    }
    tft.drawRect(0, 0, tft.width(), tft.height(), ST77XX_GREEN);
    tft.setTextSize(1);
    tft.setTextColor(ST77XX_WHITE, ST77XX_BLACK);
    tft.setCursor(8, 16);
    tft.println("DESKTOPBUDDY REFERENCE");
    tft.setCursor(8, 40);
    tft.println("ST7735 BLACKTAB");
    tft.setCursor(8, 60);
    tft.println("CS5 DC16 RES17");
    Serial.println("Image drawn; holding without more display writes.");
}

void loop() {
    delay(5000);
    Serial.println("HOLD - DesktopBuddy reference");
}
