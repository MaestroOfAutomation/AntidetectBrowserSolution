"""Файлы между компьютером и сайтами: из каких папок сайт получает файл, что закрыто всегда и куда ложится скачанное."""
import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from patchright.async_api import Error as PlaywrightError

from antidetect.ai.actions import ActionRunner
from antidetect.ai.page_desk import StepRunner
from antidetect.ai.site_files import SiteFiles, StepError
from antidetect.ai.structures import AgentAction
from antidetect.ai.value_book import ValueBook
from antidetect.manager import ProfileManager
from antidetect.store import Store
from antidetect.structures import Profile


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Домашняя папка с чужими файлами, данные приложения лежат в папке проекта, как в копии с GitHub."""
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    for name in (
        '.ssh/id_rsa',
        'Downloads/passport.pdf',
        'Pictures/me.png',
        'Pictures/.trash/old.png',
        'shop/photo.png',
        'shop/img/photo.png',
        'shop/.env',
        'shop/.git/config',
        'shop/data/proxies.json',
        'shop/data/profiles/p1/Cookies',
        'shop/data/files/photo.png',
        'shop/data/profiles/p1/files/report.csv',
        'shop/data/profiles/p1/files/.key',
        'shop/data/profiles/p2/files/report.csv',
        'shop/data/files/.key',
    ):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('x', encoding='utf-8')

    return tmp_path


@pytest.fixture
def files(home: Path) -> SiteFiles:
    """Агент запущен в папке shop."""
    files = SiteFiles(store=Store(home / 'shop' / 'data'), profile=Profile(profile_id='p1', name='shop-1'))
    files.client_path = home / 'shop'

    return files


@pytest.mark.parametrize(('place', 'is_open'), [
    ('shop/photo.png', True),
    ('shop/img/photo.png', True),
    ('shop/img/../photo.png', True),
    ('shop/data/files/photo.png', True),
    ('shop/data/profiles/p1/files/report.csv', True),
    ('shop/data/profiles/p1/files/.key', False),
    ('shop/data/profiles/p2/files/report.csv', False),
    ('shop/data/proxies.json', False),
    ('shop/data/profiles/p1/Cookies', False),
    ('shop/data/files/../proxies.json', False),
    ('shop/data/files/.key', False),
    ('shop/.env', False),
    ('shop/.git/config', False),
    ('shop/../Pictures/me.png', False),
    ('Downloads/passport.pdf', False),
    ('.ssh/id_rsa', False),
    ('shop/none.png', False),
    ('shop', False),
])
def test_site_gets_only_open_files(files: SiteFiles, home: Path, place: str, is_open: bool):
    """Открыты папка запуска агента и папка приложения для файлов. Ключи, пароли прокси и «Загрузки» человека закрыты."""
    path = home / place
    if is_open:
        assert files.find_file(str(path)) == path.resolve()
        return

    with pytest.raises(StepError) as caught:
        files.find_file(str(path))
    assert caught.value.code == 'file_closed'
    # Отказ не выдаёт, есть ли такой файл, и говорит, что может сделать человек.
    assert 'is not there or not open to sites' in str(caught.value)
    assert 'Settings, AI agents' in str(caught.value)


def test_name_is_looked_up_beside_agent(files: SiteFiles, home: Path):
    """Агент называет файл так, как видит его у себя: по имени в папке запуска, а без неё в папке приложения."""
    assert files.find_file(' img/photo.png ') == (home / 'shop/img/photo.png').resolve()
    files.client_path = None
    assert files.find_file('photo.png') == (home / 'shop/data/files/photo.png').resolve()
    with pytest.raises(StepError):
        files.find_file(str(home / 'shop/photo.png'))


def test_person_adds_folder(files: SiteFiles, home: Path):
    """Человек открыл «Картинки» и по ошибке .ssh и папку данных: первое работает, второе закрыто и так."""
    path = home / 'Pictures' / 'me.png'
    with pytest.raises(StepError):
        files.find_file(str(path))
    folders = [str(home / name) for name in ('Pictures', '.ssh', 'shop/data', 'gone')]
    files.store.update_settings({'agent_folders': folders})
    assert files.find_file(str(path)) == path.resolve()
    for name in ('.ssh/id_rsa', 'shop/data/proxies.json', 'Pictures/.trash/old.png'):
        with pytest.raises(StepError):
            files.find_file(str(home / name))


@pytest.mark.parametrize('place', ['.', '..', '/', 'gone'])
def test_whole_home_is_not_opened(files: SiteFiles, home: Path, place: str):
    """Claude Desktop запускает серверы в корне диска, Cursor в домашней папке: это не папка с работой, она не открывается."""
    files.client_path = home / place
    for name in ('Pictures/me.png', 'Downloads/passport.pdf'):
        with pytest.raises(StepError):
            files.find_file(str(home / name))


@pytest.mark.skipif(sys.platform == 'win32', reason='Windows needs rights for a link')
@pytest.mark.parametrize('target', ['.ssh/id_rsa', 'shop/data/proxies.json', 'Downloads/passport.pdf'])
def test_link_leads_nowhere(files: SiteFiles, home: Path, target: str):
    """Ссылка в открытой папке не открывает того, на что она ведёт: ни файл, ни папка."""
    (home / 'shop' / 'link.png').symlink_to(home / target)
    (home / 'shop' / 'folder').symlink_to((home / target).parent)
    for path in (home / 'shop' / 'link.png', home / 'shop' / 'folder' / Path(target).name):
        with pytest.raises(StepError):
            files.find_file(str(path))


def test_letter_case_opens_nothing(files: SiteFiles, home: Path):
    """macOS и Windows не различают регистр: «DATA/Proxies.json» остаётся файлом приложения."""
    if not (home / 'SHOP').exists():
        pytest.skip('This disk tells the case of letters')
    with pytest.raises(StepError):
        files.find_file(str(home / 'SHOP' / 'DATA' / 'Proxies.json'))
    assert files.find_file(str(home / 'SHOP' / 'photo.png')).is_file()


@pytest.mark.skipif(sys.platform not in ('darwin', 'win32'), reason='Linux hides only names with a dot')
def test_hidden_by_system_is_closed(files: SiteFiles, home: Path):
    """Папку вроде ~/Library и AppData прячет сама система: внутри открытой папки она закрыта."""
    folder = home / 'shop' / 'img'
    if sys.platform == 'darwin':
        os.chflags(folder, stat.UF_HIDDEN)
    else:
        os.system(f'attrib +h "{folder}"')
    with pytest.raises(StepError):
        files.find_file(str(folder / 'photo.png'))


@pytest.mark.skipif(sys.platform != 'win32', reason='Only Windows logs in to a share by itself')
@pytest.mark.parametrize('text', [r'\\evil.example\share\photo.png', '//evil.example/share/photo.png'])
def test_share_is_not_touched(files: SiteFiles, monkeypatch: pytest.MonkeyPatch, text: str):
    """Чужая сетевая папка: Windows отдала бы ей хеш пароля уже за вопрос, есть ли там файл."""
    monkeypatch.setattr(Path, 'resolve', lambda *_, **__: pytest.fail('The share was asked'))
    files.client_path = None
    with pytest.raises(StepError):
        files.find_file(text)


async def test_step_gives_only_open_file(files: SiteFiles, home: Path, monkeypatch: pytest.MonkeyPatch):
    """Страница просит приложить proxies.json: шаг отказывает, до кнопки сайта дело не доходит."""
    upload = AsyncMock()
    monkeypatch.setattr(ActionRunner, '_upload', upload)
    runner = StepRunner(reader=SimpleNamespace(book=ValueBook({})), app_port=8188, files=files)
    with pytest.raises(StepError):
        await runner._upload(page=None, action=AgentAction(do='upload', on=1, text='data/proxies.json'), view=None)
    assert not upload.await_count
    await runner._upload(page=None, action=AgentAction(do='upload', on=1, text='photo.png'), view=None)
    # Проверка AI automation «этот файл назван в задаче» видит полный путь.
    path = str((home / 'shop' / 'photo.png').resolve())
    assert upload.await_args.kwargs['action'].text == path
    assert path in runner.task_text


async def test_downloads_are_kept(files: SiteFiles, home: Path):
    """Скачанное шагом остаётся после закрытия браузера в папке профиля, имена не затирают друг друга и не выходят из неё."""

    async def save(path: Path):
        path.write_text('new', encoding='utf-8')

    for name in ('report.csv', '../../report.csv', '.bashrc'):
        files.receive(SimpleNamespace(suggested_filename=name, save_as=save))
    folder = home / 'shop' / 'data' / 'profiles' / 'p1' / 'files'
    assert await files.take_new() == [str(folder / name) for name in ('report (2).csv', 'report (3).csv', 'bashrc')]
    assert await files.take_new() == []
    assert (folder / 'report.csv').read_text(encoding='utf-8') == 'x'
    failing = AsyncMock(side_effect=PlaywrightError('canceled'))
    files.receive(SimpleNamespace(suggested_filename='gone.csv', save_as=failing))
    assert await files.take_new() == []


@pytest.mark.parametrize('is_throwaway', [False, True])
async def test_downloads_leave_with_profile(tmp_path: Path, is_throwaway: bool):
    """Скачанное уходит вместе с профилем: у одноразового сразу, у обычного лежит в корзине и возвращается из неё."""
    manager = ProfileManager(tmp_path)
    profile = Profile(name='shop-1', throwaway=is_throwaway)
    manager.store.save_profile(profile)
    path = SiteFiles(store=manager.store, profile=profile).download_path / 'report.csv'
    path.parent.mkdir(parents=True)
    path.write_text('x', encoding='utf-8')
    trash_id = await manager.delete_profile(profile.profile_id)
    assert not path.exists()
    if is_throwaway:
        assert trash_id is None
        return

    await manager.restore_profile(trash_id)
    assert path.read_text(encoding='utf-8') == 'x'
    trash_id = await manager.delete_profile(profile.profile_id)
    manager.trash.delete(trash_id)
    assert not list(tmp_path.rglob('report.csv'))
