"""Перенос настроек на другой компьютер: что уходит в файл, что он меняет на новом месте и что ничего не стирает."""

import codecs
import json
from datetime import timedelta
from pathlib import Path

import pytest

import antidetect
from antidetect.ai.computer_move import ComputerImport
from antidetect.ai.config_files import ConfigFiles, ConfigFormatError
from antidetect.ai.structures import (
    AiRun,
    AiTask,
    ComputerImported,
    EntryKind,
    MovedKind,
    NewProfiles,
    RunEntry,
    RunStatus,
    StartPlan,
    ValueKind,
    ValueSource,
)
from antidetect.gui.state import GuiState
from antidetect.manager import ProfileManager
from antidetect.profile_parts import TransferProgress
from antidetect.sealed_file import SealedFileError, WrongPasswordError
from antidetect.structures import AiSource, BrowserKind, Profile, ProxyEntry, utc_now
from tests.test_extensions import MANIFEST, open_wallet
from tests.transfer_files import PASSWORD, quicken_keys, write_config

SECRET = 'Kq7-secret'
PROXY_URL = f'socks5://ann:{SECRET}@203.0.113.7:1080'


def make_app(folder: Path) -> GuiState:
    """Приложение с пустой папкой данных."""
    return GuiState(ProfileManager(folder))


@pytest.fixture
def old(tmp_path: Path) -> GuiState:
    """Приложение, которое переезжает: ключи, прокси, задача с расписанием, список, заметки и расширение."""
    state = make_app(tmp_path / 'old')
    store = state.manager.store
    store.save_settings(store.settings.model_copy(update={
        'ai_rules': 'Never subscribe',
        'five_sim_key': 'sim-key',
        'chrome_path': '/opt/chrome',
        'restore_tabs': False,
    }))
    store.take_proxies([ProxyEntry(proxy_id='proxy-old', url=PROXY_URL, tags=['shop'])])
    store.save_profile(Profile(profile_id='p1', name='Private name'))
    state.ai.save_source(AiSource(source_id='ai-old', name='OpenRouter', url='https://ai.example/v1', key='sk-old', model='small'))
    state.ai.save_form(AiTask(
        task_id='0000000a',
        prompt='Sign up with {email}',
        source_id='ai-old',
        model='small',
        uses_new_profiles=True,
        new_profiles=NewProfiles(count=2, proxy='proxy-old'),
        source_by_name={'email': ValueSource(kind=ValueKind.LIST, list_name='emails')},
        plan=StartPlan(week_days=[0, 1, 2, 3, 4, 5, 6]),
    ))
    state.ai._save_run(make_run(task_id='0000000a', result_by_name={'account': 'Private result'}))
    state.ai.lists.save(list_name='emails', lines=['ann@mail.example', 'bob@mail.example'])
    state.ai.sites.save(host='shop.example', text='Close the cookie window first')
    ConfigFiles(state.ai).catalog.install(package=open_wallet(), is_shared=True)

    return state


@pytest.fixture
def new(tmp_path: Path) -> GuiState:
    """Приложение на новом компьютере."""
    return make_app(tmp_path / 'new')


def make_run(**changes) -> AiRun:
    """Прогон, который закончился."""
    fields = {
        'task_id': '0000000b',
        'profile_id': 'p1',
        'profile_name': 'Private name',
        'model': 'small',
        'status': RunStatus.DONE,
        'entries': [RunEntry(kind=EntryKind.PERSON, text='Sign up with {email}')],
    }

    return AiRun(**(fields | changes))


async def export(state: GuiState) -> bytes:
    """Файл, который сохранил человек."""
    exported = await ConfigFiles(state.ai).export()
    assert exported.problems == []

    return exported.text.encode()


async def take(content: bytes, state: GuiState, keeps_plans: bool = False) -> ComputerImported:
    """Импорт открытого файла: его писали версии до 6.2, и так же лежит копия прежнего."""
    path = state.manager.store.data_path / 'moved.json'
    path.write_bytes(content)
    computer_import = ComputerImport(state.ai)
    opened = await computer_import.open_file(path)

    return await computer_import.take(
        files=[opened], kinds=frozenset(MovedKind), keeps_plans=keeps_plans, progress=TransferProgress(),
    )


async def move(content: bytes, state: GuiState, keeps_plans: bool = False) -> Path:
    """Импорт без потерь, ответ: где лежит копия прежнего."""
    imported = await take(content, state, keeps_plans=keeps_plans)
    assert imported.problems == []

    return imported.backup_path


