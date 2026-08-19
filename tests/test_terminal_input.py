import unittest

try:
    from relaylink_terminal import KeyboardInput, PTYTerminal, TERMINAL_THEMES, ecodes, pyte
    RUNTIME_AVAILABLE = True
except ModuleNotFoundError:
    KeyboardInput = PTYTerminal = TERMINAL_THEMES = None
    ecodes = pyte = None
    RUNTIME_AVAILABLE = False


@unittest.skipUnless(RUNTIME_AVAILABLE, "terminal runtime dependencies unavailable")
class TerminalKeyboardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.hotkeys = 0
        self.writes = []
        self.relaylink_writes = []
        self.active = True
        self.keyboard = KeyboardInput(
            self._hotkey,
            lambda: self.active,
            self.writes.append,
            self.relaylink_writes.append,
        )

    def _hotkey(self) -> None:
        self.hotkeys += 1

    def test_control_and_navigation_sequences(self) -> None:
        self.keyboard.pressed.add("KEY_LEFTCTRL")
        self.assertEqual(self.keyboard._translate("KEY_C"), b"\x03")
        self.keyboard.pressed.clear()
        self.assertEqual(self.keyboard._translate("KEY_UP"), b"\x1b[A")
        self.assertEqual(self.keyboard._translate("KEY_TAB"), b"\t")

    @unittest.skipUnless(ecodes is not None, "evdev unavailable")
    def test_keys_route_to_relaylink_when_terminal_is_inactive(self) -> None:
        class Event:
            type = ecodes.EV_KEY
            value = 1

            def __init__(self, code):
                self.code = code

        self.active = False
        self.keyboard._event(Event(ecodes.KEY_4))
        self.assertEqual(self.relaylink_writes, [b"4"])
        self.assertEqual(self.writes, [])

    @unittest.skipUnless(ecodes is not None, "evdev unavailable")
    def test_reserved_hotkey_is_not_sent_to_terminal(self) -> None:
        class Event:
            type = ecodes.EV_KEY
            value = 1

            def __init__(self, code):
                self.code = code

        self.keyboard._event(Event(ecodes.KEY_LEFTCTRL))
        self.keyboard._event(Event(ecodes.KEY_LEFTSHIFT))
        self.keyboard._event(Event(ecodes.KEY_L))
        self.assertEqual(self.hotkeys, 1)
        self.assertEqual(self.writes, [])


    def test_terminal_default_background_is_black_and_text_is_visible(self) -> None:
        terminal = PTYTerminal({"theme": "relaylink", "terminal_font_size": 9, "terminal_margin": 2})
        terminal.stream.feed("relaylink")
        terminal.screen.cursor.hidden = True
        image = terminal.render()
        colors = image.getcolors(maxcolors=128 * 160) or []
        counts = {color: count for count, color in colors}
        self.assertEqual(image.getpixel((127, 159)), (0, 0, 0))
        self.assertGreater(counts.get((0, 0, 0), 0), 19_000)
        self.assertGreater(max(sum(color) for color in counts if color != (0, 0, 0)), 600)
        self.assertNotEqual(TERMINAL_THEMES["relaylink"]["foreground"], TERMINAL_THEMES["relaylink"]["background"])

    def test_gruvbox_terminal_keeps_black_background(self) -> None:
        terminal = PTYTerminal({"theme": "gruvbox", "terminal_font_size": 9, "terminal_margin": 2})
        terminal.stream.feed("gruvbox")
        terminal.screen.cursor.hidden = True
        image = terminal.render()
        colors = image.getcolors(maxcolors=128 * 160) or []
        counts = {color: count for count, color in colors}
        self.assertEqual(image.getpixel((127, 159)), (0, 0, 0))
        self.assertGreater(counts.get((0, 0, 0), 0), 19_000)
        self.assertGreater(max(sum(color) for color in counts if color != (0, 0, 0)), 600)
        self.assertEqual(terminal.colors["cursor"], "#fabd2f")


if __name__ == "__main__":
    unittest.main()
