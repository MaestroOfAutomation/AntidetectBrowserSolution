"""Страница профиля: что видят сайты, строки настроек, что было и кнопки по состоянию браузера."""
from datetime import timedelta
from functools import partial
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from nicegui import ui
from nicegui.testing import user_simulation

from antidetect.ai.structures import AiTask, EntryKind, RunEntry, RunStatus
from antidetect.gui.editor import ProfileEditor
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.profile_events import EventWords
from antidetect.gui.profile_settings import SettingWords
from antidetect.gui.rows import RowGenerator
from antidetect.gui.state import GuiState
from antidetect.manager import ProfileManager
from antidetect.proxy import ProxyParser
from antidetect.structures import (
    BrowserKind,
    GeoInfo,
    HistoryEvent,
    HistoryEventKind,
    Profile,
    ProxyCheck,
    utc_now,
)
from tests.conftest import show_editor
from tests.test_gui_tasks import save_run
from tests.test_gui_wall import SitePage, show_running
from tests.test_manager import make_session

PROXY = 'socks5://user:secret@203.0.113.20:1080'


@pytest.fixture
def state(tmp_path: Path) -> GuiState:
    """Окно с одним профилем."""
    manager = ProfileManager(tmp_path / 'home')
    manager.store.save_profile(Profile(
        profile_id='p1',
        name='Shop',
        browser=BrowserKind.ABS,
        tags=['work'],
        created_at=utc_now() - timedelta(days=9),
    ))

    return GuiState(manager)


@pytest.fixture
def editor(state: GuiState) -> ProfileEditor:
    """Страница профиля, действия таблицы и прогоны только запоминаются."""
    return ProfileEditor(
        state=state,
        starter=ProfileStarter(state),
        on_created=lambda _: None,
        run_action=AsyncMock(),
        open_run=Mock(),
    )


def list_buttons(editor: ProfileEditor) -> list[str]:
    """Видимые кнопки браузера в шапке."""
    buttons = (editor.start_button, editor.stop_button, editor.window_button, editor.run_button)

    return [button.text for button in buttons if button.visible]


def make_start(hours_ago: float, length_min: float | None = None, ip: str = '') -> HistoryEvent:
    """Запуск из журнала."""
    started_at = utc_now() - timedelta(hours=hours_ago)
    geo = GeoInfo(ip=ip, country_code='DE', timezone='Europe/Berlin') if ip else None

    return HistoryEvent(
        event=HistoryEventKind.STARTED,
        browser=BrowserKind.ABS,
        at=started_at,
        stopped_at=started_at + timedelta(minutes=length_min) if length_min else None,
        has_proxy=bool(ip),
        geo=geo,
    )


async def test_closed_profile(state: GuiState, editor: ProfileEditor):
    """У закрытого здорового профиля нет слова о состоянии и живого экрана, залита одна кнопка «Start»."""
    async with user_simulation(partial(show_editor, editor, 'p1')) as user:
        await user.open('/')
        assert list_buttons(editor) == ['Start']
        assert not editor.state_box.visible
        assert editor.screen is None
        assert editor.opened_id == 'p1'
        await user.should_see('What happened')
        editor._close()
        assert editor.opened_id == ''
        await user.should_not_see('What happened')


@pytest.mark.parametrize(('headless', 'buttons'), [(False, ['Stop', 'Show the window']), (True, ['Stop'])])
async def test_open_profile(tmp_path: Path, state: GuiState, editor: ProfileEditor, headless: bool, buttons: list[str]):
    """Открытый профиль показывает живой экран, а окно вперёд зовёт только браузер с окном. Закрылся, и экрана нет."""
    async with user_simulation(partial(show_editor, editor, 'p1')) as user:
        await user.open('/')
        session = make_session(tmp_path, state.manager.store.get_profile('p1'), [SitePage('https://shop.example/')], headless=headless)
        show_running(state, session)
        with user:
            editor._refresh()
        assert list_buttons(editor) == buttons
        assert editor.screen is not None
        await user.should_see('just now')
        runtime = state.manager.determine_state('p1')
        runtime.status, runtime.session = type(runtime.status).STOPPED, None
        with user:
            editor._refresh()
        assert editor.screen is None
        assert list_buttons(editor) == ['Start']


