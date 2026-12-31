import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from antidetect.ai.run_files import RunFiles
from antidetect.ai.structures import AiRun, EntryKind, RunEntry, RunStatus
from antidetect.ai.value_book import ValueBook
from antidetect.downloads import SiteDownloads
from tests.conftest import wait_until
from tests.download_tools import FileBrowser, make_tab


@pytest.fixture
def browser(tmp_path: Path) -> FileBrowser:
    """Браузер, который кладёт файлы в tmp_path/Downloads."""
    return FileBrowser(tmp_path / 'Downloads')


@pytest.fixture
async def files(browser: FileBrowser, tmp_path: Path) -> RunFiles:
    """Файлы прогона, у которого одна своя вкладка."""
    files = RunFiles(
        run=AiRun(task_id='t', profile_id='p', profile_name='ann', model='m'),
        reader=SimpleNamespace(own_pages=[make_tab('own')], book=ValueBook({'password': 'Kq7-violet'})),
        downloads=SiteDownloads(browser),
        folder=tmp_path / 'files',
        on_change=Mock(),
    )
    files.check_interval_s = 0.01
    await files.attach()

    return files


def list_texts(files: RunFiles) -> list[str]:
    """Строки прогона, которые видят человек и модель."""
    return [entry.text for entry in files.run.entries]


async def test_downloaded_file_stays_with_run(files: RunFiles, browser: FileBrowser):
    """Файл лежит в папке прогона, имя есть в результате и в строке, которую видит модель. Файлы человека не берутся."""
    guid = browser.begin('report.pdf')
    await wait_until(lambda: list_texts(files), 'о файле ничего не сказано')
    assert list_texts(files) == ['The file report.pdf is on its way']
    browser.give('private.pdf', frame_id='person')
    browser.give('Kq7-violet.txt')
    browser.finish(guid)
    await files.wait()
    assert sorted(files.run.files) == ['Kq7-violet.txt', 'report.pdf']
    assert list_texts(files) == ['The file report.pdf is downloaded', 'The file {password}.txt is downloaded']
    assert sorted(path.name for path in files.folder.iterdir()) == ['Kq7-violet.txt', 'report.pdf']


async def test_question_stays_last_line(files: RunFiles, browser: FileBrowser):
    """Сайт начал отдавать файл, пока прогон ждёт человека: вопрос с кнопками остаётся последним."""
    files.run.entries.append(RunEntry(kind=EntryKind.QUESTION, text='Which colour?', answers=('Green', 'Blue')))
    files.run.status = RunStatus.ASKING
    browser.give('report.pdf')
    await files.wait()
    assert list_texts(files) == ['The file report.pdf is downloaded', 'Which colour?']


async def test_same_names_do_not_overwrite(files: RunFiles, browser: FileBrowser):
    """Десять файлов с одним именем разом: ни один не пропал, в другом регистре имя тоже занято."""
    for name in ['report.pdf'] * 9 + ['Report.pdf']:
        browser.give(name)
    await files.wait()
    names = ['report.pdf', *(f'report ({number}).pdf' for number in range(2, 10)), 'Report (10).pdf']
    assert sorted(files.run.files) == sorted(names)
    assert len(list(files.folder.iterdir())) == 10


async def test_file_after_end_of_run(files: RunFiles, browser: FileBrowser):
    """Прогон уже сказал, чем кончился: последней строкой остаётся его итог, а не поздний файл."""
    files.run.status = RunStatus.DONE
    browser.give('late.pdf')
    await files.wait()
    assert (files.run.entries, files.folder.exists()) == ([], False)


async def test_result_stays_last_line(files: RunFiles, browser: FileBrowser):
    """Сайт начал отдавать файл перед самым концом прогона: файл дождались, последней строкой остался итог."""
    browser.give('report.pdf')
    files.run.entries.append(RunEntry(kind=EntryKind.RESULT, text='Saved the report'))
    files.run.status = RunStatus.DONE
    await files.wait()
    assert list_texts(files) == ['The file report.pdf is downloaded', 'Saved the report']


async def test_program_is_not_awaited(files: RunFiles, browser: FileBrowser):
    """Браузер держит setup.exe до ответа человека: прогон не ждёт его в конце, а сохранённый вовремя файл берёт."""
    guid = browser.begin('setup.exe')
    [download] = files.download_by_taking.values()
    download.hold_s = 0.01
    browser.tell(guid, received=9, total=9)
    async with asyncio.timeout(1.0):
        await files.wait()
    assert list_texts(files) == [
        'The file setup.exe is not downloaded: the browser asks a person whether to keep it, as it does with programs',
    ]
    browser.finish(guid)
    await files.wait()
    assert (list_texts(files), files.run.files) == (['The file setup.exe is downloaded'], ['setup.exe'])


@pytest.mark.parametrize(('raw_name', 'name'), [
    ('../../.zshrc', 'zshrc'),
    ('..\\..\\Startup\\run.bat', 'run.bat'),
    ('/etc/passwd', 'passwd'),
    ('', 'download'),
    ('..', 'download'),
    ('a:b?.pdf ', 'a_b_.pdf'),
    ('nul.txt', '_nul.txt'),
    ('COM1', '_COM1'),
    ('contract.pdf', 'contract.pdf'),
    (f'{"я" * 300}.pdf', f'{"я" * 60}.pdf'),
    ('счёт\n№5.pdf', 'счёт_№5.pdf'),
])
def test_name_stays_in_folder_of_run(files: RunFiles, raw_name: str, name: str):
    """Имя выбирает сайт: из папки оно не выходит и годится для любой системы."""
    assert files._choose_name(raw_name) == name


async def test_file_that_did_not_come(files: RunFiles, browser: FileBrowser):
    """Скачивание сорвалось, файл пуст или не кончился к остановке: модель и человек видят это, в результате файла нет."""
    browser.tell(browser.begin('broken.pdf'), state='canceled')
    browser.finish(browser.begin('empty.csv'), text='', size=8)
    browser.begin('endless.iso')
    files.max_wait_s = 0.1
    await files.wait()
    takings = list(files.download_by_taking)
    files.detach()
    await asyncio.wait(takings)
    assert (files.run.files, list(files.folder.iterdir())) == ([], [])
    assert list_texts(files) == [
        'The file broken.pdf is not downloaded: the browser has stopped it',
        'The file empty.csv is not downloaded: only 0 of its 8 bytes are on the disk',
        'The file endless.iso is not downloaded, the run has ended',
    ]
    browser.begin('late.pdf')
    assert not files.download_by_taking
