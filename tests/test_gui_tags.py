"""Теги на странице профилей: ряд со счётчиками над списком и окно «Tag…» для выбранных профилей."""
import json
from collections.abc import Callable
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import user_simulation

from antidetect.gui.constants import TAG_ROW_SCRIPT
from antidetect.gui.profiles import ProfilesPage
from antidetect.gui.state import GuiState
from antidetect.gui.tag_dialog import TagDialog
from antidetect.gui.widgets import Toast
from antidetect.manager import ProfileManager
from antidetect.structures import Profile
from tests.conftest import wait_until
from tests.test_driver import run_node

TAGS_BY_NAME = {'Shop 1': ['shop', 'de'], 'Shop 2': ['shop'], 'Mail 1': ['mail', 'de'], 'Mail 2': []}


@pytest.fixture
def state(tmp_path: Path) -> GuiState:
    """Приложение с четырьмя профилями, у трёх есть теги."""
    state = GuiState(ProfileManager(tmp_path))
    for name, tags in TAGS_BY_NAME.items():
        state.manager.store.save_profile(Profile(name=name, tags=tags))

    return state


@pytest.fixture
def page(state: GuiState) -> ProfilesPage:
    """Страница профилей."""
    return ProfilesPage(
        state=state,
        open_proxies=lambda: None,
        connect_script=lambda profile_id: None,
        open_run=print,
        open_logins=print,
    )


def read_tags(state: GuiState) -> dict[str, list[str]]:
    """Теги каждого профиля."""
    return {profile.name: profile.tags for profile in state.manager.store.list_profiles()}


def read_row(page: ProfilesPage) -> dict[str, str]:
    """Теги ряда по порядку и их счётчики."""
    return {tag: label.text for tag, label in page.tag_row.count_label_by_tag.items()}


async def test_tag_is_picked_and_dropped(page: ProfilesPage):
    """Щелчок по тегу оставляет его профили, повторный возвращает всех, список сбоку показывает то же самое."""
    async with user_simulation(page.render) as user:
        await user.open('/')
        assert read_row(page) == {'de': '2', 'shop': '2', 'mail': '1'}
        button = page.tag_row.button_by_tag['shop']
        with user:
            page.tag_row.pick('shop')
        assert {row['name'] for row in page.table.rows} == {'Shop 1', 'Shop 2'}
        assert (page.tag_row.tag_select.value, button.props['aria-pressed']) == (['shop'], 'true')
        assert page.read_place()['tags'] == 'shop'
        with user:
            page.tag_row.pick('mail')
        assert {row['name'] for row in page.table.rows} == {'Mail 1'}
        with user:
            page.tag_row.pick('mail')
        assert (len(page.table.rows), button.props['aria-pressed']) == (4, 'false')


async def test_list_picks_several_tags(page: ProfilesPage):
    """В списке отмечают несколько тегов, а щелчок по одному из них убирает только его."""
    async with user_simulation(page.render) as user:
        await user.open('/')
        page.tag_row.tag_select.set_value(['mail', 'shop'])
        assert {row['name'] for row in page.table.rows} == {'Mail 1', 'Shop 1', 'Shop 2'}
        with user:
            page.tag_row.pick('shop')
        assert (page.tag_row.picked, len(page.table.rows)) == (['mail'], 1)


async def test_counts_follow_search(page: ProfilesPage):
    """Счётчик говорит, сколько профилей останется после щелчка: поиск его меняет, выбранный тег нет."""
    async with user_simulation(page.render) as user:
        await user.open('/')
        page.search_input.set_value('shop')
        assert read_row(page) == {'de': '1', 'shop': '2', 'mail': '0'}
        with user:
            page.tag_row.pick('de')
        assert read_row(page) == {'de': '1', 'shop': '2', 'mail': '0'}


async def test_row_leaves_empty_list(page: ProfilesPage):
    """Поиск ничего не нашёл: ряда из одного «+3» нет, а выбранный тег остаётся, иначе его не снять."""
    async with user_simulation(page.render) as user:
        await user.open('/')
        page.search_input.set_value('nothing')
        assert not page.tag_row.row.visible
        with user:
            page.tag_row.pick('shop')
        assert page.tag_row.row.visible


async def test_deleted_tag_leaves_filter(state: GuiState, page: ProfilesPage):
    """Выбранного тега больше нет ни у кого: фильтр снят, а без тегов нет и ряда."""
    async with user_simulation(page.render) as user:
        await user.open('/')
        with user:
            page.tag_row.pick('mail')
            for profile in state.manager.store.list_profiles():
                state.manager.store.update_profile(profile_id=profile.profile_id, changes={'tags': []})
            page.refresh()
        assert (page.tag_row.picked, len(page.table.rows), page.tag_row.row.visible) == ([], 4, False)


