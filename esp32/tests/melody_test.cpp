#include <cassert>
#include "melody.h"

int main() {
    uint32_t total = melodyLength(kStartupMelody, kStartupNotes);
    assert(total < 3600);  // must finish inside the 4.2 s splash that starts it at 0.3 s
    for (size_t i = 0; i < kStartupNotes; ++i)
        assert(kStartupMelody[i].hz0 <= 800 && kStartupMelody[i].hz1 <= 800 &&
               kStartupMelody[i].v0 <= kFullDuty && kStartupMelody[i].v1 <= kFullDuty);

    // Drive spin-up glides upward and gets louder.
    ToneOut a = toneAt(kStartupMelody, kStartupNotes, 0);
    ToneOut b = toneAt(kStartupMelody, kStartupNotes, 200);
    assert(a.hz == 250 && a.duty == 100);
    assert(b.hz > 250 && b.hz < 700 && b.duty > a.duty);

    // Chatter: first burst at 620 Hz, silent gap after it, next burst at 410 Hz.
    uint32_t chatter = 400 + 80;
    assert(toneAt(kStartupMelody, kStartupNotes, chatter + 10).hz == 620);
    assert(toneAt(kStartupMelody, kStartupNotes, chatter + 35).hz == 0);
    assert(toneAt(kStartupMelody, kStartupNotes, chatter + 60).hz == 410);

    // "Ready": steady 800 Hz beep, then a 600 Hz tone that decays.
    uint32_t ready = chatter + 14 * 50 + 90;
    assert(toneAt(kStartupMelody, kStartupNotes, ready + 50).hz == 800);
    ToneOut early = toneAt(kStartupMelody, kStartupNotes, ready + 160 + 80 + 10);
    ToneOut late = toneAt(kStartupMelody, kStartupNotes, ready + 160 + 80 + 200);
    assert(early.hz == 600 && late.hz == 600 && late.duty < early.duty);

    assert(toneAt(kStartupMelody, kStartupNotes, total).hz == 0);
    assert(toneAt(kStartupMelody, kStartupNotes, total + 1000).duty == 0);
    assert(toneAt(kAlertMelody, kAlertNotes, 10).hz == 1047);
    assert(toneAt(kAlertMelody, kAlertNotes, 360).hz == 0);
    assert(toneAt(kAlertMelody, kAlertNotes, 400).hz == 784);
    assert(toneAt(kClearMelody, kClearNotes, 0).hz == 600);
}
