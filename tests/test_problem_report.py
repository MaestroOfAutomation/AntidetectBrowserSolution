"""Отчёт для жалобы: что проверил doctor, без всего, что принадлежит человеку."""
import re
import tempfile
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import user_simulation

from antidetect.doctor import Doctor
from antidetect.gui.problem_report import ProblemReportDialog
from antidetect.gui.state import GuiState
from antidetect.manager import ProfileManager
from antidetect.problem_report import ProblemReport
from antidetect.structures import HealthFact, HealthState, Profile, ProxyEntry, Settings

LINK = 'vless://1f0c2d3e-link-secret@zinaida-link.example:443?security=tls#Zinaida home'
# Всё это есть в данных человека или на его компьютере.
PRIVATE_WORDS = (
    'zinaida', 'petrova', 'Квартира Зины', 'purple-elephant', 'orange-giraffe', 'link-secret', 'zina@mail.example',
    '203.0.113.7', '198.51.100.23', '2001:db8::17', 'Nicosia', 'Berlin',
)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Домашняя папка с именем человека, папки данных и временных файлов внутри неё."""
    home_path = tmp_path / 'zinaida.petrova'
    (home_path / 'temp').mkdir(parents=True)
    monkeypatch.setattr(Path, 'home', lambda: home_path)
    monkeypatch.setattr(tempfile, 'tempdir', str(home_path / 'temp'))

    return home_path


@pytest.fixture
def manager(home: Path) -> ProfileManager:
    """Приложение с профилями, прокси и логинами, которые легко узнать в чужом тексте."""
    manager = ProfileManager(home / 'purple-elephant')
    manager.store.take_proxies([
        ProxyEntry(proxy_id='x1', url='socks5://orange-giraffe:zinaida-pass@203.0.113.7:1080'),
        ProxyEntry(proxy_id='x2', url='http://gate.zinaida-proxy.example:8000'),
        ProxyEntry(proxy_id='x3', url=LINK),
    ])
    for index, name in enumerate(('Квартира Зины', 'Shop (Zinaida)', '8')):
        manager.store.save_profile(Profile(profile_id=f'p{index}', name=name, proxy_id='x1'))

    return manager


def make_report(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch, texts: list[str]) -> ProblemReport:
    """Отчёт, у которого doctor нашёл эти тексты."""

    async def examine(doctor: Doctor) -> list[HealthFact]:
        doctor.facts = [HealthFact(state=HealthState.OK, name='fact', text=text) for text in texts]

        return doctor.facts

    monkeypatch.setattr(Doctor, 'examine', examine)
    doctor = Doctor(proxy=None, fingerprint_platform=None, connector=None, settings=Settings())

    return ProblemReport(store=manager.store, doctor=doctor)


async def test_report_hides_private_words(home: Path, manager: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Ни имени, ни папок, ни профилей, ни прокси, ни IP, в какой бы текст ошибки они ни попали."""
    data_path = manager.store.data_path
    windows_path = r'C:\Users\Zinaida\AppData\Local\abs'
    report = make_report(manager, monkeypatch=monkeypatch, texts=[
        f'ABS 159.0.8154.113-6 at {home}/abs/abs.app/Contents/MacOS/abs',
        f'{data_path}: no space left, {str(data_path).upper()} too',
        f'23 GB free in {tempfile.gettempdir()}',
        str(OSError(13, 'Permission denied', str(data_path / 'profiles'))),
        f'{windows_path} is closed, {windows_path!r} and /Users/zinaida/abs and /home/petrova/abs too',
        'Квартира Зины does not start, shop (zinaida) neither',
        'Proxy socks5://orange-giraffe:***@203.0.113.7:1080 does not work: timeout',
        'Proxy http://gate.zinaida-proxy.example:8000 does not work, orange-giraffe is refused',
        f'{LINK} has no answer, zinaida-link.example:443 neither',
        'vmess://eyJhZGQiOiJ6aW5haWRhLmV4YW1wbGUifQ== has no answer',
        'zina@mail.example is signed in',
        'Exit 198.51.100.23, [2001:db8::17]:1080, 2001:db8::17: DE',
        'macOS, 8 cores, 16 GB, Asia/Nicosia, Europe/Berlin, en-US',
    ])
    text = await report.write()
    assert not [word for word in PRIVATE_WORDS if word.casefold() in text.casefold()], text
    assert 'eyJhZGQi' not in text
    assert len(text.splitlines()) == 13


@pytest.mark.parametrize('text', [
    'AntidetectBrowserSolution 6.2.0, Python 3.13.14, Darwin 27.3.0 arm64',
    'ABS 159.0.8154.113-6 at /Applications/abs.app/Contents/MacOS/abs',
    '6.2.0 answers on http://127.0.0.1:8188, http://[::1]:8188 too, 12:30:45',
    'macOS, 8 cores, 16 GB, 1920x1080, en-US, ANGLE (Apple, ANGLE Metal Renderer: Apple M4 Pro)',
])
async def test_report_keeps_what_helps(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch, text: str):
    """Версии, система, устройство и адрес самого приложения остаются: без них жалобу не разобрать."""
    report = make_report(manager, monkeypatch=monkeypatch, texts=[text])
    assert (await report.write()).endswith(f' {text}')


async def test_report_survives_unknown_error(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Проверка упала сама: в отчёте то, что она успела, и сама ошибка."""
    monkeypatch.setattr(Doctor, '_check_disk', lambda _: {}['Квартира Зины'])
    doctor = Doctor(proxy=None, fingerprint_platform=None, connector=None, settings=Settings())
    first_line, last_line = (await ProblemReport(store=manager.store, doctor=doctor).write()).splitlines()
    assert first_line.startswith('ok       package ')
    assert last_line == "failed   report         KeyError: '<profile>'"


async def test_window_shows_what_it_copies(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Человек читает тот же текст, который попадёт в буфер обмена."""
    make_report(manager, monkeypatch=monkeypatch, texts=['23 GB free', 'Квартира Зины'])
    dialog = ProblemReportDialog(state=GuiState(manager), api_port=8188, api_token=None)
    async with user_simulation(lambda: ui.button('Report', on_click=dialog.show)) as user:
        await user.open('/')
        user.find('Report').click()
        await user.should_see('23 GB free')
        [button] = [button for button in user.find(kind=ui.button).elements if 'data-copy' in button.props]
        text = button.props['data-copy']
        [label] = [label for label in user.find(kind=ui.label).elements if 'shared-text' in label.classes]
        assert label.text == text
        assert re.findall(r'<\w+>', text) == ['<profile>']
