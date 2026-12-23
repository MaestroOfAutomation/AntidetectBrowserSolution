import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from patchright.async_api import Error as PlaywrightError

from antidetect.ai.run_files import RunFiles
from antidetect.ai.structures import AiRun, EntryKind, RunEntry, RunStatus
from antidetect.ai.value_book import ValueBook


class StubDownload:
    """Файл, который отдаёт сайт: приходит сразу, через столько секунд или с ошибкой."""

    def __init__(self, name: str, page: str = 'own', error: str = '', delay_s: float = 0.0):
        self.suggested_filename = name
        self.page = page
        self.error = error
        self.delay_s = delay_s

    async def save_as(self, path: Path):
        """Кладёт файл, как драйвер: папку он создаёт сам."""
        await asyncio.sleep(self.delay_s)
        if self.error:
            raise PlaywrightError(self.error)
        path.parent.mkdir(exist_ok=True)
        path.write_text(self.suggested_filename, encoding='utf-8')


@pytest.fixture
def files(tmp_path: Path) -> RunFiles:
    """Файлы прогона, у которого одна своя вкладка."""
    run = AiRun(task_id='t', profile_id='p', profile_name='ann', model='m')
    reader = SimpleNamespace(own_pages=['own'], book=ValueBook({'password': 'Kq7-violet'}), context=Mock())

    return RunFiles(run=run, reader=reader, folder=tmp_path / 'files', on_change=Mock())


async def test_downloaded_file_stays_with_run(files: RunFiles):
    """Файл лежит в папке прогона, имя есть в результате и в строке, которую видит модель. Файлы человека не берутся."""
    files._receive(StubDownload('report.pdf'))
    assert files.run.entries[-1].text == 'The file report.pdf is on its way'
    files._receive(StubDownload('private.pdf', page='of the person'))
    files._receive(StubDownload('Kq7-violet.txt'))
    await files.wait()
    assert files.run.files == ['report.pdf', 'Kq7-violet.txt']
    assert [entry.text for entry in files.run.entries] == [
        'The file report.pdf is downloaded',
        'The file {password}.txt is downloaded',
    ]
    assert sorted(path.name for path in files.folder.iterdir()) == ['Kq7-violet.txt', 'report.pdf']


async def test_question_stays_last_line(files: RunFiles):
    """Сайт начал отдавать файл, пока прогон ждёт человека: вопрос с кнопками остаётся последним."""
    files.run.entries.append(RunEntry(kind=EntryKind.QUESTION, text='Which colour?', answers=('Green', 'Blue')))
    files.run.status = RunStatus.ASKING
    files._receive(StubDownload('report.pdf'))
    await files.wait()
    assert [entry.text for entry in files.run.entries] == ['The file report.pdf is downloaded', 'Which colour?']


async def test_same_names_do_not_overwrite(files: RunFiles):
    """Десять файлов с одним именем разом: ни один не пропал, в другом регистре имя тоже занято."""
    for name in ['report.pdf'] * 9 + ['Report.pdf']:
        files._receive(StubDownload(name))
    await files.wait()
    assert files.run.files == ['report.pdf', *(f'report ({number}).pdf' for number in range(2, 10)), 'Report (10).pdf']
    assert len(list(files.folder.iterdir())) == 10


async def test_file_after_end_of_run(files: RunFiles):
    """Прогон уже сказал, чем кончился: последней строкой остаётся его итог, а не поздний файл."""
    files.run.status = RunStatus.DONE
    files._receive(StubDownload('late.pdf'))
    assert (files.run.entries, files.savings) == ([], set())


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


async def test_file_that_did_not_come(files: RunFiles):
    """Скачивание сорвалось или не кончилось к остановке: модель и человек видят это, в результате файла нет."""
    files._receive(StubDownload('broken.pdf', error='canceled\nCall log:'))
    files._receive(StubDownload('endless.iso', delay_s=60.0))
    files.max_wait_s = 0.02
    await files.wait()
    files.detach()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert files.run.files == []
    assert [entry.text for entry in files.run.entries] == [
        'The file broken.pdf is not downloaded: canceled',
        'The file endless.iso is not downloaded, the run has ended',
    ]
