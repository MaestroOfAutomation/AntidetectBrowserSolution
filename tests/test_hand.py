"""Рука профиля: привычки, которые узнаются от запуска к запуску, путь мыши и ритм клавиш без повторов."""
import math
from collections.abc import Callable
from itertools import combinations, pairwise
from statistics import correlation, mean, median

import pytest

from antidetect.constants import MAX_PRESS_MS, MOUSE_TO_KEYS
from antidetect.hand import ProfileHand
from antidetect.humanize import HumanizeOptions, Humanizer
from antidetect.keyboard import ProfileKeyboard
from antidetect.mouse import ProfileMouse
from antidetect.structures import PageScreen

make_rng: Callable = pytest.importorskip('myuri').make_rng
plan_type: Callable = pytest.importorskip('myuri').plan_type
TEXT = 'the red fox runs over the old bridge and then it rests there'


def make_hand(seed: int = 5, start: int = 1, settings: dict | None = None) -> ProfileHand:
    """Рука профиля с этим зерном в одном из его запусков."""
    return ProfileHand(seed=seed, start_seed=start, os='windows', settings=settings or {})


def make_person(setting: bool | dict = True, seed: int | None = 5) -> Humanizer:
    """Ввод одного запуска профиля."""
    return Humanizer(
        options=HumanizeOptions(setting),
        os='windows',
        seed=seed,
        languages=['en-US'],
        is_abs=True,
    )


def test_empty_setting_keeps_habit():
    """None в настройках скрипта значит «как у профиля», в том числе у целого раздела."""
    for settings in ({'overshoot': None}, {'overshoot': {'threshold': None}, 'typing': {'wpm': None}}):
        assert list_habits(make_hand(settings=settings)) == list_habits(make_hand())
        assert make_hand(settings=settings).overshoot_share == make_hand().overshoot_share


def list_habits(hand: ProfileHand) -> list[float]:
    """Привычки руки числами: чем больше число, тем дольше или быстрее обычного."""
    return [
        hand.settings['mouse']['speed_factor'],
        hand.settings['typing']['wpm'],
        hand.path_bend,
        hand.press_rest,
        hand.press_hold,
        hand.key_hold,
        hand.pause,
    ]


def measure_distance(one: ProfileHand, other: ProfileHand) -> float:
    """Насколько непохожи две руки."""
    return mean(abs(math.log(x / y)) for x, y in zip(list_habits(one), list_habits(other), strict=True))


def draw_path(person: Humanizer, start: tuple[float, float], end: tuple[float, float], **ways) -> list[tuple]:
    """Точки пути мыши с их временем."""
    steps = person.mouse.generate_move(
        start=start,
        x=end[0],
        y=end[1],
        screen=PageScreen(1280.0, 720.0, 1.0),
        rng=person.rng,
        hand=person.hand,
        **ways,
    )

    return [(x, y, at_ms) for _, x, y, at_ms in steps]


def type_text(person: Humanizer, text: str) -> list[tuple[float, str, str]]:
    """Нажатия клавиш текста с их временем."""
    first, second = (plan_type(text, person.rng, os='windows', mistake_multiplier=0.0) for _ in range(2))
    steps = person.keyboard.pace_keys(steps=first, other_steps=second, hand=person.hand)

    return person.keyboard.hold_keys(steps=steps, hand=person.hand)


def list_gaps(steps: list[tuple[float, str, str]]) -> list[float]:
    """Логарифмы пауз между нажатиями."""
    downs = [at_ms for at_ms, action, _ in steps if action == 'down']

    return [math.log(after - before) for before, after in pairwise(downs)]


@pytest.mark.parametrize('seed', [5, None])
def test_two_starts_move_and_type_apart(seed: int | None):
    """Профиль каждый день входит на один и тот же сайт: путь мыши и паузы клавиш в двух запусках были одинаковы."""
    first, second = make_person(seed=seed), make_person(seed=seed)
    way = {'start': (300.0, 300.0), 'end': (700.0, 420.0)}
    assert draw_path(first, **way) != draw_path(second, **way)
    pairs = zip(list_gaps(type_text(first, TEXT)), list_gaps(type_text(second, TEXT)), strict=True)
    assert mean(abs(one - other) for one, other in pairs) > 0.1