async def test_window_of_silent_browser(tmp_path: Path, state: GuiState, editor: ProfileEditor):
    """Окно не отвечает: страница говорит об этом, а не молчит."""
    async with user_simulation(partial(show_editor, editor, 'p1')) as user:
        await user.open('/')
        session = make_session(tmp_path, state.manager.store.get_profile('p1'), [SitePage('https://shop.example/')], headless=False)
        show_running(state, session)
        editor.windows.show = AsyncMock(side_effect=TimeoutError)
        with user:
            await editor._show_window()
        await user.should_see('The window of Shop does not answer.')


async def test_run_of_ai_has_its_button(tmp_path: Path, state: GuiState, editor: ProfileEditor):
    """ИИ спрашивает: вместо окна залита «Answer», она открывает прогон."""
    run = save_run(state, status=RunStatus.ASKING, entries=[RunEntry(kind=EntryKind.QUESTION, text='Which size?')])
    async with user_simulation(partial(show_editor, editor, 'p1')) as user:
        await user.open('/')
        show_running(state, make_session(tmp_path, state.manager.store.get_profile('p1'), [SitePage('https://shop.example/')], headless=False))
        with user:
            editor._refresh()
            assert list_buttons(editor) == ['Stop', 'Answer']
            await user.should_see('Which size?')
            await editor._press_run()
    editor.open_run.assert_called_once_with(run)


@pytest.mark.parametrize(('status', 'buttons'), [
    (RunStatus.WAITING, ['Start']),
    (RunStatus.RUNNING, ['Start', 'Watch']),
    (RunStatus.ASKING, ['Start', 'Answer']),
])
async def test_run_without_browser_has_one_main_button(
    state: GuiState, editor: ProfileEditor, status: RunStatus, buttons: list[str],
):
    """Прогон стоит в очереди или его браузер ещё закрыт: залита одна кнопка, при кнопке прогона это не «Start»."""
    save_run(state, status=status, entries=[RunEntry(kind=EntryKind.QUESTION, text='Which size?')])
    async with user_simulation(partial(show_editor, editor, 'p1')) as user:
        await user.open('/')
        for titles in (buttons, ['Start']):
            assert list_buttons(editor) == titles
            filled = [
                button.text
                for button in (editor.start_button, editor.run_button)
                if button.visible and 'btn-primary' in button.classes
            ]
            assert filled == titles[-1:]
            state.ai.run_by_id.clear()
            with user:
                editor._refresh()


async def test_other_proxy_from_card(state: GuiState, editor: ProfileEditor):
    """Прокси не отвечает: причина и поле стоят в карточке, текст не по форме объяснён, верный прокси сохранён у профиля."""
    store = state.manager.store
    [entry] = store.add_proxies(proxies=[ProxyParser().parse(PROXY)], tags=[])
    entry.check = ProxyCheck(is_ok=False, error='Proxy socks5://203.0.113.20:1080 does not work: wrong login or password')
    store.update_profile(profile_id='p1', changes={'proxy_id': entry.proxy_id})
    async with user_simulation(partial(show_editor, editor, 'p1')) as user:
        await user.open('/')
        assert editor.place_card.card.tone == 'bad'
        assert editor.paste_input.visible
        editor.paste_input.set_value('nonsense')
        with user:
            editor._take_pasted()
        assert editor.paste_input.error
        assert store.get_profile('p1').proxy_id == entry.proxy_id
        editor.paste_input.set_value('203.0.113.21:1080:bob:secret')
        with user:
            editor._take_pasted()
            editor._refresh()
        assert not editor.paste_input.visible
    new_entry = store.get_proxy(store.get_profile('p1').proxy_id)
    assert new_entry.proxy_id != entry.proxy_id
    assert store.parse_proxy(new_entry).host == '203.0.113.21'