async def test_everything_comes_to_new_computer(old: GuiState, new: GuiState):
    """На новом компьютере те же настройки, ключи, прокси, задача, список, заметки и расширение, и после перезапуска тоже."""
    await move(await export(old), new)
    state = make_app(new.manager.store.data_path)
    settings = state.manager.store.settings
    assert (settings.ai_rules, settings.five_sim_key, settings.restore_tabs) == ('Never subscribe', 'sim-key', False)
    [source] = settings.ai_sources
    assert (source.name, source.key) == ('OpenRouter', 'sk-old')
    [entry] = state.manager.store.list_proxies()
    assert (entry.url, entry.tags) == (PROXY_URL, ['shop'])
    [task] = state.ai.list_tasks()
    assert (task.prompt, task.source_id, task.new_profiles.proxy) == ('Sign up with {email}', source.source_id, entry.proxy_id)
    assert state.ai.lists.read('emails') == ['ann@mail.example', 'bob@mail.example']
    assert state.ai.sites.find_text('shop.example') == 'Close the cookie window first'
    [extension] = ConfigFiles(state.ai).catalog.list_extensions()
    assert (extension.title, extension.is_shared) == (MANIFEST['name'], True)


async def test_place_of_extension_moves(old: GuiState, new: GuiState):
    """Тег расширения и самообновление едут на новый компьютер вместе с ним."""
    catalog = ConfigFiles(old.ai).catalog
    notes = catalog.install(package=open_wallet(name='Notes'), is_shared=False)
    catalog.change_record(name=notes.name, changes={'tags': ['shop'], 'updates_itself': True})
    await move(await export(old), new)
    catalog = ConfigFiles(new.ai).catalog
    [notes] = [extension for extension in catalog.list_extensions() if extension.title == 'Notes']
    assert (notes.is_shared, notes.tags) == (False, ('shop',))
    assert catalog.find_record(notes.name).updates_itself


async def test_profiles_and_runs_stay(old: GuiState, new: GuiState):
    """Профили, прогоны и пути этого компьютера в файл не попадают."""
    content = await export(old)
    assert b'Private' not in content
    assert b'/opt/chrome' not in content
    await move(content, new)
    assert not new.manager.store.profile_by_id
    assert not new.ai.run_by_id


@pytest.mark.parametrize('is_chosen', [True, False])
async def test_browser_goes_only_when_chosen(old: GuiState, new: GuiState, is_chosen: bool):
    """Браузер для новых профилей переезжает, только если его выбрал человек, а не приложение."""
    for state, browser, was_chosen in ((old, BrowserKind.CHROMIUM, is_chosen), (new, BrowserKind.ABS, True)):
        store = state.manager.store
        store.save_settings(store.settings.model_copy(update={'default_browser': browser, 'is_browser_chosen': was_chosen}))
    await move(await export(old), new)
    settings = new.manager.store.settings
    assert settings.default_browser is (BrowserKind.CHROMIUM if is_chosen else BrowserKind.ABS)
    assert settings.is_browser_chosen


async def test_import_deletes_nothing(old: GuiState, new: GuiState):
    """Свои прокси, ключи, задачи, строки и заметки нового компьютера остаются, пустые поля файла их не стирают."""
    store = old.manager.store
    store.save_settings(store.settings.model_copy(update={'five_sim_key': '', 'ai_rules': ''}))
    store = new.manager.store
    store.save_settings(store.settings.model_copy(update={'five_sim_key': 'my-key', 'ai_rules': 'My rule'}))
    store.take_proxies([ProxyEntry(proxy_id='mine', url='socks5://203.0.113.8:1080')])
    new.ai.save_source(AiSource(source_id='my-ai', name='Mine', url='https://my.example/v1', key='sk-my', model='big'))
    new.ai.save_task(AiTask(task_id='0000000c', prompt='My task'))
    new.ai.lists.save(list_name='emails', lines=['my@mail.example', 'ann@mail.example'])
    await move(await export(old), new)
    assert (store.settings.five_sim_key, store.settings.ai_rules) == ('my-key', 'My rule')
    assert {entry.proxy_id for entry in store.list_proxies()} == {'mine', 'proxy-old'}
    assert {source.name for source in store.settings.ai_sources} == {'Mine', 'OpenRouter'}
    assert {task.prompt for task in new.ai.list_tasks()} == {'My task', 'Sign up with {email}'}
    assert new.ai.lists.read('emails') == ['my@mail.example', 'ann@mail.example', 'bob@mail.example']


async def test_known_proxy_and_ai_are_not_doubled(old: GuiState, new: GuiState):
    """Тот же прокси и тот же ключ уже есть под другими id: второй копии нет, задача смотрит на здешние."""
    new.manager.store.take_proxies([ProxyEntry(proxy_id='mine', url=PROXY_URL, throwaway=True)])
    new.ai.save_source(AiSource(source_id='my-ai', name='Mine', url='https://ai.example/v1', key='sk-old', model='big'))
    await move(await export(old), new)
    [entry] = new.manager.store.list_proxies()
    assert (entry.proxy_id, entry.throwaway) == ('mine', False)
    [source] = new.manager.store.settings.ai_sources
    assert (source.source_id, source.model) == ('my-ai', 'big')
    [task] = new.ai.list_tasks()
    assert (task.new_profiles.proxy, task.source_id) == ('mine', 'my-ai')