@pytest.mark.parametrize('seed', [5, None])
def test_own_seed_repeats_start(seed: int | None):
    """humanize={'seed': 7} повторяет запуск точно, у профиля и у одноразового браузера."""
    first, second = make_person({'seed': 7}, seed=seed), make_person({'seed': 7}, seed=seed)
    way = {'start': (300.0, 300.0), 'end': (700.0, 420.0)}
    assert draw_path(first, **way) == draw_path(second, **way)
    assert type_text(first, TEXT) == type_text(second, TEXT)
    assert list_habits(first.hand) == list_habits(second.hand)


def test_hand_is_known_at_next_start():
    """Рука профиля от запуска к запуску меняется меньше, чем отличаются руки двух профилей."""
    own = [measure_distance(make_hand(seed, 1), make_hand(seed, 2)) for seed in range(40)]
    others = [measure_distance(make_hand(seed, 1), make_hand(seed + 1, 2)) for seed in range(40)]
    assert 0.0 < max(own) < median(others)
    assert mean(others) > 3 * mean(own)


def test_rhythm_is_known_at_next_start():
    """Одни и те же пары букв человек печатает дольше остальных: по этому его узнают и на другой день."""
    rhythms = [
        [list_gaps(type_text(make_person({'seed': 10 * seed + start}, seed=seed), TEXT)) for start in range(2)]
        for seed in range(12)
    ]
    own = [correlation(first, second) for first, second in rhythms]
    others = [correlation(one[0], other[1]) for one, other in combinations(rhythms, 2)]
    assert mean(own) > mean(others) + 0.1


def test_settings_beat_hand():
    """Настройки скрипта важнее привычек профиля, None ничего не меняет."""
    settings = {'typing': {'wpm': 70, 'pauses': None}, 'mouse': {'speed_factor': 1.2}, 'scroll': None}
    hand = make_hand(settings=settings)
    assert (hand.settings['typing']['wpm'], hand.settings['mouse']['speed_factor']) == (70, 1.2)
    assert hand.settings['typing']['pauses'] == make_hand().settings['typing']['pauses']
    assert hand.settings['scroll'] == make_hand().settings['scroll']


def test_variation_of_zero_is_average_hand():
    """С variation: 0 руки двух профилей одинаковы: средний человек myuri."""
    one, other = (make_hand(seed, start, {'variation': 0}) for seed, start in ((5, 1), (6, 2)))
    assert list_habits(one) == list_habits(other)
    assert one.determine_key_gap('t', 'h') == one.determine_key_hold('KeyT') == one.press_rest == 1.0


def test_press_is_shorter_than_blur_of_list():
    """
    Список подсказок закрывается через 150 мс после `blur`: нажатие дольше этого попадало уже не в подсказку.
    """
    holds = [make_hand(seed).determine_press_ms(planned_ms) for seed in range(60) for planned_ms in range(40, 400, 20)]
    assert 15.0 < min(holds) < max(holds) <= MAX_PRESS_MS


@pytest.mark.parametrize(('rate', 'is_paused'), [(1.0, True), (0, False)])
def test_pause_between_mouse_and_keys(rate: float, is_paused: bool):
    """Рука переходит с мыши на клавиши не мгновенно. Кто выключил паузы печати, не ждёт и здесь."""
    hand = make_hand(settings={'typing': {'pauses': {'rate': rate, 'length': 1.0}}})
    rng = make_rng(1)
    pauses = [hand.draw_pause_ms(pause=MOUSE_TO_KEYS, rng=rng) for _ in range(300)]
    if not is_paused:
        assert set(pauses) == {0.0}
        return

    assert MOUSE_TO_KEYS.low_ms <= min(pauses) < max(pauses) <= MOUSE_TO_KEYS.high_ms
    assert 150.0 < median(pauses) < 400.0


@pytest.mark.parametrize('side', [-0.95, 0.0, 0.7])
def test_press_stays_in_round_button(side: float):
    """В углу кнопки с `border-radius: 50%` нажатие достаётся тому, что под ней."""
    rng = make_rng(1)
    places = [make_hand().draw_height(y=118.0, top=100.0, height=40.0, side=side, rng=rng) for _ in range(300)]
    assert all(side ** 2 + ((place - 120.0) / 20.0) ** 2 < 1.0 for place in places)
    assert len({round(place) for place in places}) > 3


