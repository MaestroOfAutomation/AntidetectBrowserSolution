"""Куда humanize нажимает и каким путём туда идёт: функции страницы работают в node драйвера, страница из прямоугольников."""
import json
import subprocess

import pytest
from patchright._impl._driver import compute_driver_executable

from antidetect.constants import (
    HUMANIZE_AIM_JS,
    HUMANIZE_FILLED_JS,
    HUMANIZE_HIT_JS,
    HUMANIZE_LEAVE_JS,
    HUMANIZE_POINT_WAY_JS,
    HUMANIZE_WAY_JS,
)

# Окно 1000x700. Элементы идут снизу вверх: верхний закрывает остальных. Буква в поле шириной 8 px.
PAGE_JS = """
globalThis.innerWidth = 1000;
globalThis.innerHeight = 700;
const isAt = ({box}, x, y) => x >= box.x && x < box.x + box.width && y >= box.y && y < box.y + box.height;
const fits = (element, selector) => selector.split(',').some(part => {
  const [, tag, name, value] = part.trim().match(/^([a-z]*)(?:\\[([a-z-]+)(?:=([a-z-]+))?\\])?$/);
  const own = element.attributes[name];
  return (!tag || tag === element.tag) && (!name || (value ? own === value : own !== undefined));
});
globalThis.Element = class {
  constructor({name, tag = 'div', box, parent, cursor, text, attributes = {}, isEditable = false}) {
    const [x, y, width, height] = box;
    Object.assign(this, {name, tag, cursor, text, attributes, box: {x, y, width, height}});
    Object.assign(this, {parentNode: elements[parent] ?? document, ownerDocument: document, isContentEditable: isEditable});
    if (tag === 'input') this.type = attributes.type ?? 'text';
    if (tag === 'textarea') this.type = tag;
    if (elements[parent]?.tag === 'svg') this.ownerSVGElement = elements[parent];
  }
  matches(selector) { return fits(this, selector); }
  closest(selector) { return this.matches(selector) ? this : this.parentNode.closest?.(selector) ?? null; }
  getRootNode() { return document; }
  getBoundingClientRect() {
    const {x, y, width, height} = this.box;
    return {x, y, width, height, left: x, top: y, right: x + width, bottom: y + height};
  }
};
const elements = {};
const document = {
  elementFromPoint: (x, y) => Object.values(elements).reverse().find(element => isAt(element, x, y)) ?? null,
  caretPositionFromPoint: (x, y) => {
    const field = document.elementFromPoint(x, y);
    return {offsetNode: field, offset: Math.min(Math.round((x - field.box.x) / 8), field.text?.length ?? 0)};
  },
};
globalThis.getComputedStyle = node => {
  let owner = node;
  while (owner !== document && !owner.cursor) owner = owner.parentNode;
  return {cursor: owner.cursor ?? 'auto', paddingLeft: '2px', paddingRight: '2px'};
};
for (const element of page) elements[element.name] = new Element(element);
document.body = elements.body;
const test = (e, {x, y}) => {
  let node = document.elementFromPoint(x, y);
  while (node && node !== e) node = node.parentNode;
  return node ? null : 'covered';
};
"""
BODY = {'name': 'body', 'tag': 'body', 'box': [0, 0, 1000, 700]}


def run_on_page(function: str, elements: list[dict], target: str, argument: dict) -> object:
    """Ответ функции страницы для этого элемента."""
    script = (
        f'const page = {json.dumps([BODY, *elements])};{PAGE_JS}'
        f'console.log(JSON.stringify(({function})(elements[{json.dumps(target)}], {json.dumps(argument)}, test) ?? null))'
    )
    node, _ = compute_driver_executable()
    completed = subprocess.run([node, '-e', script], capture_output=True, check=True, timeout=30)

    return json.loads(completed.stdout)