@pytest.mark.parametrize(('width', 'picked', 'counts', 'shown', 'more'), [
    (1000, [], [5, 4, 3], [0, 1, 2], ''),
    (300, [], [5, 4, 3], [0, 1], '+1'),
    (300, [2], [5, 4, 3], [0, 2], '+1'),
    (1000, [], [5, 0, 3], [0, 2], '+1'),
    (1000, [1], [5, 0, 3], [0, 1, 2], ''),
    (100, [], [5, 4, 3], [], '+3'),
])
def test_row_of_tags_is_one_line(width: int, picked: list[int], counts: list[int], shown: list[int], more: str):
    """Что не поместилось, уходит в «+7». Выбранный тег виден всегда, тег без найденных профилей места не занимает."""
    script = TAG_ROW_SCRIPT.replace('<script>', '').replace('</script>', '')
    assert run_node(f"""
        const tags = {json.dumps(counts)}.map((count, index) => ({{
          hidden: false, offsetWidth: 98, ariaPressed: String({json.dumps(picked)}.includes(index)),
          querySelector: () => ({{ textContent: String(count) }}),
        }}));
        const more = {{ dataset: {{}} }};
        const row = {{
          offsetParent: {{}}, clientWidth: {width}, dataset: {{ rest: '0' }},
          querySelector: () => more, querySelectorAll: () => tags,
        }};
        const document = {{ documentElement: {{}}, querySelectorAll: () => [row] }};
        class ResizeObserver {{
          constructor(handler) {{ this.handler = handler; }}
          observe(target) {{ this.handler([{{ target }}]); }}
        }}
        class MutationObserver {{
          constructor(handler) {{ this.handler = handler; }}
          observe(target) {{ if (target === document.documentElement) this.handler(); }}
        }}
        {script}
        const shown = tags.flatMap((tag, index) => (tag.hidden ? [] : [index]));
        console.log(JSON.stringify([shown, more.dataset.count]));
    """) == [shown, more]


@pytest.mark.parametrize(('wishes', 'typed', 'tags_by_name'), [
    ({}, '', {}),
    ({'shop': True}, '', {'Mail 1': ['mail', 'de', 'shop']}),
    ({'de': False, 'mail': False}, '', {'Shop 1': ['shop'], 'Mail 1': []}),
    ({}, ' vip ', {'Shop 1': ['shop', 'de', 'vip'], 'Shop 2': ['shop', 'vip'], 'Mail 1': ['mail', 'de', 'vip']}),
    ({'de': False}, 'de', {'Shop 2': ['shop', 'de']}),
])
async def test_tags_of_selected_change(
    state: GuiState,
    monkeypatch: pytest.MonkeyPatch,
    wishes: dict[str, bool],
    typed: str,
    tags_by_name: dict[str, list[str]],
):
    """Тег добавляется и снимается у выбранных, черта не меняет ничего, «Undo» возвращает прежние теги."""
    undos: list[tuple[str, Callable[[], None]]] = []
    monkeypatch.setattr(Toast, 'show_undo', lambda text, on_undo: undos.append((text, on_undo)))
    selected = [profile for profile in state.manager.store.list_profiles() if profile.name != 'Mail 2']
    dialog = TagDialog(state=state, profiles=selected)
    async with user_simulation(dialog.show) as user:
        await user.open('/')
        checkboxes = {checkbox.text: checkbox for checkbox in user.find(kind=ui.checkbox).elements}
        assert {tag: checkbox.value for tag, checkbox in checkboxes.items()} == {'de': None, 'mail': None, 'shop': None}
        await user.should_see('1 of 3 profiles')
        for tag, is_wished in wishes.items():
            checkboxes[tag].set_value(is_wished)
        dialog.tag_input.set_value(typed)
        user.find('Save').click()
        await wait_until(lambda: not dialog.dialog.value, 'Окно не закрылось')
    assert read_tags(state) == TAGS_BY_NAME | tags_by_name
    assert len(undos) == bool(tags_by_name)
    for text, undo in undos:
        assert text == f'Tags are changed in {len(tags_by_name)} profile{"s" * (len(tags_by_name) > 1)}.'
        undo()
    assert read_tags(state) == TAGS_BY_NAME


async def test_tag_of_all_is_ticked(state: GuiState):
    """Тег есть у всех выбранных: галочка стоит, снять её значит убрать тег у каждого."""
    selected = [profile for profile in state.manager.store.list_profiles() if 'shop' in profile.tags]
    dialog = TagDialog(state=state, profiles=selected)
    async with user_simulation(dialog.show) as user:
        await user.open('/')
        [checkbox] = [found for found in user.find(kind=ui.checkbox).elements if found.text == 'shop']
        assert checkbox.value is True
        checkbox.set_value(False)
        user.find('Save').click()
        await wait_until(lambda: not dialog.dialog.value, 'Окно не закрылось')
    assert (read_tags(state)['Shop 1'], read_tags(state)['Shop 2']) == (['de'], [])
