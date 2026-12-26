"""Клавиши, которыми humanize печатает текст: раскладки профиля и события Chrome."""
from collections.abc import Callable
from statistics import mean

import pytest

from antidetect.constants import KEYBOARD_CODES
from antidetect.hand import ProfileHand
from antidetect.keyboard import ProfileKeyboard, TypedText, load_layouts

plan_type: Callable = pytest.importorskip('myuri').plan_type
make_rng: Callable = pytest.importorskip('myuri').make_rng


class FakeHost:
    """Страница без браузера: время идёт только в паузах, события остаются в списке."""

    def __init__(self):
        self.clock_ms = 0.0
        self.events = []

    def now(self) -> float:
        return self.clock_ms

    async def sleep(self, ms: float):
        self.clock_ms += ms

    async def send(self, method: str, params: dict):
        self.events.append((self.clock_ms, params.get('type') or method, params))

    async def send_key(self, params: dict):
        await self.send('Input.dispatchKeyEvent', params)

    async def key_down(self, key: str):
        self.events.append((self.clock_ms, 'patchright down', {'key': key}))

    async def key_up(self, key: str):
        self.events.append((self.clock_ms, 'patchright up', {'key': key}))

    def list_keys(self, *event_types: str) -> list[str]:
        """События клавиш одного вида: 'KeyY z 90'."""
        return [
            f'{params["code"]} {params["key"]} {params["windowsVirtualKeyCode"]}'
            for _, event_type, params in self.events
            if event_type in event_types
        ]


async def type_text(keyboard: ProfileKeyboard, text: str, seed: int = 1) -> FakeHost:
    """Печатает текст на странице без браузера."""
    host, rng = FakeHost(), make_rng(seed)
    hand = ProfileHand(seed=1, start_seed=seed, os=keyboard.os, settings={'variation': 0})
    typed_text = TypedText(host=host, keyboard=keyboard, hand=hand, rng=rng)
    typed_text.lay_out(plan_type(text, rng, os=keyboard.os, mistake_multiplier=0.0))
    await typed_text.play()

    return host


@pytest.mark.parametrize(('os', 'language', 'text', 'keys'), [
    ('windows', 'de-DE', 'zß', ['KeyY z 90', 'Minus ß 219']),
    ('windows', 'de-DE', 'Ü', ['ShiftLeft Shift 16', 'BracketLeft Ü 186']),
    ('windows', 'de-DE', '@', ['ControlLeft Control 17', 'AltRight AltGraph 18', 'KeyQ @ 81']),
    ('linux', 'de-DE', '@', ['AltRight AltGraph 225', 'KeyQ @ 81']),
    ('macos', 'de-DE', '@', ['AltLeft Alt 18', 'KeyL @ 76']),
    ('linux', 'fr-FR', 'aé1', ['KeyQ a 65', 'Digit2 é 50', 'ShiftLeft Shift 16', 'Digit1 1 49']),
    ('windows', 'fr-FR', 'ê', ['BracketLeft Dead 221', 'KeyE e 69']),
    ('macos', 'en-US', 'é', ['AltLeft Alt 18', 'KeyE Dead 229', 'KeyE é 229']),
    ('macos', 'ru-RU', 'да', ['KeyL д 76', 'KeyF а 70']),
    ('linux', 'ru-RU', 'да', ['KeyL д 76', 'KeyF а 70']),
    ('windows', 'ru-RU', 'да', ['AltLeft Alt 18', 'ShiftLeft Shift 16', 'KeyL д 76', 'KeyF а 70']),
])
async def test_keys_of_text(os: str, language: str, text: str, keys: list[str]):
    """Буква приходит с клавишей раскладки: код, имя и номер, с Shift, AltGr и мёртвыми клавишами."""
    host = await type_text(keyboard=ProfileKeyboard(os=os, languages=[language]), text=text)
    assert host.list_keys('keyDown', 'rawKeyDown') == keys
    pressed = [key.split()[0] for key in keys]
    released = [key.split()[0] for key in host.list_keys('keyUp')]
    assert sorted(released) == sorted(pressed)


