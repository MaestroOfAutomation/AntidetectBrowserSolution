"""Весь компьютер одним файлом: что уезжает, чем оно становится на новом месте и что там не тронуто."""
from pathlib import Path

import pytest

from antidetect.ai.computer_move import ComputerExport, ComputerImport
from antidetect.ai.config_files import ConfigFiles
from antidetect.ai.structures import (
    AiRun,
    AiTask,
    ComputerImported,
    EntryKind,
    MovedKind,
    RentedNumber,
    RunEntry,
    RunStatus,
    StartPlan,
    ValueKind,
    ValueSource,
)
from antidetect.gui.state import GuiState
from antidetect.manager import ProfileManager
from antidetect.profile_export import ProfileExport
from antidetect.profile_import import ProfileImport
from antidetect.profile_parts import TransferError, TransferProgress
from antidetect.sealed_file import SealedFileError
from antidetect.structures import AiSource, Profile, ProxyEntry, SiteLogin
from tests.cookie_browser import fake_launches
from tests.transfer_files import PASSWORD, list_files, quicken_keys, write_config, write_parts

EVERYTHING = frozenset(MovedKind)
PROXY_URL = 'socks5://ann:Kq7-secret@203.0.113.7:1080'
TASK_ID, RUN_ID, PROFILE_ID = '0000000a', '000000a1', '0000aaaa'


@pytest.fixture(autouse=True)
def quick_browser(monkeypatch: pytest.MonkeyPatch):
    """Подставной браузер и ключ из пароля за миллисекунду."""
    quicken_keys(monkeypatch)
    fake_launches(monkeypatch)


def make_run(**changes) -> AiRun:
    """Прогон задачи в профиле Shop, который закончился."""
    return AiRun(**({
        'run_id': RUN_ID,
        'task_id': TASK_ID,
        'profile_id': PROFILE_ID,
        'row_id': PROFILE_ID,
        'profile_name': 'Shop',
        'model': 'small',
        'status': RunStatus.DONE,
        'login_id_by_name': {'login': 'login-old'},
        'entries': [
            RunEntry(kind=EntryKind.PERSON, text='Read the mail'),
            RunEntry(kind=EntryKind.STEP, text='Open', picture='001.jpg'),
        ],
        'files': ['report.pdf'],
        'result_by_name': {'letters': '7'},
    } | changes))


def add_run(state: GuiState, **changes) -> AiRun:
    """Прогон на диске: снимок, разговор и скачанный файл."""
    run = make_run(**changes)
    state.ai._save_run(run)
    folder = state.ai.get_run_folder(run)
    (folder / 'files').mkdir()
    for name in ('001.jpg', 'talk.jsonl', 'files/report.pdf'):
        (folder / name).write_bytes(name.encode() * 9)

    return run


@pytest.fixture
def old(tmp_path: Path) -> GuiState:
    """Компьютер, с которого переезжают: профиль со входом, прокси, нейросеть, задача по расписанию и её результат."""
    state = GuiState(ProfileManager(tmp_path / 'old'))
    store = state.manager.store
    store.update_settings({'ai_rules': 'Never subscribe'})
    store.take_proxies([ProxyEntry(proxy_id='proxy-old', url=PROXY_URL, subscription_url='https://proxy.example/list')])
    store.save_profile(Profile(profile_id=PROFILE_ID, name='Shop', proxy_id='proxy-old'))
    state.manager.logins.save_login(SiteLogin(login_id='login-old', site='shop.example', login='ann', password='Kq7-pass'))
    state.ai.save_source(AiSource(source_id='ai-old', name='OpenRouter', url='https://ai.example/v1', key='sk-old'))
    state.ai.save_task(AiTask(
        task_id=TASK_ID,
        name='Mail',
        prompt='Read the mail of {login}',
        profile_ids=[PROFILE_ID],
        text_by_name_by_profile={PROFILE_ID: {'note': 'First'}},
        source_by_name={'login': ValueSource(kind=ValueKind.LOGIN, login_ids=['login-old'])},
        source_id='ai-old',
        notes='The mail opens slowly',
        plan=StartPlan(week_days=[0, 1]),
    ))
    state.ai.lists.save(list_name='emails', lines=['ann@mail.example'])
    add_run(state)

    return state


@pytest.fixture
def new(tmp_path: Path) -> GuiState:
    """Новый компьютер."""
    return GuiState(ProfileManager(tmp_path / 'new'))


