#pragma once
#include <stddef.h>
#include <stdint.h>

// One piece of a sound: pitch glides hz0 -> hz1 and volume fades v0 -> v1 over `ms`.
// Volume is the PWM duty out of 128 (128 = 50% = loudest for a piezo; 0 = silence).
// A steady tone has hz0 == hz1; a rest has hz = 0.
struct Tone { uint16_t hz0, hz1, ms; uint8_t v0, v1; };
struct ToneOut { unsigned hz; unsigned duty; };
constexpr unsigned kFullDuty = 128;

inline uint32_t melodyLength(const Tone* tones, size_t count) {
    uint32_t total = 0;
    for (size_t i = 0; i < count; ++i) total += tones[i].ms;
    return total;
}
// What to output `elapsed` ms after the sound started; {0, 0} = silence or finished.
inline ToneOut toneAt(const Tone* tones, size_t count, uint32_t elapsed) {
    uint32_t start = 0;
    for (size_t i = 0; i < count; ++i) {
        const Tone& t = tones[i];
        uint32_t end = start + t.ms;
        if (elapsed < end) {
            float f = t.ms ? float(elapsed - start) / t.ms : 0.0f;
            unsigned hz = unsigned(t.hz0 + (float(t.hz1) - t.hz0) * f + 0.5f);
            unsigned duty = unsigned(t.v0 + (float(t.v1) - t.v0) * f + 0.5f);
            return (hz && duty) ? ToneOut{hz, duty} : ToneOut{0, 0};
        }
        start = end;
    }
    return ToneOut{0, 0};
}

// Boot sound "mainframe POST": a drive spin-up, a burst of data chatter (fixed pseudo-random
// pitches, like seek noise), then a calm two-tone "system ready". Played in buzz mode (see
// main.cpp): the pitches here are the gate rate of a 4 kHz carrier, so they stay at 250-800 Hz.
#define CHATTER(hz) {hz, hz, 25, 128, 128}, {0, 0, 25, 0, 0}
const Tone kStartupMelody[] = {
    {250, 700, 400, 100, 128}, {0, 0, 80, 0, 0},
    CHATTER(620), CHATTER(410), CHATTER(740), CHATTER(530), CHATTER(350), CHATTER(680), CHATTER(470),
    CHATTER(590), CHATTER(390), CHATTER(710), CHATTER(440), CHATTER(560), CHATTER(650), CHATTER(500),
    {0, 0, 90, 0, 0},
    {800, 800, 160, 128, 128}, {0, 0, 80, 0, 0},
    {600, 600, 260, 128, 0},
};
#undef CHATTER
// New alert: two soft bell pings, falling, played once.
const Tone kAlertMelody[] = {
    {1047, 1047, 40, 128, 128}, {1047, 1047, 300, 128, 0}, {0, 0, 40, 0, 0},
    {784, 784, 40, 128, 128}, {784, 784, 420, 128, 0},
};
// Alarms cleared: one short rising glide that fades out.
const Tone kClearMelody[] = {{600, 900, 200, 100, 0}};
constexpr size_t kStartupNotes = sizeof(kStartupMelody) / sizeof(Tone);
constexpr size_t kAlertNotes = sizeof(kAlertMelody) / sizeof(Tone);
constexpr size_t kClearNotes = sizeof(kClearMelody) / sizeof(Tone);