@pytest.mark.parametrize(('os', 'language', 'text'), [
    ('windows', 'de-DE', 'Grüße aus Köln, 5 € @ "x^2"'),
    ('windows', 'en-US', 'Привет, Zoe — naïve café'),
    ('linux', 'fr-FR', "L'été, 12:45 à Nîmes (œuvre)"),
    ('macos', 'pl-PL', 'Zażółć gęślą jaźń'),
    ('macos', 'en-US', 'Ελλάδα 你好 שלום'),
])
async def test_field_gets_whole_text(os: str, language: str, text: str):
    """Поле получает ровно тот текст, что просили: от клавиш, мёртвых клавиш и вставок."""
    host = await type_text(keyboard=ProfileKeyboard(os=os, languages=[language]), text=text)
    typed = [
        params['text']
        for _, event_type, params in host.events
        if event_type in ('keyDown', 'char', 'Input.insertText')
    ]
    assert ''.join(typed) == text


@pytest.mark.parametrize(('os', 'language', 'events'), [
    ('windows', 'fr-FR', [('rawKeyDown', 'Dead'), ('rawKeyDown', 'e'), ('char', 'ê')]),
    ('macos', 'fr-FR', [
        ('rawKeyDown', 'Dead'),
        ('Input.imeSetComposition', '^'),
        ('rawKeyDown', 'ê'),
        ('Input.insertText', 'ê'),
    ]),
])
async def test_dead_key_events(os: str, language: str, events: list[tuple[str, str]]):
    """На Windows мёртвая клавиша даёт keypress с готовой буквой, на macOS составляет её как метод ввода."""
    host = await type_text(keyboard=ProfileKeyboard(os=os, languages=[language]), text='ê')
    assert [
        (event_type, params.get('key') or params['text'])
        for _, event_type, params in host.events
        if event_type != 'keyUp'
    ] == events


@pytest.mark.parametrize(('os', 'alt_down', 'char'), [
    ('windows', [2, 3], 0),
    ('linux', [0], 0),
    ('macos', [1], 1),
])
async def test_altgr_modifiers(os: str, alt_down: list[int], char: int):
    """AltGr на Windows жмёт и Ctrl, но у самой буквы их нет. Option на macOS остаётся у буквы как altKey."""
    host = await type_text(keyboard=ProfileKeyboard(os=os, languages=['de-DE']), text='@')
    modifiers = [params['modifiers'] for _, _, params in host.events]
    assert modifiers[:len(alt_down) + 1] == [*alt_down, char]


@pytest.mark.parametrize('seed', range(8))
async def test_shift_state_of_every_event(seed: int):
    """Клавиша, отпущенная после Shift, приходит уже строчной и без shiftKey."""
    host = await type_text(
        keyboard=ProfileKeyboard(os='windows', languages=['de-DE']),
        text='ÜbErÖl',
        seed=seed,
    )
    is_shifted = False
    for _, event_type, params in host.events:
        if params['key'] == 'Shift':
            is_shifted = event_type == 'rawKeyDown'
        elif params['key'].isalpha():
            assert params['key'].isupper() is is_shifted
        assert bool(params['modifiers'] & 8) is is_shifted


async def test_emoji_is_one_insertion():
    """Эмодзи из нескольких знаков вставляется целиком, как из панели символов."""
    keyboard = ProfileKeyboard(os='windows', languages=['en-US'])
    host = await type_text(keyboard=keyboard, text='a👨‍👩‍👧1️⃣🇩🇪👍🏽')
    assert [
        params['text']
        for _, event_type, params in host.events
        if event_type == 'Input.insertText'
    ] == ['👨‍👩‍👧', '1️⃣', '🇩🇪', '👍🏽']


async def test_line_end_is_one_enter():
    """В тексте с «\\r\\n» Enter один, как и без своей раскладки: иначе сообщение ушло бы дважды."""
    host = await type_text(
        keyboard=ProfileKeyboard(os='windows', languages=['de-DE']),
        text='ü\r\nb\t',
    )
    named = [params['key'] for _, event_type, params in host.events if event_type == 'patchright down']
    assert named == ['Enter', 'Tab']


