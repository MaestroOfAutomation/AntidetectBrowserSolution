import asyncio
from pathlib import Path

import pytest

from antidetect.downloads import DownloadError, SiteDownload, SiteDownloads
from tests.download_tools import FileBrowser, make_tab


@pytest.fixture
def browser(tmp_path: Path) -> FileBrowser:
    """Браузер, который кладёт файлы в tmp_path/Downloads."""
    return FileBrowser(tmp_path / 'Downloads')


@pytest.fixture
async def files(browser: FileBrowser) -> list[SiteDownload]:
    """Файлы, о которых узнал слушатель."""
    downloads: list[SiteDownload] = []
    await SiteDownloads(browser).listen(downloads.append)

    return downloads


async def test_folder_of_person_is_left_alone(browser: FileBrowser):
    """
    Правило для загрузок стоит только на пустом контексте, которого уже нет: на контексте с вкладками оно
    отняло бы «Показать в папке» и папку, которую поставил скрипт. Второй раз ничего не посылается.
    """
    downloads = SiteDownloads(browser)
    await downloads.attach()
    await downloads.attach()
    assert browser.commands == [
        ('Target.createBrowserContext', {}),
        ('Browser.setDownloadBehavior', {'behavior': 'default', 'browserContextId': 'spare', 'eventsEnabled': True}),
        ('Target.disposeBrowserContext', {'browserContextId': 'spare'}),
    ]


@pytest.mark.parametrize(('frame_id', 'is_own'), [
    ('own', True),
    ('own-inner', True),
    ('ad-inner', True),
    # Ссылка с target=_blank отдаёт файл новой вкладке, и Chrome её сразу закрывает.
    ('blank', True),
    ('blank-of-ad', True),
    ('person', False),
    ('blank-of-person', False),
    ('nowhere', False),
])
async def test_file_of_run_and_of_person(browser: FileBrowser, frame_id: str, is_own: bool):
    """Свой файл это файл вкладки, её фреймов и вкладок, которые она открыла. Файл человека из соседней вкладки чужой."""
    own = make_tab('own', None, {'frame': {'id': 'ad'}, 'childFrames': [{'frame': {'id': 'ad-inner'}}]})
    closed = make_tab('closed')
    closed.is_gone = True
    downloads = SiteDownloads(browser)
    files: list[SiteDownload] = []
    await downloads.listen(files.append)
    browser.open_target('blank', openerId='own', openerFrameId='own')
    browser.open_target('blank-of-ad', openerFrameId='ad')
    browser.open_target('ad', parentId='own')
    browser.open_target('blank-of-person', openerId='person', openerFrameId='person')
    browser.begin('report.csv', frame_id=frame_id)
    assert await downloads.is_from(download=files[0], pages=[closed, own]) is is_own


async def test_hanging_tab_owns_nothing(browser: FileBrowser, monkeypatch: pytest.MonkeyPatch):
    """Вкладка зависла и не называет свои фреймы: ответ всё равно приходит."""
    downloads = SiteDownloads(browser)
    downloads.answer_timeout_s = 0.01
    monkeypatch.setattr(downloads, '_is_from', lambda **_: asyncio.sleep(60.0))
    assert not await downloads.is_from(download=SiteDownload(guid='1', frame_id='x', name='a.csv'), pages=[])


async def test_file_is_copied(browser: FileBrowser, files: list[SiteDownload], tmp_path: Path):
    """Копия ложится в папку приложения, сам файл остаётся у человека."""
    path = browser.give('report.csv')
    await files[0].save_as(tmp_path / 'run' / 'files' / 'report.csv')
    assert (tmp_path / 'run' / 'files' / 'report.csv').read_bytes() == path.read_bytes() == b'report.csv'


@pytest.mark.parametrize(('text', 'size', 'problem'), [
    ('', 8, 'only 0 of its 8 bytes are on the disk'),
    ('a,b', 8, 'only 3 of its 8 bytes are on the disk'),
    ('', 0, None),
])
async def test_empty_file_is_not_taken_for_whole(
    browser: FileBrowser,
    files: list[SiteDownload],
    tmp_path: Path,
    text: str,
    size: int,
    problem: str | None,
):
    """Сайт отдал 8 байт, а на диске их нет: это ошибка, и пустой копии не остаётся. Пустой файл сайта остаётся пустым файлом."""
    browser.finish(browser.begin('report.csv'), text=text, size=size)
    copy_path = tmp_path / 'copy.csv'
    if problem:
        with pytest.raises(DownloadError, match=problem):
            await files[0].save_as(copy_path)
    else:
        await files[0].save_as(copy_path)
    assert copy_path.exists() is not bool(problem)


async def test_file_that_is_gone(browser: FileBrowser, files: list[SiteDownload], tmp_path: Path):
    """Скачивание сорвалось, или файл уже убрал антивирус: причина в ошибке."""
    browser.tell(browser.begin('broken.csv'), state='canceled')
    browser.give('virus.csv').unlink()
    with pytest.raises(DownloadError, match='the browser has stopped it'):
        await files[0].save_as(tmp_path / 'copy.csv')

    with pytest.raises(DownloadError, match='No such file'):
        await files[1].save_as(tmp_path / 'copy.csv')


async def test_program_waits_for_person(browser: FileBrowser, files: list[SiteDownload], tmp_path: Path):
    """Chrome на Windows держит setup.exe, пока человек не нажмёт «Сохранить»: это видно, и сохранённый файл берётся."""
    guid = browser.begin('setup.exe')
    [download] = files
    download.hold_s = 0.01
    browser.tell(guid, received=5, total=9)
    await asyncio.sleep(0.03)
    assert not download.settled.is_set()
    browser.tell(guid, received=9, total=9)
    await asyncio.wait_for(download.settled.wait(), 1.0)
    assert download.is_held
    browser.finish(guid, text='MZ')
    assert not download.is_held
    await download.save_as(tmp_path / 'setup.exe')
    assert (tmp_path / 'setup.exe').read_text(encoding='utf-8') == 'MZ'


@pytest.mark.parametrize('is_quick', [False, True])
async def test_refused_file_leaves_nothing(browser: FileBrowser, is_quick: bool):
    """Отказ от файла: идущий останавливается, а тот, что успел скачаться, удаляется. Соседний файл человека на месте."""
    downloads = SiteDownloads(browser)
    files: list[SiteDownload] = []
    await downloads.listen(files.append)
    person_path = browser.give('contract.pdf', frame_id='person')
    guid = browser.begin('ad.zip')
    if is_quick:
        browser.is_quick = True
        browser.finish(guid)
    await downloads.refuse(files[1])
    assert browser.commands[-1] == ('Browser.cancelDownload', {'guid': guid})
    assert [path.name for path in browser.folder.iterdir()] == [person_path.name]


async def test_only_files_on_way_are_stopped(browser: FileBrowser):
    """Перед закрытием браузера останавливается только то, что ещё качается, и больше о файлах никто не рассказывает."""
    downloads = SiteDownloads(browser)
    files: list[SiteDownload] = []
    await downloads.listen(files.append)
    browser.give('report.csv')
    guid = browser.begin('film.mp4')
    downloads.leave(files.append)
    await downloads.stop_all()
    await downloads.stop_all()
    assert [parameters for method, parameters in browser.commands if method == 'Browser.cancelDownload'] == [{'guid': guid}]
    assert downloads.download_by_guid == {}
    browser.begin('late.csv')
    assert len(files) == 2