def list_shape(points: list[tuple], start: tuple[float, float], end: tuple[float, float]) -> list[tuple[float, float]]:
    """Где мышь в двадцатых долях времени: вдоль прямой и в стороне от неё, в долях её длины."""
    way_x, way_y = end[0] - start[0], end[1] - start[1]
    square = way_x ** 2 + way_y ** 2
    places = []
    for share in range(1, 20):
        moment = points[-1][2] * share / 20
        x, y = next((x - start[0], y - start[1]) for x, y, at_ms in points if at_ms >= moment)
        places.append(((x * way_x + y * way_y) / square, (y * way_x - x * way_y) / square))

    return places


def test_paths_are_no_recordings():
    """
    cursory берёт путь из 14-50 записей: на коротком ходе от логина к паролю из 780 пар запусков почти совпадали 146.
    """
    start, end = (300.0, 300.0), (440.0, 350.0)
    shapes = [list_shape(draw_path(make_person({'seed': seed}), start, end), start, end) for seed in range(40)]
    alike = [mean(math.dist(a, b) for a, b in zip(one, other, strict=True)) < 0.02 for one, other in combinations(shapes, 2)]
    assert sum(alike) < 0.02 * len(alike)


@pytest.mark.parametrize('length', [6.0, 60.0, 180.0, 700.0])
def test_mouse_makes_no_loops(length: float):
    """Запись с петлёй уводила мышь на 682 px при ходе в 180 px: меню под ней закрывалось."""
    start, end = (200.0, 360.0), (200.0 + length, 360.0)
    person = make_person({'seed': 1, 'settings': {'overshoot': {'radius': 0.0}}})
    asides = [abs(y - 360.0) for _ in range(300) for _, y, _ in draw_path(person, start, end)]
    assert max(asides) <= max(9.0, 0.3 * length + 1.0)


def test_straight_way_goes_through_corners():
    """Вдоль строки меню и вниз по её списку мышь идёт почти по прямым через угол."""
    person = make_person({'seed': 1})
    corner = (300.0, 500.0)
    for _ in range(50):
        points = draw_path(person, (300.0, 200.0), (600.0, 500.0), corners=[corner])
        assert min(math.dist(corner, (x, y)) for x, y, _ in points) < 1.0
        assert all(min(abs(x - 300.0), abs(y - 500.0)) < 16.0 for x, y, _ in points)
        assert [at_ms for *_, at_ms in points] == sorted(at_ms for *_, at_ms in points)


@pytest.mark.parametrize('text', ['Hello World! No. 5', 'Aa AA aa--', '7700900123', 'mississippi 1100'])
def test_keys_keep_order_of_plan(text: str):
    """Ритм двигает нажатия, а текст остаётся: клавиша отпущена до своего нового нажатия, Shift держится всю букву."""
    for seed in range(30):
        person = make_person({'seed': seed}, seed=seed)
        steps = type_text(person, text)
        downs = [key for _, action, key in steps if action == 'down' and key != 'Shift']
        assert ''.join(downs) == text
        held = set()
        for _, action, key in steps:
            code = person.keyboard.us_code_by_char.get(key, key)
            if action == 'up':
                held.remove(code)
                continue

            assert code not in held
            assert key == 'Shift' or ('Shift' in held) is (key.isupper() or key == '!')
            held.add(code)
        assert not held


def test_digit_is_released_before_next():
    """Поле на каждую цифру кода ведёт к следующему по `keyup`: внахлёст две цифры попадали в одно поле."""
    for seed in range(30):
        held = set()
        for _, action, key in type_text(make_person({'seed': seed}, seed=seed), '492817'):
            held ^= {key}
            assert len(held) <= 1, action


def test_keyboard_of_us_knows_codes():
    """Отпущенная «H» для Chrome уже «h»: клавишу отпускают по её месту."""
    codes = ProfileKeyboard(os='windows', languages=['en-US']).us_code_by_char
    assert (codes['H'], codes['h'], codes['!'], codes['1']) == ('KeyH', 'KeyH', 'Digit1', 'Digit1')


def test_mouse_keeps_wheel_of_system():
    """Привычки руки не трогают шаг колеса: на Windows щелчок это 100 px."""
    hand = make_hand(settings=ProfileMouse(os='windows', is_abs=True).generate_settings({}))
    assert hand.settings['scroll']['wheel']['px_per_notch'] == 100