async def test_one_row_is_open(state: GuiState, editor: ProfileEditor):
    """Строки раскрываются по одной, повторное нажатие закрывает."""
    async with user_simulation(partial(show_editor, editor, 'p1')) as user:
        await user.open('/')
        rows = editor.settings.row_by_name

        def list_opened() -> list[str]:
            """Раскрытые строки."""
            return [name for name, row in rows.items() if row.body.visible]

        assert list_opened() == []
        editor.settings._toggle('window')
        editor.settings._toggle('cookies')
        assert list_opened() == ['cookies']
        assert rows['cookies'].button.props['aria-expanded'] == 'true'
        editor.settings._toggle('cookies')
        assert list_opened() == []


@pytest.mark.parametrize(
    ('names', 'opened_name'),
    [({'window'}, 'window'), ({'seed'}, 'developers'), ({'fingerprint_config'}, 'developers')],
)
async def test_bad_field_is_opened(editor: ProfileEditor, names: set[str], opened_name: str):
    """Проверка профиля нашла поле: раскрыта строка, где оно стоит."""
    async with user_simulation(partial(show_editor, editor, 'p1')) as user:
        await user.open('/')
        editor._open_problems(names)
        assert editor.settings.opened_name == opened_name


async def test_deleted_here_has_one_notice(state: GuiState, editor: ProfileEditor):
    """Профиль удалён со своей страницы: о нём уже сказала таблица, страница закрывается молча."""

    async def delete(event_name: str, profile_id: str):
        """Удаление из меню таблицы."""
        assert event_name == 'delete'
        state.manager.store.delete_profile(profile_id)

    editor.run_action = delete
    async with user_simulation(partial(show_editor, editor, 'p1')) as user:
        await user.open('/')
        with user:
            await editor._delete()
            editor._refresh()
        assert editor.opened_id == ''
        await user.should_not_see('Shop was deleted.')


async def test_actions_save_first(state: GuiState, editor: ProfileEditor):
    """Меню страницы зовёт действие таблицы, набранное до этого уже сохранено."""
    saved_names = []

    async def run(event_name: str, profile_id: str):
        """Действие таблицы видит профиль таким, каким его набрали."""
        saved_names.append((event_name, state.manager.store.get_profile(profile_id).name))

    editor.run_action = run
    async with user_simulation(partial(show_editor, editor, 'p1')) as user:
        await user.open('/')
        editor.form.name = 'Shop 2'
        with user:
            await editor._run('cookies')
    assert saved_names == [('cookies', 'Shop 2')]


@pytest.fixture
def words(state: GuiState) -> EventWords:
    """Слова о том, что было."""
    return EventWords(state=state, states=RowGenerator(state).states)


def list_texts(state: GuiState, words: EventWords, events: list[HistoryEvent]) -> list[str]:
    """Строки «What happened» сверху вниз."""
    return [line.text for line in words.list_lines(profile=state.manager.store.get_profile('p1'), events=events)]


def test_events_of_starts(state: GuiState, words: EventWords):
    """Запуск говорит, сколько был открыт, а IP называет, когда он другой. Прокси молчал, это беда."""
    silent = make_start(hours_ago=1, length_min=1)
    silent.has_proxy = True
    events = [
        silent,
        make_start(hours_ago=2, length_min=30, ip='203.0.113.9'),
        make_start(hours_ago=3, length_min=30, ip='203.0.113.9'),
    ]
    assert list_texts(state, words, events) == [
        'Open for 1 min, the proxy did not answer',
        'Open for 30 min',
        'Open for 30 min, IP 203.0.113.9',
        'Created',
    ]


