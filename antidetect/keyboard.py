"""
Keys of the text that humanize types, on the layouts that the person of a profile would have.

A site can compare `event.key` with `navigator.keyboard.getLayoutMap().get(event.code)`: a German
layout has 'z' on KeyY. The browser names one layout, letters that it lacks come from others.
"""
import json
import math
import sys
from bisect import bisect_right
from collections.abc import Awaitable, Callable, Container
from functools import lru_cache, partial
from operator import attrgetter, itemgetter
from typing import Any
from unicodedata import normalize

from pydantic import JsonValue

from antidetect.constants import (
    ALT_KEY,
    ALT_MODIFIER,
    ALTGR_KEYS_BY_OS,
    COMPOSITION_KEYCODE,
    INSERTED_SIGN_PATTERN,
    KEY_ALTGR,
    KEY_LEVELS,
    KEY_SHIFT,
    KEYBOARD_BY_LANGUAGE,
    KEYBOARD_CODES,
    KEYBOARD_LAYOUTS_PATH,
    KEYCODE_BY_CODE,
    MAC_COMMANDS_BY_SHORTCUT,
    MAC_KEYCODE_BY_CHAR,
    MODIFIER_BY_KEY,
    SHIFT_KEY,
    SHIFT_MODIFIER,
    TYPING_ORDER,
)
from antidetect.hand import ProfileHand
from antidetect.structures import (
    KeyboardTable,
    KeyStroke,
    ModifierKey,
    PlannedKey,
)


class KeyboardLayout:
    """
    Characters of a keyboard layout and the strokes that type them.
    """

    def __init__(self, table: KeyboardTable, is_mac: bool):
        self.dead: dict[str, str] = table.dead
        self.is_mac: bool = is_mac
        self.keycode_by_code: dict[str, int] = KEYCODE_BY_CODE | table.keycodes
        rows: list[str] = [
            row.ljust(len(KEYBOARD_CODES))
            for row in (*table.rows, '', '', '')[:len(KEY_LEVELS)]
        ]
        self.chars_by_code: dict[str, str] = dict(
            zip(KEYBOARD_CODES, map(''.join, zip(*rows, strict=True)), strict=True),
        )
        self.strokes_by_char: dict[str, tuple[KeyStroke, ...]] = (
            self._generate_strokes()
        )

    def _find_keycode(self, code: str, chars: str) -> int:
        """
        Find the key code of the first character that macOS has one for: 'ü' has that of '['.
        """
        if self.is_mac and not code.startswith('Digit'):
            for char in chars:
                if char in MAC_KEYCODE_BY_CHAR:
                    return MAC_KEYCODE_BY_CHAR[char]

        return self.keycode_by_code[code]

    def get_stroke(self, code: str, level: int) -> KeyStroke:
        """
        Return the stroke of a key, a level without a character has that of a level below.
        """
        chars: str = self.chars_by_code.get(code, '').ljust(len(KEY_LEVELS))
        shifted: int = level & KEY_SHIFT
        char: str = f'{chars[level]}{chars[shifted]}{chars[0]}'.strip(' ')[:1]

        return KeyStroke(
            code=code,
            level=level,
            char=char or ' ',
            keycode=self._find_keycode(
                code=code,
                chars=chars[level] + chars[shifted],
            ),
        )

    def _generate_strokes(self) -> dict[str, tuple[KeyStroke, ...]]:
        """
        Generate the strokes of each character, for some a dead key and a letter: 'é'.
        """
        space: KeyStroke = self.get_stroke(code='Space', level=0)
        strokes_by_char: dict[str, tuple[KeyStroke, ...]] = {' ': (space,)}
        for is_dead, level in TYPING_ORDER:
            for code, chars in self.chars_by_code.items():
                char: str = chars[level]
                if (char in self.dead) is not is_dead:
                    continue

                stroke: KeyStroke = self.get_stroke(code=code, level=level)
                if not is_dead:
                    strokes_by_char.setdefault(char, (stroke,))
                    continue

                sign, *letters = self.dead[char]
                strokes_by_char.setdefault(sign, (stroke, space))
                for letter in letters:
                    base: str = normalize('NFD', letter)[0]
                    if base in strokes_by_char:
                        strokes_by_char.setdefault(
                            letter,
                            (stroke, *strokes_by_char[base]),
                        )

        return strokes_by_char

    def _is_known(self, code: str, char: str) -> bool:
        """
        Check the name that a browser has for a key, a dead key has another sign there.
        """
        known: str = self.chars_by_code.get(code, ' ')[0]

        return known in (char, ' ') or known in self.dead

    def count_misses(self, char_by_code: dict[str, str]) -> int:
        """
        Count the keys that a browser names in another way.
        """
        return sum(
            not self._is_known(code=code, char=char)
            for code, char in char_by_code.items()
        )

    def rename_keys(self, char_by_code: dict[str, str]) -> 'KeyboardLayout':
        """
        Create the layout that a browser names: Dvorak has the key of 's' on Semicolon.
        """
        code_by_char: dict[str, str] = {
            chars[0]: code
            for code, chars in self.chars_by_code.items()
        }
        chars_by_code: dict[str, str] = dict(self.chars_by_code)
        keycode_by_code: dict[str, int] = dict(self.keycode_by_code)
        for code, char in char_by_code.items():
            if self._is_known(code=code, char=char):
                continue

            if char in code_by_char:
                old_code: str = code_by_char[char]
                chars_by_code[code] = self.chars_by_code[old_code]
                keycode_by_code[code] = self.keycode_by_code[old_code]
                continue

            shifted: str = char.upper() if len(char.upper()) == 1 else ' '
            chars_by_code[code] = f'{char}{shifted}'.ljust(len(KEY_LEVELS))

        return KeyboardLayout(
            table=KeyboardTable(
                rows=list(map(''.join, zip(*chars_by_code.values(), strict=True))),
                dead=self.dead,
                keycodes=keycode_by_code,
            ),
            is_mac=self.is_mac,
        )