async def test_second_import_brings_changes(old: GuiState, new: GuiState):
    """Тот же файл ещё раз ничего не удваивает. Правленая задача встаёт рядом с номером: здешнюю файл не затирает."""
    for _ in range(2):
        await move(await export(old), new)
    assert len(new.ai.list_tasks()) == 1
    task = old.ai.task_by_id['0000000a']
    task.prompt = 'Sign up with {email} again'
    old.ai.save_task(task)
    old.ai.sites.save(host='shop.example', text='No cookie window any more')
    old.ai.sites.notes_by_host['shop.example'].updated_at = utc_now() + timedelta(seconds=1)
    await move(await export(old), new)
    assert {(task.name, task.prompt) for task in new.ai.list_tasks()} == {
        ('', 'Sign up with {email}'),
        ('Sign up with {email} again 2', 'Sign up with {email} again'),
    }
    assert new.ai.sites.find_text('shop.example') == 'No cookie window any more'
    assert len(new.manager.store.list_proxies()) == 1
    assert len(ConfigFiles(new.ai).catalog.list_extensions()) == 1


async def test_later_notes_of_this_computer_stay(old: GuiState, new: GuiState):
    """Заметки о сайте, записанные здесь позже, файл не заменяет старыми."""
    content = await export(old)
    new.ai.sites.save(host='shop.example', text='Fresh')
    new.ai.sites.notes_by_host['shop.example'].updated_at = utc_now() + timedelta(minutes=1)
    await move(content, new)
    assert new.ai.sites.find_text('shop.example') == 'Fresh'


async def test_ai_of_another_app_stays(tmp_path: Path):
    """Два приложения с одной папкой подключили по нейросети, одно свою удалило: чужая остаётся."""
    first, second = make_app(tmp_path / 'data'), make_app(tmp_path / 'data')
    first.ai.save_source(AiSource(source_id='s1', name='Mine', url='https://my.example/v1'))
    second.ai.save_source(AiSource(source_id='s2', name='OpenRouter', url='https://ai.example/v1'))
    first.ai.delete_source('s1')
    [source] = make_app(tmp_path / 'data').manager.store.settings.ai_sources
    assert source.name == 'OpenRouter'


async def test_used_lines_do_not_come_back(old: GuiState, new: GuiState):
    """Почту, с которой здесь уже прошёл прогон, повторный импорт в список не возвращает."""
    content = await export(old)
    await move(content, new)
    new.ai._save_run(make_run(task_id='0000000a', line_by_list={'emails': 'ann@mail.example'}))
    new.ai.lists.save(list_name='emails', lines=['bob@mail.example'])
    await move(content, new)
    assert new.ai.lists.read('emails') == ['bob@mail.example']


@pytest.mark.parametrize('keeps_plans', [True, False])
async def test_schedule_only_when_asked(old: GuiState, new: GuiState, keeps_plans: bool):
    """Задача по расписанию не стартует на двух компьютерах сразу, пока человек не попросит."""
    await move(await export(old), new, keeps_plans=keeps_plans)
    [task] = new.ai.list_tasks()
    assert bool(task.plan.week_days) is keeps_plans
    assert (task.planned.next_at is not None) is keeps_plans


async def test_backup_brings_old_settings_back(old: GuiState, new: GuiState):
    """До импорта прежнее ложится в копию, и импорт копии возвращает настройки."""
    store = new.manager.store
    store.save_settings(store.settings.model_copy(update={'ai_rules': 'My rule'}))
    backup_path = await move(await export(old), new)
    assert store.settings.ai_rules == 'Never subscribe'
    assert backup_path.parent == store.data_path / 'backups'
    await move(backup_path.read_bytes(), new)
    assert store.settings.ai_rules == 'My rule'


async def test_broken_extension_and_list_are_named(old: GuiState):
    """Что не прочиталось, названо человеку, остальное в файле есть."""
    files = ConfigFiles(old.ai)
    [extension] = files.catalog.list_extensions()
    (extension.path / 'manifest.json').write_text('{', encoding='utf-8')
    (old.ai.lists.folder / 'old.txt').write_bytes(b'\xff\xfe\xfd')
    exported = await files.export()
    assert any('old' in problem for problem in exported.problems)
    assert files.parse(exported.text.encode()).tasks