async def export(state: GuiState, kinds: frozenset[MovedKind] = EVERYTHING) -> Path:
    """Файл для другого компьютера."""
    path = state.manager.store.data_path.parent / 'moved.absprofiles'
    exported = await ComputerExport(state.ai).export(
        kinds=kinds,
        profile_ids=[profile.profile_id for profile in state.manager.store.list_profiles()],
        path=path,
        password=PASSWORD,
        progress=TransferProgress(),
    )
    assert exported.problems == []

    return path


async def take(state: GuiState, *paths: Path, kinds: frozenset[MovedKind] = EVERYTHING) -> ComputerImported:
    """Импорт выбранных вместе файлов."""
    computer_import = ComputerImport(state.ai)

    return await computer_import.take(
        files=[await computer_import.open_file(path, PASSWORD) for path in paths],
        kinds=kinds,
        keeps_plans=False,
        progress=TransferProgress(),
    )


def make_app_again(state: GuiState) -> GuiState:
    """То же приложение после перезапуска."""
    return GuiState(ProfileManager(state.manager.store.data_path))


async def test_everything_comes_with_one_file(old: GuiState, new: GuiState):
    """Профиль, вход, прокси с подпиской, задача, список и результат с файлами на месте и после перезапуска, расписание выключено."""
    path = await export(old)
    content = path.read_bytes()
    assert all(secret not in content for secret in (b'Kq7-secret', b'Kq7-pass', b'sk-old', b'Read the mail'))
    imported = await take(new, path)
    assert (imported.login_count, imported.proxy_count, imported.run_count, imported.problems) == (1, 1, 1, [])
    new = make_app_again(new)
    store = new.manager.store
    [profile] = store.list_profiles()
    [proxy] = store.list_proxies()
    assert (profile.name, profile.proxy_id, proxy.subscription_url) == ('Shop', proxy.proxy_id, 'https://proxy.example/list')
    assert [login.password for login in new.manager.logins.list_logins()] == ['Kq7-pass']
    [task] = new.ai.list_tasks()
    assert (task.profile_ids, task.source_id, task.notes) == ([profile.profile_id], 'ai-old', 'The mail opens slowly')
    assert (task.plan.week_days, task.plan.off_days, task.planned.next_at) == ([], [0, 1], None)
    assert new.ai.lists.read('emails') == ['ann@mail.example']
    [run] = new.ai.list_runs(task.task_id)
    assert (run.profile_id, run.result_by_name) == (profile.profile_id, {'letters': '7'})
    files, old_files = (list_files(state.ai.get_run_folder(run)) for state in (new, old))
    assert files.keys() == {'run.json', '001.jpg', 'talk.jsonl', 'files/report.pdf'}
    assert all(files[name] == old_files[name] for name in files.keys() - {'run.json'})
    assert store.settings.ai_rules == 'Never subscribe'


async def test_taken_ids_lead_to_new_copies(old: GuiState, new: GuiState):
    """Профиль, вход и задача с этими id здесь другие: своё не тронуто, приехавшая задача и результат смотрят на приехавшее."""
    new.manager.store.save_profile(Profile(profile_id=PROFILE_ID, name='Shop', notes='Mine'))
    new.manager.logins.save_login(SiteLogin(login_id='login-new', site='shop.example', login='ann'))
    new.ai.save_task(AiTask(task_id=TASK_ID, name='Mail', prompt='My own text', profile_ids=[PROFILE_ID]))
    imported = await take(new, await export(old))
    [profile] = imported.profiles
    [task] = imported.tasks
    assert (profile.name, profile.taken_name, task.name) == ('Shop 2', 'Shop', 'Mail 2')
    assert task.profile_ids == [profile.profile_id] == list(task.text_by_name_by_profile)
    assert task.source_by_name['login'].login_ids == ['login-new']
    [run] = new.ai.list_runs(task.task_id)
    assert (run.profile_id, run.row_id, run.login_id_by_name) == (profile.profile_id, profile.profile_id, {'login': 'login-new'})
    assert new.manager.store.get_profile(PROFILE_ID).notes == 'Mine'
    assert new.ai.task_by_id[TASK_ID].prompt == 'My own text'
    assert not new.ai.list_runs(TASK_ID)