@lru_cache
def load_layouts(system: str) -> dict[str, KeyboardLayout]:
    """
    Load the layouts of a system, 'windows' or 'macos'.
    """
    tables: dict[str, JsonValue] = json.loads(
        KEYBOARD_LAYOUTS_PATH.read_text(encoding='utf-8'),
    )

    return {
        name: KeyboardLayout(
            table=KeyboardTable(**table),
            is_mac=system == 'macos',
        )
        for name, table in tables[system].items()
    }


class ProfileKeyboard:
    """
    Layouts that the person of a profile types with and the one that is on.
    """

    def __init__(self, os: str, languages: list[str]):
        self.os: str = os
        layout_by_name: dict[str, KeyboardLayout] = load_layouts(
            'macos' if os == 'macos' else 'windows',
        )
        self.us_layout: KeyboardLayout = layout_by_name['en-US']
        self.us_code_by_char: dict[str, str] = {
            char: strokes[0].code
            for char, strokes in self.us_layout.strokes_by_char.items()
        }
        own_names: list[str] = [
            self._find_name(language=language, names=layout_by_name)
            for language in (*languages, 'en-US')
        ]
        own_layouts: list[KeyboardLayout] = [
            layout_by_name[name]
            for name in own_names
        ]
        self.layouts: list[KeyboardLayout] = [
            *own_layouts,
            *layout_by_name.values(),
        ]
        self.typed_chars: set[str] = {
            char
            for layout in self.layouts
            for char in layout.strokes_by_char
            # An Armenian layout has '—', nobody goes there for it.
            if char.isalpha() or layout in own_layouts
        }
        self.is_met: bool = False
        # Chrome names the first layout that types 'a'.
        self._take_first(
            next(
                layout
                for layout in own_layouts
                if 'a' in layout.strokes_by_char
            ),
        )

    @staticmethod
    def _find_name(language: str, names: Container[str]) -> str:
        """
        Find the layout for a language, 'en-US' without one: 'es-MX' -> 'es-419'.
        """
        for tag in (language, language.split('-', maxsplit=1)[0]):
            name: str = KEYBOARD_BY_LANGUAGE.get(tag, tag)
            if name in names:
                return name

        return 'en-US'

    def _take_first(self, layout: KeyboardLayout):
        """
        Take a layout as the first one, the person starts with it.
        """
        self.first: KeyboardLayout = layout
        self.active: KeyboardLayout = layout
        self.layouts = list(dict.fromkeys([layout, *self.layouts]))
        self.typed_chars |= layout.strokes_by_char.keys()

    def meet(self, char_by_code: dict[str, str]):
        """
        Take the layout that a browser names to sites as the first one.
        """
        layout: KeyboardLayout = min(
            self.layouts,
            key=lambda known_layout: known_layout.count_misses(char_by_code),
        )
        miss_count: int = layout.count_misses(char_by_code)
        if miss_count > len(char_by_code) // 2:
            # Chrome names 'a', 'o', 'e' in a row for Dvorak, the keys of the US at other places.
            layout = self.us_layout
        if miss_count:
            layout = layout.rename_keys(char_by_code)
        self._take_first(layout)
        self.is_met = True

    def _count_keys(self, keys: list[str], layout: KeyboardLayout) -> int:
        """
        Count the keys before the first one that a layout lacks and another one has.
        """
        for index, key in enumerate(keys):
            if key in self.typed_chars and key not in layout.strokes_by_char:
                return index

        return len(keys)

    def choose_layouts(self, keys: list[str]) -> list[KeyboardLayout | None]:
        """
        Choose the layout of each key of a text by its words, None where no layout has it: '你'.
        """
        has_letters: bool = any(
            key.isalpha()
            for key in self.typed_chars.intersection(keys)
        )
        layout: KeyboardLayout = self.first if has_letters else self.active
        layouts: list[KeyboardLayout | None] = []
        while len(layouts) < len(keys):
            word: list[str] = keys[len(layouts):]
            if ' ' in word:
                word = word[:word.index(' ') + 1]
            if self._count_keys(word, layout) < len(word):
                layout = max(self.layouts, key=partial(self._count_keys, word))
            layouts.extend(
                layout if key in layout.strokes_by_char else None
                for key in word[:self._count_keys(word, layout)]
            )

        return layouts

    def is_typed_as_us(self, text: str) -> bool:
        """
        Check that the layout that is on has a text where patchright presses it.
        """
        if not text.isascii():
            return False

        layouts: list[KeyboardLayout | None] = self.choose_layouts(list(text))
        strokes_by_char: dict[str, tuple[KeyStroke, ...]] = (
            self.active.strokes_by_char
        )

        return all(
            layout is self.active
            and strokes_by_char[char] == self.us_layout.strokes_by_char[char]
            for char, layout in zip(text, layouts, strict=True)
            if char.isprintable()
        )

    @staticmethod
    def _list_presses(steps: list[tuple[float, str, str]]) -> list[PlannedKey]:
        """
        List the presses of a plan, those of the modifiers aside.
        """
        presses: list[PlannedKey] = []
        press_by_key: dict[str, PlannedKey] = {}
        for at_ms, action, key in steps:
            if key in MODIFIER_BY_KEY:
                continue

            if action == 'up':
                press_by_key[key].hold_ms = at_ms - press_by_key[key].at_ms
                continue

            press_by_key[key] = PlannedKey(key=key, at_ms=at_ms, hold_ms=0.0)
            presses.append(press_by_key[key])

        return presses

    @staticmethod
    def _pace_presses(
        presses: list[PlannedKey],
        other_presses: list[PlannedKey],
        hand: ProfileHand,
    ) -> list[PlannedKey]:
        """
        Pace the presses of a plan with the rhythm of a hand.
        """
        paced_presses: list[PlannedKey] = []
        for index, (press, other_press) in enumerate(
            zip(presses, other_presses, strict=True),
        ):
            paced_ms: float = press.at_ms
            if index:
                previous: PlannedKey = presses[index - 1]
                gap_ms: float = press.at_ms - previous.at_ms
                other_gap_ms: float = (
                    other_press.at_ms - other_presses[index - 1].at_ms
                )
                # Source: `plan_type`, the geometric middle of two of its gaps is 6 % lower than
                # their average. A stop to think keeps its length.
                if 0.2 < gap_ms / other_gap_ms < 5.0:
                    gap_ms = 1.06 * math.sqrt(gap_ms * other_gap_ms)
                own_gap: float = hand.determine_key_gap(
                    previous_key=previous.key,
                    key=press.key,
                )
                paced_ms = paced_presses[-1].at_ms + gap_ms * own_gap
            paced_presses.append(
                PlannedKey(
                    key=press.key,
                    at_ms=paced_ms,
                    hold_ms=math.sqrt(press.hold_ms * other_press.hold_ms),
                ),
            )

        return paced_presses

    @staticmethod
    def _pace_modifier(
        at_ms: float,
        presses: list[PlannedKey],
        paced_presses: list[PlannedKey],
    ) -> float:
        """
        Move an event of a modifier with the presses around it.
        """
        index: int = bisect_right(
            presses,
            at_ms,
            key=attrgetter('at_ms'),
        )
        if not index:
            return at_ms

        start_ms: float = presses[index - 1].at_ms
        paced_ms: float = paced_presses[index - 1].at_ms
        pace: float = 1.0
        if index < len(presses):
            pace = (
                (paced_presses[index].at_ms - paced_ms)
                / (presses[index].at_ms - start_ms)
            )

        return paced_ms + pace * (at_ms - start_ms)

    def pace_keys(
        self,
        steps: list[tuple[float, str, str]],
        other_steps: list[tuple[float, str, str]],
        hand: ProfileHand,
    ) -> list[tuple[float, str, str]]:
        """
        Give a plan of myuri the rhythm of a hand, its times in the middle of those of two plans.
        """
        # Source: CMU, the rhythm of a person is alike by 0.7 from day to day. The noise of one plan
        # leaves 0.4 of it.
        presses: list[PlannedKey] = self._list_presses(steps)
        other_presses: list[PlannedKey] = self._list_presses(other_steps)
        keys: list[str] = [press.key for press in presses]
        if keys != [press.key for press in other_presses]:
            other_presses = presses
        paced_presses: list[PlannedKey] = self._pace_presses(
            presses=presses,
            other_presses=other_presses,
            hand=hand,
        )
        paced_steps: list[tuple[float, str, str]] = []
        press_by_key: dict[str, PlannedKey] = {}
        press_count: int = 0
        for at_ms, action, key in steps:
            if key in MODIFIER_BY_KEY:
                paced_ms: float = self._pace_modifier(
                    at_ms=at_ms,
                    presses=presses,
                    paced_presses=paced_presses,
                )
            elif action == 'up':
                paced_ms = press_by_key[key].at_ms + press_by_key[key].hold_ms
            else:
                press_by_key[key] = paced_presses[press_count]
                paced_ms = press_by_key[key].at_ms
                press_count += 1
            paced_steps.append((paced_ms, action, key))

        return paced_steps

    def hold_keys(
        self,
        steps: list[tuple[float, str, str]],
        hand: ProfileHand,
    ) -> list[tuple[float, str, str]]:
        """
        Hold the keys of a plan for a US layout as long as a hand does.
        """
        held_steps: list[tuple[float, str, str]] = []
        up_ms_by_key: dict[str, float] = {}
        press_ms_by_code: dict[str, float] = {}
        next_ms: float = math.inf
        for at_ms, action, key in reversed(steps):
            if key in MODIFIER_BY_KEY or action == 'insert':
                held_steps.append((at_ms, action, key))
                continue

            if action == 'up':
                up_ms_by_key[key] = at_ms
                continue

            code: str = self.us_code_by_char.get(key, key)
            hold_ms: float = up_ms_by_key[key] - at_ms
            up_ms: float = at_ms + hold_ms * hand.determine_key_hold(code)
            last_ms: float = press_ms_by_code.get(code, math.inf)
            # A site with a field for each digit of a code goes to the next one on `keyup`.
            if code.startswith('Digit'):
                last_ms = next_ms
            held_steps.append((min(up_ms, last_ms - 8.0), 'up', key))
            held_steps.append((at_ms, 'down', key))
            press_ms_by_code[code] = next_ms = at_ms
        held_steps.reverse()
        held_steps.sort(key=itemgetter(0))

        return held_steps

    def find_moved_letter(self, char: str) -> KeyStroke | None:
        """
        Find the key of a letter that the first layout has at another place than that of the US.
        """
        if not (char.isascii() and char.isalpha()):
            return None

        stroke: KeyStroke = self.first.strokes_by_char[char.lower()][0]
        us_stroke: KeyStroke = self.us_layout.strokes_by_char[char.lower()][0]

        return None if stroke == us_stroke else stroke