def change_file(content: bytes, **changes) -> bytes:
    """Файл с другими полями."""
    return json.dumps(json.loads(content) | changes).encode()


async def test_line_that_is_no_proxy_comes_along(old: GuiState, new: GuiState):
    """Мусорная строка из списка прокси старого компьютера не мешает перенести остальное."""
    content = change_file(await export(old), proxies=[{'url': 'http://:8080'}, {'url': 'http://203.0.113.5:8080'}])
    await take(content, new)
    assert {entry.url for entry in new.manager.store.list_proxies()} >= {'http://:8080', 'http://203.0.113.5:8080'}


@pytest.mark.parametrize(('changes', 'reason'), [
    ({'kind': 'other'}, 'not a file of Settings'),
    ({'kind': 'abs-automation'}, 'one automation'),
    ({'version': '99.0.0'}, 'from version 99.0.0: update the app'),
    ({'proxies': [{'label': SECRET}]}, 'damaged'),
    ({'tasks': [{'task_id': '../../x', 'prompt': 'Hi'}]}, 'damaged'),
    ({'tasks': [{'source_by_name': {'email': SECRET}}]}, 'damaged'),
    ({'settings': {'ai_sources': SECRET}}, 'damaged'),
])
async def test_wrong_file_changes_nothing(old: GuiState, new: GuiState, changes: dict, reason: str):
    """Чужой, новый или битый файл назван словами до любых изменений, паролей в ответе нет."""
    content = change_file(await export(old), **changes)
    with pytest.raises(ConfigFormatError, match=reason) as caught:
        ConfigFiles(new.ai).parse(content)
    assert SECRET not in str(caught.value)
    assert caught.value.__cause__ is None
    assert not new.ai.list_tasks()


async def test_file_saved_again_in_notepad(old: GuiState, new: GuiState):
    """Из файла убрали лишний прокси в старом Блокноте, а он ставит в начало метку UTF-8: файл принят."""
    content = codecs.BOM_UTF8 + change_file(await export(old), proxies=[])
    assert ConfigFiles(new.ai).parse(content).proxies == []


async def test_gone_setting_of_old_file(old: GuiState, new: GuiState):
    """Файл прежней версии с настройкой, которой больше нет: остальные настройки приезжают."""
    settings = json.loads(await export(old))['settings'] | {'stops_pages_on_new_ip': True}
    await move(change_file(await export(old), settings=settings), new)
    assert new.manager.store.settings.ai_rules == 'Never subscribe'


async def test_file_under_password(old: GuiState, new: GuiState, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """В файле не видно ни ключей, ни прокси, а с паролем приезжает то же, что в прежнем открытом файле."""
    quicken_keys(monkeypatch)
    path = tmp_path / 'settings.absconfig'
    content = write_config(path, (await export(old)).decode()).read_bytes()
    assert all(secret not in content for secret in (SECRET.encode(), b'sk-old', b'sim-key', b'ann@mail.example'))
    config = (await ComputerImport(new.ai).open_file(path, PASSWORD)).config
    open_config = ConfigFiles(new.ai).parse(await export(old))
    assert config.model_dump(exclude={'created_at'}) == open_config.model_dump(exclude={'created_at'})


@pytest.mark.parametrize(('password', 'size', 'error', 'reason'), [
    ('correct hors', None, WrongPasswordError, 'The password does not fit this file'),
    ('', None, WrongPasswordError, 'The password does not fit this file'),
    (PASSWORD, -1, SealedFileError, 'damaged or not whole: copy it again, or export it again'),
    (PASSWORD, 300, SealedFileError, 'damaged or not whole: copy it again, or export it again'),
])
async def test_sealed_file_does_not_open(
    old: GuiState,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    password: str,
    size: int | None,
    error: type[Exception],
    reason: str,
):
    """Пароль не тот или файл скопирован не целиком: причина и что делать."""
    quicken_keys(monkeypatch)
    path = tmp_path / 'settings.absconfig'
    write_config(path, (await export(old)).decode())
    path.write_bytes(path.read_bytes()[:size])
    with pytest.raises(error, match=reason) as caught:
        await ComputerImport(old.ai).open_file(path, password)
    assert type(caught.value) is error


@pytest.mark.parametrize('content', [b'', b'\xff\xfe', b'[]', b'name,email\r\n'])
def test_file_that_is_no_export(new: GuiState, content: bytes):
    """Любой другой файл отвечает одной понятной фразой."""
    with pytest.raises(ConfigFormatError, match='not a file of Settings'):
        ConfigFiles(new.ai).parse(content)


async def test_file_says_its_version(old: GuiState):
    """В файле есть вид и версия: по ним его узнают следующие версии."""
    head = json.loads(await export(old))
    assert (head['kind'], head['version']) == ('abs-config', antidetect.__version__)