async def test_layout_named_by_browser():
    """Сайт сверяет клавишу с getLayoutMap(): Дворак, которого нет в таблицах, берётся из ответа браузера."""
    row = "`1234567890[]',.pyfgcrl/=\\aoeuidhtns-"
    char_by_code = dict(zip(KEYBOARD_CODES, row, strict=False)) | {'KeyN': 'b', 'Comma': 'w'}
    keyboard = ProfileKeyboard(os='macos', languages=['en-US'])
    keyboard.meet(char_by_code)
    host = await type_text(keyboard=keyboard, text='so, W"')
    assert host.list_keys('keyDown') == [
        'Semicolon s 83',
        'KeyS o 79',
        'KeyW , 188',
        'Space   32',
        'Comma W 87',
        'KeyQ " 222',
    ]


async def test_next_text_returns_to_first_layout():
    """После русского текста адрес печатается снова на первой раскладке, на Windows с Alt+Shift."""
    keyboard = ProfileKeyboard(os='windows', languages=['ru-RU'])
    await type_text(keyboard=keyboard, text='да')
    assert keyboard.active is load_layouts('windows')['ru']
    host = await type_text(keyboard=keyboard, text='zoe')
    assert host.list_keys('keyDown') == ['KeyZ z 90', 'KeyO o 79', 'KeyE e 69']
    assert host.list_keys('rawKeyDown') == ['AltLeft Alt 18', 'ShiftLeft Shift 16']


@pytest.mark.parametrize(('os', 'language', 'text'), [
    ('windows', 'de-DE', 'Haus/Hof, zyx@web.de'),
    ('linux', 'fr-FR', "azerty 12:45 à l'été"),
    ('macos', 'fr-FR', "azerty 12:45 à l'été"),
])
async def test_typing_keeps_pace(os: str, language: str, text: str):
    """Своя раскладка не меняет скорость: последняя буква приходит тогда же, когда в плане myuri."""
    keyboard = ProfileKeyboard(os=os, languages=[language])
    planned_ms, typed_ms = [], []
    for seed in range(40):
        steps = plan_type(text, make_rng(seed), os=os, mistake_multiplier=0.0)
        planned_ms.append(steps[-1][0] - steps[0][0])
        host = await type_text(keyboard=keyboard, text=text, seed=seed)
        typed_ms.append(host.events[-1][0])
    assert mean(typed_ms) == pytest.approx(mean(planned_ms), rel=0.04)


@pytest.mark.parametrize('system', ['windows', 'macos'])
def test_layout_tables(system: str):
    """В каждой таблице у мёртвых клавиш есть буквы, а латиница целиком или отсутствует."""
    for name, layout in load_layouts(system).items():
        assert len(layout.chars_by_code) == len(KEYBOARD_CODES), name
        marks = {char for chars in layout.chars_by_code.values() for char in chars} & set(layout.dead)
        assert marks == set(layout.dead), name
        letters = {char for char in layout.strokes_by_char if char.isascii() and char.islower()}
        assert len(letters) in (0, 26) or name == 'ka', name


@pytest.mark.parametrize(('os', 'language', 'text', 'runs'), [
    ('windows', 'ru-RU', 'Привет, Zoe', {'ru': 'Привет, ', 'en-US': 'Zoe'}),
    ('macos', 'ru-RU', 'Wi-Fi-роутер', {'en-US': 'Wi-Fi-', 'ru': 'роутер'}),
    ('windows', 'fr-FR', 'zyx@web.de ß', {'fr': 'zyx@web.de ', 'en-US-intl': 'ß'}),
    ('windows', 'en-US', 'Grüße aus Köln', {'en-US-intl': 'Grüße aus Köln'}),
    ('windows', 'en-US', 'їжак', {'uk': 'їжак'}),
    ('windows', 'en-US', '— 你', {None: '—你', 'en-US': ' '}),
])
def test_layout_changes_by_word(os: str, language: str, text: str, runs: dict[str | None, str]):
    """Раскладка меняется перед словом, которое на ней не напечатать, и не раньше."""
    keyboard = ProfileKeyboard(os=os, languages=[language])
    name_by_layout = {
        layout: name
        for name, layout in load_layouts('macos' if os == 'macos' else 'windows').items()
    }
    chosen: dict[str | None, str] = {}
    for char, layout in zip(text, keyboard.choose_layouts(list(text)), strict=True):
        name = name_by_layout.get(layout)
        chosen[name] = chosen.get(name, '') + char
    assert chosen == runs