class TypedText:
    """
    Events of a typed text with the modifiers around its keys and the switches of layouts.
    """

    def __init__(
        self,
        host: Any,
        keyboard: ProfileKeyboard,
        hand: ProfileHand,
        rng: Callable[[], float],
    ):
        self.host: Any = host
        self.keyboard: ProfileKeyboard = keyboard
        self.hand: ProfileHand = hand
        self.rng: Callable[[], float] = rng
        self.is_mac: bool = keyboard.os == 'macos'
        self.events: list[tuple[float, Callable[[], Awaitable[None]]]] = []
        self.held_keys: list[tuple[float, str]] = []
        self.level: int = 0
        self.last_down_ms: float = -math.inf
        self.last_up_ms: float = -math.inf

    def _draw_ms(self, median_ms: float, spread: float) -> float:
        """
        Draw a time around its median as myuri draws the times of its keys.
        """
        from myuri import gaussian

        return median_ms * math.exp(gaussian(self.rng, 0.0, spread))

    def _determine_modifiers(self) -> int:
        """
        Determine the modifiers of a character: Chrome has 'altKey' for Option, not for AltGr.
        """
        modifiers: int = SHIFT_MODIFIER if self.level & KEY_SHIFT else 0
        if self.is_mac and self.level & KEY_ALTGR:
            modifiers |= ALT_MODIFIER

        return modifiers

    def _add_input(
        self,
        at_ms: float,
        method: str,
        params: dict[str, JsonValue],
    ):
        self.events.append((at_ms, partial(self.host.send, method, params)))

    def _add_key_event(self, at_ms: float, params: dict[str, JsonValue]):
        self.events.append((at_ms, partial(self.host.send_key, params)))

    def _add_key(
        self,
        at_ms: float,
        event_type: str,
        stroke: KeyStroke,
        key: str,
        text: str = '',
    ):
        """
        Add an event of a key of a character.
        """
        self._add_key_event(
            at_ms=at_ms,
            params={
                'type': event_type,
                'key': key,
                'code': stroke.code,
                'windowsVirtualKeyCode': stroke.keycode,
                'modifiers': self._determine_modifiers(),
                'text': text,
                'unmodifiedText': text,
            },
        )

    def _add_modifier(
        self,
        at_ms: float,
        modifier: ModifierKey,
        is_down: bool,
        modifiers: int,
    ):
        """
        Add an event of a modifier key.
        """
        self._add_key_event(
            at_ms=at_ms,
            params={
                'type': 'rawKeyDown' if is_down else 'keyUp',
                'key': modifier.key,
                'code': modifier.code,
                'windowsVirtualKeyCode': modifier.keycode,
                'location': modifier.location,
                'modifiers': modifiers,
            },
        )

    def _release_keys(self, until_ms: float):
        """
        Release keys, Chrome names a released key by the modifiers of that moment: 'я' of 'Я'.
        """
        self.held_keys.sort(key=itemgetter(0))
        while self.held_keys and self.held_keys[0][0] <= until_ms:
            up_ms, code = self.held_keys.pop(0)
            if code not in KEYCODE_BY_CODE:
                self.events.append((up_ms, partial(self.host.key_up, code)))
                continue

            layout: KeyboardLayout = self.keyboard.active
            stroke: KeyStroke = layout.get_stroke(code=code, level=self.level)
            self._add_key(
                at_ms=up_ms,
                event_type='keyUp',
                stroke=stroke,
                key='Dead' if stroke.char in layout.dead else stroke.char,
            )

    def _change_level(self, level: int, at_ms: float):
        """
        Press or release the modifiers between two levels.
        """
        self._release_keys(until_ms=at_ms)
        is_down: bool = level > self.level
        changed: int = level ^ self.level
        self.level = level
        keys: list[ModifierKey] = []
        if changed & KEY_SHIFT:
            keys.append(SHIFT_KEY)
        if changed & KEY_ALTGR:
            keys.extend(ALTGR_KEYS_BY_OS[self.keyboard.os])
        modifiers: int = self._determine_modifiers()
        for key in keys:
            self._add_modifier(
                at_ms=at_ms,
                modifier=key,
                is_down=is_down,
                modifiers=modifiers | (
                    key.down_modifiers
                    if is_down
                    else key.up_modifiers
                ),
            )

    def _set_level(self, level: int, at_ms: float) -> float:
        """
        Get the modifiers of a key ready, return the time when it can go down.
        """
        kept_level: int = self.level & level
        last_ms: float = self.last_down_ms
        if kept_level != self.level:
            room_ms: float = 8.0 if kept_level == level else 40.0
            at_ms = max(at_ms, last_ms + 20.0 + room_ms)
            late_ms: float = self._draw_ms(median_ms=35.0, spread=0.6) - 50.0
            last_ms = min(
                max(self.last_up_ms + late_ms, last_ms + 20.0),
                at_ms - room_ms,
            )
            self._change_level(level=kept_level, at_ms=last_ms)
        if kept_level != level:
            if level & ~kept_level & KEY_ALTGR:
                last_ms = max(last_ms, self.last_up_ms)
            at_ms = max(at_ms, last_ms + 40.0)
            lead_ms: float = self._draw_ms(median_ms=115.0, spread=0.6)
            self._change_level(
                level=level,
                at_ms=max(last_ms + 10.0, at_ms - max(lead_ms, 30.0)),
            )

        return at_ms

    def _start_key(self, level: int, at_ms: float) -> float:
        """
        Make way for a key, return the time when it goes down.
        """
        at_ms = self._set_level(
            level=level,
            at_ms=max(at_ms, self.last_down_ms + 10.0),
        )
        self._release_keys(until_ms=at_ms)
        self.last_down_ms = at_ms

        return at_ms

    def _hold_key(self, code: str, at_ms: float, hold_ms: float):
        up_ms: float = at_ms + hold_ms * self.hand.determine_key_hold(code)
        self.held_keys.append((up_ms, code))
        self.last_up_ms = max(self.last_up_ms, up_ms)

    def _press_stroke(
        self,
        stroke: KeyStroke,
        at_ms: float,
        hold_ms: float,
        letter: str = '',
    ) -> float:
        """
        Press a key, a letter is what it makes of the dead key before it: 'e' -> 'é'.
        """
        for up_ms, code in self.held_keys:
            if code == stroke.code:
                at_ms = max(at_ms, up_ms + 8.0)
        # A site with a field for each digit of a code goes to the next one on `keyup`.
        held_keys: list[tuple[float, str]] = [
            (min(up_ms, at_ms - 8.0), code)
            if code.startswith('Digit')
            else (up_ms, code)
            for up_ms, code in self.held_keys
        ]
        self.held_keys = held_keys
        at_ms = self._start_key(level=stroke.level, at_ms=at_ms)
        sign: str = self.keyboard.active.dead.get(stroke.char, '')[:1]
        if self.is_mac and (sign or letter):
            self._add_key(
                at_ms=at_ms,
                event_type='rawKeyDown',
                stroke=stroke._replace(keycode=COMPOSITION_KEYCODE),
                key='Dead' if sign else letter,
            )
        elif sign or letter:
            self._add_key(
                at_ms=at_ms,
                event_type='rawKeyDown',
                stroke=stroke,
                key='Dead' if sign else stroke.char,
            )
        else:
            self._add_key(
                at_ms=at_ms,
                event_type='keyDown',
                stroke=stroke,
                key=stroke.char,
                text=stroke.char,
            )
        if self.is_mac and sign:
            self._add_input(
                at_ms=at_ms,
                method='Input.imeSetComposition',
                params={'text': sign, 'selectionStart': 1, 'selectionEnd': 1},
            )
        elif self.is_mac and letter:
            self._add_input(
                at_ms=at_ms,
                method='Input.insertText',
                params={'text': letter},
            )
        elif letter:
            self._add_key(
                at_ms=at_ms,
                event_type='char',
                stroke=stroke,
                key=letter,
                text=letter,
            )
        self._hold_key(code=stroke.code, at_ms=at_ms, hold_ms=hold_ms)

        return at_ms

    def _switch_layout(self, layout: KeyboardLayout, at_ms: float) -> float:
        """
        Go to another layout, Chrome on Windows has events of its Alt+Shift, macOS shows none.
        """
        pace: float = self._draw_ms(median_ms=1.0, spread=0.2)
        at_ms = max(
            self._set_level(level=0, at_ms=at_ms),
            self.last_up_ms + 450.0 * pace,
        )
        self._release_keys(until_ms=at_ms)
        for modifier, is_down, lead_ms, modifiers in (
            (ALT_KEY, True, 420.0, ALT_MODIFIER),
            (SHIFT_KEY, True, 320.0, ALT_MODIFIER | SHIFT_MODIFIER),
            (SHIFT_KEY, False, 220.0, ALT_MODIFIER),
            (ALT_KEY, False, 190.0, 0),
        ):
            self.last_down_ms = at_ms - lead_ms * pace
            if self.keyboard.os == 'windows':
                self._add_modifier(
                    at_ms=self.last_down_ms,
                    modifier=modifier,
                    is_down=is_down,
                    modifiers=modifiers,
                )
        self.keyboard.active = layout

        return at_ms

    def _press_char(
        self,
        planned: PlannedKey,
        layout: KeyboardLayout,
        at_ms: float,
    ) -> float:
        """
        Press the keys of a character, return the time of the last one.
        """
        if layout is not self.keyboard.active:
            at_ms = self._switch_layout(layout=layout, at_ms=at_ms)
        *dead_strokes, stroke = layout.strokes_by_char[planned.key]
        for dead_stroke in dead_strokes:
            dead_ms: float = self._press_stroke(
                stroke=dead_stroke,
                at_ms=at_ms - self._draw_ms(median_ms=160.0, spread=0.3),
                hold_ms=self._draw_ms(median_ms=100.0, spread=0.28),
            )
            at_ms = max(at_ms, dead_ms + 60.0)

        return self._press_stroke(
            stroke=stroke,
            at_ms=at_ms,
            hold_ms=planned.hold_ms,
            letter=planned.key if dead_strokes else '',
        )

    def _parse_plan(
        self,
        steps: list[tuple[float, str, str]],
    ) -> list[PlannedKey]:
        """
        Parse a plan of myuri without its Shift, that is the Shift of a US layout.
        """
        planned_keys: list[PlannedKey] = []
        planned_by_key: dict[str, PlannedKey] = {}
        for at_ms, action, key in steps:
            if key == 'Shift':
                continue

            if action == 'up':
                planned_by_key[key].hold_ms = at_ms - planned_by_key[key].at_ms
                continue

            if (
                action == 'insert'
                and planned_keys
                and INSERTED_SIGN_PATTERN.fullmatch(planned_keys[-1].key + key)
            ):
                planned_keys[-1].key += key
                continue

            planned_by_key[key] = PlannedKey(
                key=key,
                at_ms=at_ms,
                hold_ms=self._draw_ms(median_ms=100.0, spread=0.28),
            )
            planned_keys.append(planned_by_key[key])

        return planned_keys

    def lay_out(self, steps: list[tuple[float, str, str]]):
        """
        Lay out a plan of myuri for a text on the keys of the layouts.
        """
        planned_keys: list[PlannedKey] = self._parse_plan(steps)
        layouts: list[KeyboardLayout | None] = self.keyboard.choose_layouts(
            [planned.key for planned in planned_keys],
        )
        delay_ms: float = 0.0
        for planned, layout in zip(planned_keys, layouts, strict=True):
            at_ms: float = planned.at_ms + delay_ms
            if layout:
                at_ms = self._press_char(
                    planned=planned,
                    layout=layout,
                    at_ms=at_ms,
                )
            elif planned.key.isascii() and planned.key.isalpha():
                at_ms = self._start_key(level=0, at_ms=at_ms)
                press: Callable = partial(self.host.key_down, planned.key)
                self.events.append((at_ms, press))
                self._hold_key(
                    code=planned.key,
                    at_ms=at_ms,
                    hold_ms=planned.hold_ms,
                )
            else:
                at_ms = self._start_key(level=0, at_ms=at_ms)
                self._add_input(
                    at_ms=at_ms,
                    method='Input.insertText',
                    params={'text': planned.key},
                )
            delay_ms = at_ms - planned.at_ms
        self._set_level(level=0, at_ms=math.inf)
        self._release_keys(until_ms=math.inf)

    def lay_out_chord(
        self,
        steps: list[tuple[float, str, str]],
        stroke: KeyStroke,
        modifiers: int,
    ):
        """
        Lay out a plan of myuri for a chord with a letter: Chrome has KeyQ for Ctrl+A in France.
        """
        shortcut: tuple[int, str] = (modifiers, stroke.char)
        for at_ms, action, key in steps:
            is_down: bool = action == 'down'
            if key.lower() != stroke.char:
                press: Callable = (
                    self.host.key_down
                    if is_down
                    else self.host.key_up
                )
                self.events.append((at_ms, partial(press, key)))
                if not is_down:
                    modifiers &= ~MODIFIER_BY_KEY[key]
                continue

            letter: str = stroke.char
            if modifiers & SHIFT_MODIFIER:
                letter = letter.upper()
            is_typed: bool = is_down and not modifiers & ~SHIFT_MODIFIER
            is_mac_command: bool = is_down and sys.platform == 'darwin'
            self._add_key_event(
                at_ms=at_ms,
                params={
                    'type': 'keyDown' if is_down else 'keyUp',
                    'key': letter,
                    'code': stroke.code,
                    'windowsVirtualKeyCode': stroke.keycode,
                    'modifiers': modifiers,
                    'text': letter if is_typed else '',
                    'unmodifiedText': letter if is_typed else '',
                    'commands': (
                        MAC_COMMANDS_BY_SHORTCUT.get(shortcut, [])
                        if is_mac_command
                        else []
                    ),
                },
            )

    async def play(self):
        """
        Send the events, each at its time from the first one.
        """
        start_ms: float = self.host.now() - self.events[0][0]
        for at_ms, send in self.events:
            wait_ms: float = start_ms + at_ms - self.host.now()
            if wait_ms > 0.0:
                await self.host.sleep(wait_ms)
            await send()