def test_start_for_deed_is_left_out(state: GuiState, words: EventWords):
    """Браузер открывали только прогреть или для задачи ИИ: одна строка о деле, а не две."""
    warm_start = make_start(hours_ago=5, length_min=10)
    warm_up = HistoryEvent(event=HistoryEventKind.WARMED_UP, at=warm_start.stopped_at, search_count=4, site_count=2, video_count=0)
    run_start = make_start(hours_ago=1, length_min=10)
    save_run(state, status=RunStatus.STOPPED, entries=[
        RunEntry(kind=EntryKind.PERSON, text='Compare prices', created_at=run_start.at),
        RunEntry(kind=EntryKind.STEP, text='Open', created_at=run_start.stopped_at),
    ])
    texts = list_texts(state, words, [run_start, warm_up, warm_start])
    assert len(texts) == 3
    assert texts[0].startswith('Stopped · ')
    assert texts[1:] == ['Warmed up: 4 searches, 2 sites', 'Created']


def test_failed_start_has_reason(state: GuiState, words: EventWords):
    """Не открылся: причина без адреса прокси."""
    state.problem_by_profile['p1'] = 'Proxy socks5://203.0.113.20:1080 does not work: wrong login or password'
    assert list_texts(state, words, [])[0] == 'Did not open · Wrong login or password'


def test_rows_of_new_profile(state: GuiState):
    """У нового профиля закрытые строки говорят, что внутри пусто."""
    profile = state.manager.store.get_profile('p1')
    text_by_name = SettingWords(state).describe(profile=profile, events=[])
    assert {name: setting.text for name, setting in text_by_name.items()} == {
        'logins': 'None',
        'pages': 'Profile page',
        'extensions': 'None',
        'cookies': 'None',
        'warm_up': 'Not warmed up yet',
        'tasks': 'None',
        'window': 'Any size',
        'developers': f'Fingerprint number: {profile.seed}',
    }
    assert text_by_name['window'].note == 'Save memory: off'


@pytest.mark.parametrize(
    ('changes', 'text', 'note'),
    [
        ({'tabs': ['https://www.mail.example/inbox', 'https://mail.example/sent']}, 'mail.example', '2 saved tabs'),
        ({'start_urls': ['https://shop.example']}, 'shop.example', '1 start page'),
    ],
)
def test_pages_of_profile(state: GuiState, changes: dict, text: str, note: str):
    """Чем откроется браузер: сохранённые вкладки раньше стартовых страниц, сайт назван один раз."""
    profile = state.manager.store.update_profile(profile_id='p1', changes=changes)
    setting = SettingWords(state).describe(profile=profile, events=[])['pages']
    assert (setting.text, setting.note) == (text, note)


def test_task_of_profile(state: GuiState):
    """Задача, где профиль в списке, названа с последним исходом, чужая нет."""
    run = save_run(state, status=RunStatus.STOPPED)
    task: AiTask = state.ai.task_by_id[run.task_id]
    state.ai.save_task(task.model_copy(update={'row_ids': ['p1']}))
    state.ai.save_task(AiTask(title='Foreign', prompt='Read', row_ids=['p2']))
    setting = SettingWords(state).describe(profile=state.manager.store.get_profile('p1'), events=[])['tasks']
    assert setting.text == task.title
    assert setting.note == 'Stopped · Just now'


async def test_every_field_has_its_place(state: GuiState, editor: ProfileEditor):
    """Каждое поле прежней панели есть на странице, в её окнах и строках."""
    async with user_simulation(partial(show_editor, editor, 'p1')) as user:
        await user.open('/')
        boxes = (editor.page_box, editor.place_dialog, editor.device_dialog, editor.clock_dialog)
        elements = [element for box in boxes for element in box.descendants()]
        labels = {element.props['aria-label'] for element in elements if 'aria-label' in element.props}
        texts = {element.text for element in elements if isinstance(element, ui.label | ui.switch | ui.checkbox | ui.button)}
    assert labels >= {
        'Name', 'Notes', 'New proxy', 'Time zone', 'Language', 'Start pages', 'Fingerprint number',
    }
    assert texts >= {
        'Name', 'Color', 'Proxy', 'Browser', 'System', 'Geolocation', 'WebRTC', 'Fixed', 'Save memory',
        'Open a CDP port for Playwright and Puppeteer', 'Fingerprint keys', 'Id', 'Data folder', 'Created',
        'Reset browser data…', 'Add extension…',
    }