async def test_second_file_adds_only_new_results(old: GuiState, new: GuiState):
    """На старом компьютере поработали ещё: задача та же, её опыт свежий, прежний результат не удвоился, новый приехал."""
    await take(new, await export(old))
    new.ai.task_by_id[TASK_ID].plan = StartPlan(week_days=[5])
    add_run(old, run_id='000000a2')
    task = old.ai.task_by_id[TASK_ID]
    old.ai.save_task(task.model_copy(update={'notes': 'Use the search', 'used_at': task.used_at.replace(year=2099)}))
    imported = await take(new, await export(old), kinds=EVERYTHING - {MovedKind.PROFILES})
    assert (imported.profiles, imported.tasks, imported.run_count, imported.problems) == ([], [], 1, [])
    [task] = new.ai.list_tasks()
    assert (task.notes, task.plan.week_days) == ('Use the search', [5])
    assert {run.run_id for run in new.ai.list_runs(TASK_ID)} == {RUN_ID, '000000a2'}


@pytest.mark.parametrize('place', ['export', 'import'])
@pytest.mark.parametrize(('kind', 'counts'), [
    (MovedKind.PROFILES, (1, 1, 0, 0)),
    (MovedKind.PROXIES, (0, 1, 0, 0)),
    (MovedKind.TASKS, (0, 0, 1, 1)),
    (MovedKind.SETTINGS, (0, 0, 0, 1)),
])
async def test_only_chosen_part_comes(
    old: GuiState,
    new: GuiState,
    place: str,
    kind: MovedKind,
    counts: tuple[int, int, int, int],
):
    """Выбрана одна часть, там или здесь: приезжает она. С профилем едет его прокси, с задачей её нейросеть."""
    chosen = frozenset({kind})
    path = await export(old, kinds=chosen if place == 'export' else EVERYTHING)
    await take(new, path, kinds=chosen if place == 'import' else EVERYTHING)
    store = new.manager.store
    assert (
        len(store.list_profiles()),
        len(store.list_proxies()),
        len(new.ai.list_tasks()),
        len(store.settings.ai_sources),
    ) == counts
    assert bool(store.settings.ai_rules) is (kind is MovedKind.SETTINGS)
    assert bool(new.manager.logins.list_logins()) is (kind is MovedKind.PROFILES)
    assert not new.ai.run_by_id


async def test_results_without_task_are_counted(old: GuiState, new: GuiState):
    """Результаты взяты без задачи, и здесь её нет: сказано, сколько осталось, папок не появилось."""
    imported = await take(new, await export(old), kinds=frozenset({MovedKind.RESULTS}))
    assert (imported.run_count, imported.problems) == (0, ['Results whose tasks are not on this computer are left out: 1.'])
    assert not (new.ai.folder / TASK_ID).exists()


async def test_running_task_stays(old: GuiState, new: GuiState):
    """Идущий прогон остаётся там, где идёт. Незакрытый номер 5sim здесь не трогают: его вернёт старый компьютер."""
    add_run(old, run_id='000000a2', status=RunStatus.RUNNING)
    add_run(old, run_id='000000a3', numbers=[
        RentedNumber(order_id=7, phone='+10000000', product='mail', country='any', price=1.0),
    ])
    await take(new, await export(old))
    run_by_id = new.ai.run_by_id
    assert run_by_id.keys() == {RUN_ID, '000000a3'}
    assert run_by_id['000000a3'].open_order_ids == []
    assert old.ai.run_by_id['000000a3'].open_order_ids == [7]


async def test_two_older_files_add_up(old: GuiState, new: GuiState, tmp_path: Path):
    """Файл профилей и файл настроек 6.2, выбранные вместе в любом порядке: задача нашла свой профиль под новым номером."""
    new.manager.store.save_profile(Profile(profile_id=PROFILE_ID, name='Shop'))
    profiles_path = tmp_path / 'shop.absprofiles'
    await ProfileExport(old.manager).export([PROFILE_ID], profiles_path, PASSWORD, TransferProgress())
    config_path = write_config(tmp_path / 'settings.absconfig', (await ConfigFiles(old.ai).export()).text)
    imported = await take(new, config_path, profiles_path)
    [profile] = imported.profiles
    [task] = imported.tasks
    assert task.profile_ids == [profile.profile_id] != [PROFILE_ID]
    [proxy] = new.manager.store.list_proxies()
    assert proxy.subscription_url


