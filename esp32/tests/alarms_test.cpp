#include <cassert>
#include "alarms.h"

// Drive one temperature reading per "poll": warn 80, reset 75, debounce 2.
static void temp(AlarmBook& b, int slot, float v) { b.observe(slot, AlarmTemp, true, v, 80, 75, 2); }

int main() {
    AlarmBook b;
    // Debounce: one hot reading is not enough.
    temp(b, 1, 90);
    assert(!b.s[1][AlarmTemp].active && b.unackedCount() == 0);
    temp(b, 1, 91);
    assert(b.s[1][AlarmTemp].active && b.s[1][AlarmTemp].unacked);
    assert(b.consumeNewAlert() && !b.consumeNewAlert());
    int slot; AlarmKind kind;
    assert(b.latestUnacked(slot, kind) && slot == 1 && kind == AlarmTemp);
    assert(b.unackedKind(AlarmTemp) && !b.steadyKind(AlarmTemp));

    // Acknowledge: stays active (steady), no longer unacked, never re-alerts while active.
    assert(b.acknowledgeAll() == 1);
    assert(b.unackedCount() == 0 && b.steadyKind(AlarmTemp));
    temp(b, 1, 95);
    assert(b.unackedCount() == 0 && !b.consumeNewAlert());

    // Hysteresis: 78 is between reset and warn, so it stays active; 75 clears.
    temp(b, 1, 78);
    assert(b.s[1][AlarmTemp].active);
    temp(b, 1, 75);
    assert(!b.s[1][AlarmTemp].active && !b.steadyKind(AlarmTemp));

    // Second trigger alerts again (onset 2).
    temp(b, 1, 85); temp(b, 1, 85);
    assert(b.s[1][AlarmTemp].onsets == 2 && b.s[1][AlarmTemp].unacked && !b.muted(1, AlarmTemp));
    assert(b.consumeNewAlert());
    b.acknowledgeAll();
    temp(b, 1, 60);

    // Third trigger is muted: active, but silent, and noted for the node page.
    temp(b, 1, 85); temp(b, 1, 85);
    assert(b.s[1][AlarmTemp].active && b.s[1][AlarmTemp].onsets == 3);
    assert(b.muted(1, AlarmTemp) && !b.s[1][AlarmTemp].unacked);
    assert(!b.consumeNewAlert() && b.unackedCount() == 0 && !b.steadyKind(AlarmTemp));
    uint8_t count = 0;
    assert(b.mutedNote(1, kind, count) && kind == AlarmTemp && count == 3);
    assert(!b.mutedNote(2, kind, count));
    // A fourth keeps counting but stays quiet.
    temp(b, 1, 60); temp(b, 1, 85); temp(b, 1, 85);
    assert(b.mutedNote(1, kind, count) && count == 4 && !b.consumeNewAlert());
    // Clearing the note resets the budget for that node only.
    b.clearMuted(1);
    assert(!b.mutedNote(1, kind, count));
    temp(b, 1, 60); temp(b, 1, 85); temp(b, 1, 85);
    assert(b.s[1][AlarmTemp].onsets == 1 && b.s[1][AlarmTemp].unacked);
    b.acknowledgeAll();

    // Resolving before acknowledging removes the pending alert.
    temp(b, 2, 90); temp(b, 2, 90);
    assert(b.unackedCount() == 1);
    temp(b, 2, 50);
    assert(b.unackedCount() == 0);

    // Invalid data (e.g. telemetry lost) neither triggers nor clears.
    temp(b, 3, 90); temp(b, 3, 90);
    b.acknowledgeAll();
    b.observe(3, AlarmTemp, false, 0, 80, 75, 2);
    assert(b.s[3][AlarmTemp].active);
    // ...and it restarts the debounce, so one stale gap cannot complete a streak.
    temp(b, 4, 90);
    b.observe(4, AlarmTemp, false, 0, 80, 75, 2);
    temp(b, 4, 90);
    assert(!b.s[4][AlarmTemp].active);

    // Flag alarms, and the most recent unacked alert wins.
    AlarmBook c;
    c.observeFlag(0, AlarmDown, true, true, 2);
    c.observeFlag(0, AlarmDown, true, true, 2);
    c.observeFlag(kGlobalSlot, AlarmInternet, true, true, 1);
    assert(c.unackedCount() == 2);
    assert(c.latestUnacked(slot, kind) && slot == kGlobalSlot && kind == AlarmInternet);
    c.observeFlag(kGlobalSlot, AlarmInternet, true, false, 1);
    assert(c.latestUnacked(slot, kind) && slot == 0 && kind == AlarmDown);
}