def aim(elements: list[dict], target: str, points: list[list[int]], near_points: tuple = ()) -> list[int] | None:
    """Точка, которую выбрал humanize, None вместо неё означает ровно середину."""
    x, y, width, height = next(element['box'] for element in elements if element['name'] == target)
    every_point = [*points, *near_points]
    index = run_on_page(HUMANIZE_AIM_JS, elements=elements, target=target, argument={
        'points': every_point,
        'wideCount': len(points),
        'middle': [x + width // 2, y + height // 2],
    })

    return None if index < 0 else every_point[index]


BUTTON = {'name': 'button', 'tag': 'button', 'box': [100, 100, 200, 40]}
ROW = {'name': 'row', 'tag': 'tr', 'box': [100, 100, 600, 40]}
CELLS = [{'name': f'cell {number}', 'tag': 'td', 'box': [100 + 200 * number, 100, 200, 40], 'parent': 'row'} for number in range(3)]


@pytest.mark.parametrize(('elements', 'target', 'points', 'expected'), [
    ([BUTTON], 'button', [[120, 110]], [120, 110]),
    # Значок рядом со словом: у крестика вкладки свой обработчик, поле кнопки вокруг них его не имеет.
    (
        [
            BUTTON,
            {'name': 'word', 'tag': 'span', 'box': [150, 110, 100, 20], 'parent': 'button'},
            {'name': 'cross', 'tag': 'span', 'box': [270, 110, 20, 20], 'parent': 'button'},
        ],
        'button',
        [[280, 120], [170, 120]],
        [170, 120],
    ),
    # Строка таблицы: Playwright жмёт среднюю ячейку, в соседней удаление.
    ([ROW, *CELLS], 'row', [[150, 120], [650, 120], [320, 120]], [320, 120]),
    # Ссылка в подписи флажка открывает правила вместо галочки.
    (
        [
            {'name': 'label', 'tag': 'label', 'box': [100, 100, 300, 24]},
            {'name': 'rules', 'tag': 'a', 'box': [300, 100, 60, 24], 'parent': 'label'},
        ],
        'label',
        [[320, 110], [140, 110]],
        [140, 110],
    ),
    # Щелчок по странице закрывает список, а не нажимает ссылку сбоку.
    ([{'name': 'link', 'tag': 'a', 'box': [40, 100, 200, 300]}], 'body', [[100, 200], [700, 300]], [700, 300]),
    # Чат закрыл середину кнопки: остаётся её открытый край.
    ([BUTTON, {'name': 'chat', 'box': [180, 90, 200, 60]}], 'button', [[200, 120], [130, 120]], [130, 120]),
    # Ни одна точка не годится.
    ([BUTTON], 'button', [[20, 20]], None),
])
def test_point_does_what_middle_does(elements: list[dict], target: str, points: list, expected: list | None):
    """Нажатие в стороне от середины делает то же, что нажатие Playwright в середину."""
    assert aim([BODY, *elements], target=target, points=points) == expected


@pytest.mark.parametrize('tag', ['canvas', 'iframe', 'video'])
def test_drawn_button_is_in_middle(tag: str):
    """Кнопку «Start» холст рисует в середине: 92 % нажатий в разные места холста шли мимо неё."""
    game = {'name': 'game', 'tag': tag, 'box': [100, 100, 640, 360]}
    assert aim([game], 'game', points=[[150, 150]], near_points=([424, 278],)) == [424, 278]


@pytest.mark.parametrize('attributes', [{'type': 'range'}, {'type': 'date'}, {'role': 'slider'}])
def test_slider_gets_exact_middle(attributes: dict[str, str]):
    """Щелчок по ползунку ставит половину, как у Playwright."""
    slider = {'name': 'slider', 'tag': 'input', 'box': [100, 100, 300, 16], 'attributes': attributes}
    assert aim([slider], 'slider', points=[[150, 108]], near_points=([252, 108],)) is None


@pytest.mark.parametrize(('own', 'points', 'expected'), [
    # Стрелки справа меняют число, крестик стирает поиск.
    ({'attributes': {'type': 'number'}}, [[290, 110], [110, 110], [240, 110]], [240, 110]),
    ({'attributes': {'type': 'search'}, 'text': 'shoes'}, [[290, 110], [230, 110]], [230, 110]),
    # Каретка встаёт в конец короткого текста, набранное дальше не попадает в его середину.
    ({'text': 'john.smith'}, [[120, 110], [260, 110]], [260, 110]),
    # Середина поля пришлась на текст: подходит только то же место между буквами.
    ({'text': 'a long text that goes on and on'}, [[120, 110], [260, 110], [202, 110]], [202, 110]),
    ({}, [[120, 110]], [120, 110]),
])
def test_click_puts_caret_where_middle_does(own: dict, points: list, expected: list):
    """Щелчок в поле ставит каретку туда же, куда Playwright, и не задевает кнопок внутри поля."""
    name_input = {'name': 'name', 'tag': 'input', 'box': [100, 100, 200, 30]} | own
    assert aim([name_input], 'name', points=points) == expected


MENU = [
    {'name': 'menu', 'tag': 'ul', 'box': [100, 50, 400, 30]},
    {'name': 'shop', 'tag': 'li', 'box': [100, 50, 100, 30], 'parent': 'menu'},
    {'name': 'help', 'tag': 'li', 'box': [200, 50, 100, 30], 'parent': 'menu'},
    {'name': 'list', 'tag': 'ul', 'box': [100, 80, 300, 120], 'parent': 'shop'},
    {'name': 'shoes', 'tag': 'li', 'box': [100, 140, 300, 30], 'parent': 'list'},
]


@pytest.mark.parametrize('function', [HUMANIZE_WAY_JS, f'(_, arg) => ({HUMANIZE_POINT_WAY_JS})(arg)'])
@pytest.mark.parametrize('is_hover', [True, False])
def test_way_keeps_menu_open(is_hover: bool, function: str):
    """
    Список меню закрывается, как только мышь прошла над соседней строкой: путь идёт вниз по самому списку.
    У page.mouse.move(x, y) элемента нет, его называет сама страница.
    """
    across = [[210, 65], [250, 100], [300, 150]]
    inside = [[150, 85], [160, 130], [300, 150]]
    index = run_on_page(function, elements=MENU, target='shoes', argument={
        'ways': [across, inside],
        'place': [150, 65],
        'isHover': is_hover,
    })
    assert index == 1


@pytest.mark.parametrize(('is_hover', 'expected'), [(True, 1), (False, 0)])
def test_way_between_far_elements(is_hover: bool, expected: int):
    """После наведения мышь ведут по кнопке и её списку. После нажатия открытого наведением нет, путь любой."""
    elements = [
        {'name': 'open', 'tag': 'button', 'box': [100, 100, 100, 30]},
        {'name': 'banner', 'box': [205, 100, 100, 30]},
        # Список React лежит в конце страницы, вдали от своей кнопки.
        {'name': 'list', 'box': [100, 130, 200, 200]},
        {'name': 'line', 'tag': 'a', 'box': [100, 200, 200, 30], 'parent': 'list'},
    ]
    index = run_on_page(HUMANIZE_WAY_JS, elements=elements, target='line', argument={
        'ways': [[[250, 115], [250, 215]], [[150, 135], [250, 215]]],
        'place': [150, 115],
        'isHover': is_hover,
    })
    assert index == expected


def test_mouse_leaves_panel_over_button():
    """Мышь по пути задела меню, и его панель закрыла кнопку: ближайшее пустое место снаружи закрывает панель."""
    elements = [
        {'name': 'target', 'tag': 'button', 'box': [300, 300, 100, 40]},
        {'name': 'site', 'tag': 'nav', 'box': [0, 0, 1000, 40]},
        {'name': 'panel', 'box': [200, 40, 400, 400], 'parent': 'site'},
        {'name': 'link', 'tag': 'a', 'box': [100, 40, 90, 400]},
    ]
    x, y = run_on_page(HUMANIZE_LEAVE_JS, elements=elements, target='target', argument={'place': [220, 60]})
    # Не панель, не ссылка рядом с ней и не строка самого меню.
    assert y > 40
    assert y >= 440 or not (200 <= x < 600 or 100 <= x < 190)


def test_mouse_stays_under_dialog():
    """Кнопку закрыло окно, до которого мышь не дотрагивалась: уводить её незачем."""
    elements = [
        {'name': 'target', 'tag': 'button', 'box': [300, 300, 100, 40]},
        {'name': 'dialog', 'box': [250, 250, 300, 200]},
    ]
    assert run_on_page(HUMANIZE_LEAVE_JS, elements=elements, target='target', argument={'place': [50, 60]}) is None


def test_words_of_slot_are_button():
    """
    Кнопка веб-компонента со словами в <slot>: Chrome называет над ними сам <fancy-button>, и клик говорил
    «<fancy-button> intercepts pointer events» до самого срока.
    """
    script = f"""
        globalThis.Element = class {{}};
        const host = {{}}, inner = {{}};
        const root = {{host, elementFromPoint: () => host, elementsFromPoint: () => [inner, host]}};
        const document = {{elementFromPoint: () => host}};
        Object.assign(host, {{shadowRoot: root, getRootNode: () => document}});
        Object.assign(inner, {{ownerDocument: document, parentNode: root, getRootNode: () => root}});
        const hit = {HUMANIZE_HIT_JS};
        console.log(JSON.stringify([
          hit(inner, {{x: 5, y: 5}}, () => '<fancy-button> intercepts pointer events'),
          hit(inner, null, () => 'element is not enabled'),
        ]));
    """
    node, _ = compute_driver_executable()
    completed = subprocess.run([node, '-e', script], capture_output=True, check=True, timeout=30)
    assert json.loads(completed.stdout) == [None, 'element is not enabled']


@pytest.mark.parametrize(('own', 'is_filled'), [
    ('{value: "", validity: {badInput: false}}', False),
    ('{value: "text", validity: {badInput: false}}', True),
    # В числовом поле «12-»: `value` пуст, а знаки на экране есть.
    ('{value: "", validity: {badInput: true}}', True),
])
def test_filled_field(own: str, is_filled: bool):
    """Ctrl+A нужен полю, в котором что-то есть."""
    node, _ = compute_driver_executable()
    script = f'console.log(JSON.stringify(({HUMANIZE_FILLED_JS})({own})))'
    completed = subprocess.run([node, '-e', script], capture_output=True, check=True, timeout=30)
    assert json.loads(completed.stdout) is is_filled