@pytest.mark.parametrize('size', [-1, -300])
async def test_cut_file_changes_nothing(old: GuiState, new: GuiState, size: int):
    """Файл скопирован не целиком: причина, и на новом компьютере ни строчки."""
    path = await export(old)
    path.write_bytes(path.read_bytes()[:size])
    before = list_files(new.manager.store.data_path)
    with pytest.raises(SealedFileError, match='damaged or not whole'):
        await take(new, path)
    assert list_files(new.manager.store.data_path) == before


@pytest.mark.parametrize('changes', [
    {'task_id': '../0000'},
    {'run_id': '../../profiles'},
    {'files': ['../../../settings.json']},
    {'entries': [RunEntry(kind=EntryKind.STEP, text='Open', picture='../../../settings.json')]},
    {'entries': [RunEntry(kind=EntryKind.STEP, text='Open', close_up='files/../../x')]},
])
async def test_names_do_not_lead_out(new: GuiState, tmp_path: Path, changes: dict):
    """Подделанный прогон с путём вместо имени остаётся за дверью: окно открывает снимки и файлы по этим именам."""
    new.ai.save_task(AiTask(task_id=TASK_ID, prompt='Read the mail'))
    run = make_run(**changes)
    path = write_parts(tmp_path / 'file', [
        ('contents', b'{"titles": []}', ''),
        ('run', run.model_dump_json().encode(), ''),
    ])
    imported = await take(new, path)
    assert (imported.run_count, len(imported.problems)) == (0, 1)
    assert not new.ai.run_by_id


@pytest.mark.parametrize('name', ['../run.json', 'files/../../x', 'a/b/c', 'con', ''])
async def test_wrong_file_name_is_damage(new: GuiState, tmp_path: Path, name: str):
    """Файл прогона с путём наружу: весь файл испорчен, на диск ничего не легло."""
    path = write_parts(tmp_path / 'file', [
        ('contents', b'{"titles": []}', ''),
        ('run', make_run().model_dump_json().encode(), ''),
        ('run_file', b'x', name),
    ])
    with pytest.raises(SealedFileError, match='damaged'):
        await take(new, path)


@pytest.mark.parametrize('kinds', [
    ['contents', 'run_file'], ['contents', 'run', 'profile'], ['contents', 'run', 'config'], ['contents', 'contents'],
])
async def test_wrong_order_is_damage(new: GuiState, tmp_path: Path, kinds: list[str]):
    """Записи стоят не по порядку: такого файла приложение не писало."""
    path = write_parts(tmp_path / 'file', [(kind, b'{"titles": []}', 'x') for kind in kinds])
    with pytest.raises(SealedFileError, match='damaged'):
        await take(new, path)


async def test_stopped_import_goes_on_later(old: GuiState, new: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Остановили на файлах результата: половины результата нет, повтор привозит его целиком."""
    path = await export(old)
    progress = TransferProgress()
    computer_import = ComputerImport(new.ai)
    opened = await computer_import.open_file(path, PASSWORD)
    copy_to = 'antidetect.profile_parts.PartReader.copy_to'
    with monkeypatch.context() as patch:
        patch.setattr(copy_to, lambda *_, **__: setattr(progress, 'is_stopped', True))
        with pytest.raises(TransferError, match='Stopped'):
            await computer_import.take(
                files=[opened], kinds=EVERYTHING - {MovedKind.PROFILES}, keeps_plans=False, progress=progress,
            )
    assert not new.ai.run_by_id
    imported = await take(new, path, kinds=EVERYTHING - {MovedKind.PROFILES})
    assert imported.run_count == 1
    assert (new.ai.get_run_folder(make_run()) / 'files' / 'report.pdf').is_file()


async def test_command_line_names_window(old: GuiState, new: GuiState):
    """Импорт профилей из командной строки не берёт часть такого файла молча: сказано, где его открыть."""
    path = await export(old)
    with pytest.raises(SealedFileError, match='settings of a computer: import it in Settings'):
        await ProfileImport(new.manager).take(path=path, password=PASSWORD, progress=TransferProgress())


async def test_open_profile_is_named(old: GuiState, monkeypatch: pytest.MonkeyPatch):
    """Профиль открыли перед самым экспортом: причина по имени, половины файла нет."""
    monkeypatch.setattr(old.manager, 'is_open', lambda _: True)
    with pytest.raises(RuntimeError, match='Shop is open'):
        await export(old)
    assert not list(old.manager.store.data_path.parent.glob('moved*'))
