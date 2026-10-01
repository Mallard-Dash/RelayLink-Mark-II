#include <cassert>
#include "controls.h"
#include "pins.h"

int main() {
    const uint8_t pins[] = {Pins::tftSck, Pins::tftMosi, Pins::tftCs, Pins::tftDc,
        Pins::tftReset, Pins::encoderClk, Pins::encoderDt, Pins::encoderSw,
        Pins::power, Pins::io, Pins::link, Pins::fan, Pins::warn, Pins::temp, Pins::piezo};
    for (unsigned i = 0; i < sizeof(pins); ++i)
        for (unsigned j = i + 1; j < sizeof(pins); ++j) assert(pins[i] != pins[j]);
    Encoder encoder(3);
    assert(encoder.update(1) == 0);
    assert(encoder.update(0) == 0);
    assert(encoder.update(2) == 0);
    assert(encoder.update(3) == 1);
    assert(encoder.update(2) == 0);
    assert(encoder.update(0) == 0);
    assert(encoder.update(1) == 0);
    assert(encoder.update(3) == -1);
    // Contact bounce cancels; an impossible two-bit jump resets partial motion.
    assert(encoder.update(1) == 0);
    assert(encoder.update(3) == 0);
    assert(encoder.update(1) == 0);
    assert(encoder.update(2) == 0);
    assert(encoder.update(3) == 0);

    Button button;
    assert(button.update(true, 100) == Button::None);
    assert(button.update(false, 110) == Button::None);
    assert(button.update(true, 120) == Button::None);
    assert(button.update(true, 180) == Button::None);
    assert(button.update(false, 200) == Button::None);
    assert(button.update(false, 260) == Button::Click);
    assert(button.update(false, 300) == Button::None);
    assert(button.update(true, 400) == Button::None);
    assert(button.update(true, 460) == Button::None);
    assert(button.update(true, 3459) == Button::None);
    assert(button.update(true, 3460) == Button::Hold);
    assert(button.update(true, 3500) == Button::None);
    assert(button.update(false, 3600) == Button::None);
    assert(button.update(false, 3660) == Button::None);

    Button quick(2000);  // the panel clears alarms with a 2 second hold
    assert(quick.update(true, 0) == Button::None);
    assert(quick.update(true, 60) == Button::None);
    assert(quick.update(true, 2059) == Button::None);
    assert(quick.update(true, 2060) == Button::Hold);
    assert(quick.update(false, 2100) == Button::None);
    assert(quick.update(false, 2160) == Button::None);  // release after a hold is not a click

    // CLK encoder: one detent per falling CLK edge, DT decides direction.
    ClkEncoder clk(3000);
    clk.reset(1);
    assert(clk.update(0, 1, 10000) == 1);   // falling, DT high
    assert(clk.update(1, 1, 20000) == 0);   // rising edge never counts
    assert(clk.update(0, 0, 30000) == -1);  // falling, DT low
    assert(clk.update(1, 0, 30500) == 0);   // bounce: rising 0.5 ms later is ignored
    assert(clk.update(0, 0, 31000) == 0);   // bounce: second falling edge within the lockout
    assert(clk.update(1, 0, 40000) == 0);
    assert(clk.update(0, 1, 50000) == 1);
    assert(clk.update(0, 1, 50100) == 0);   // no change in level, no event
    assert(!elapsed(9, UINT32_MAX - 10, 21));
    assert(elapsed(10, UINT32_MAX - 10, 21));
}
