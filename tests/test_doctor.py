"""antidetect doctor и antidetect fetch: что они говорят, чем кончаются и что не трогают."""
import json
from pathlib import Path

import pytest

from antidetect.abs_fetch import AbsFetcher
from antidetect.abs_install import AbsInstallError
from antidetect.browser import BrowserUnavailableError, ChromeSetup
from antidetect.cli import Cli
from antidetect.constants import ABS_VERSION
from antidetect.manager import ProfileManager
from antidetect.structures import (
    AbsBuild,
    BrowserKind,
    FindingCode,
    GeoInfo,
    ProfileCheck,
    ProfileFinding,
    SeenDevice,
)

GEO = GeoInfo(ip='198.51.100.7', country_code='PT', city='Lisbon', timezone='Europe/Lisbon', latitude=38.7, longitude=-9.1)
SEEN = SeenDevice(
    gpu_renderer='ANGLE (Intel)',
    hardware_concurrency=8,
    device_memory=16,
    screen_width=1920,
    screen_height=1080,
    timezone='Europe/Lisbon',
    languages=['pt-PT', 'pt'],
    webrtc_ips=[],
)


def make_finding(code: FindingCode) -> ProfileFinding:
    """Находка проверки профиля с короткими словами."""
    return ProfileFinding(code=code, title=f'Title of {code.value}', text='Text.', advice='Advice.')


@pytest.fixture
def browser_version(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """ABS этого компьютера: версию можно подменить."""
    state = {'version': ABS_VERSION}
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda _, browser: None)
    monkeypatch.setattr(ChromeSetup, 'find_abs_path', lambda _: '/opt/abs/chrome')
    monkeypatch.setattr(ChromeSetup, 'find_browser_version', lambda _, browser: state['version'])

    return state


@pytest.fixture
def checks(monkeypatch: pytest.MonkeyPatch, browser_version: dict[str, str]) -> list[object]:
    """Ответы проверки профиля: находки или ошибка запуска."""
    answers: list[object] = []

    async def check_profile(manager: ProfileManager, profile_id: str) -> ProfileCheck:
        profile = manager.store.get_profile(profile_id)
        assert profile.browser is BrowserKind.ABS
        if answers and isinstance(answers[0], Exception):
            raise answers[0]

        return ProfileCheck(
            profile_id=profile_id,
            findings=answers,
            seen=SEEN,
            geo=GEO if profile.proxy_id else None,
            is_exit_checked=bool(profile.proxy_id),
        )

    monkeypatch.setattr(ProfileManager, 'check_profile', check_profile)

    return answers


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Папка данных, которой ещё нет."""
    monkeypatch.setenv('ANTIDETECT_HOME', str(tmp_path / 'home'))

    return tmp_path / 'home'


def test_healthy_computer(checks: list[object], home: Path, capsys: pytest.CaptureFixture):
    """Всё в порядке: видно, что увидела страница и куда вышел прокси, а папки данных нет."""
    checks.append(make_finding(FindingCode.NO_PROXY))
    Cli().run(['doctor', '--os', 'windows', '--proxy', 'socks5://user:secret@203.0.113.7:1080'])
    printed = capsys.readouterr().out
    assert 'Windows, 8 cores, 16 GB, 1920x1080, Europe/Lisbon, pt-PT, ANGLE (Intel)' in printed
    assert '198.51.100.7 PT Lisbon' in printed
    assert 'secret' not in printed
    assert 'no_proxy' not in printed
    assert not home.exists()


@pytest.mark.parametrize(('answer', 'state', 'exit_code'), [
    (make_finding(FindingCode.KEY_REFUSED), 'warning', None),
    (make_finding(FindingCode.PROXY_FAILED), 'failed', 1),
    (BrowserUnavailableError('This Linux has no libnspr4.so'), 'failed', 1),
])
def test_problem_is_named(
    checks: list[object],
    home: Path,
    capsys: pytest.CaptureFixture,
    answer: object,
    state: str,
    exit_code: int | None,
):
    """Мёртвый прокси и незапустившийся браузер кончаются кодом 1, а находка страницы остаётся предупреждением."""
    checks.append(answer)
    code = None
    try:
        Cli().run(['doctor', '--json'])

    except SystemExit as error:
        code = error.code
    facts = json.loads(capsys.readouterr().out)
    assert facts[-1]['state'] == state
    assert code == exit_code


def test_old_abs_is_named(checks: list[object], browser_version: dict[str, str], capsys: pytest.CaptureFixture):
    """Сборка старше той, под которую сделан пакет: предупреждение называет команду."""
    browser_version['version'] = '158.0.8127.108'
    Cli().run(['doctor'])
    assert 'run antidetect fetch' in capsys.readouterr().out


def test_doctor_without_abs(monkeypatch: pytest.MonkeyPatch, home: Path, capsys: pytest.CaptureFixture):
    """ABS ещё не скачана: код 1 и команда, а браузер не запускается."""
    monkeypatch.setattr('antidetect.abs_install.AbsInstallation.determine_target', lambda _: 'linux-x64')
    with pytest.raises(SystemExit) as stop:
        Cli().run(['doctor'])
    assert stop.value.code == 1
    assert 'antidetect fetch' in capsys.readouterr().out


def test_fetch_prints_only_path(monkeypatch: pytest.MonkeyPatch, home: Path, capsys: pytest.CaptureFixture):
    """В stdout только путь: `ABS=$(antidetect fetch)`. Версию можно назвать."""
    asked: list[str] = []

    async def get_build(fetcher: AbsFetcher) -> AbsBuild:
        asked.append(fetcher.version)

        return AbsBuild(version=fetcher.version, path=Path('/opt/abs'), binary_path=Path('/opt/abs/chrome'))

    monkeypatch.setattr(AbsFetcher, 'get_build', get_build)
    Cli().run(['fetch'])
    Cli().run(['fetch', '158.0.8127.108'])
    assert asked == [ABS_VERSION, '158.0.8127.108']
    assert capsys.readouterr().out.splitlines() == [str(Path('/opt/abs/chrome'))] * 2
    assert not home.exists()


@pytest.mark.parametrize('argv', [['fetch', 'newest'], ['fetch']])
def test_failed_fetch_exits_1(
    monkeypatch: pytest.MonkeyPatch,
    home: Path,
    capsys: pytest.CaptureFixture,
    argv: list[str],
):
    """Слово вместо версии и сбой загрузки: одна строка ошибки и код 1."""
    async def get_build(_: AbsFetcher) -> AbsBuild:
        raise AbsInstallError('GitHub is not reachable, check the internet')

    monkeypatch.setattr(AbsFetcher, 'get_build', get_build)
    with pytest.raises(SystemExit) as stop:
        Cli().run(argv)
    assert stop.value.code == 1
    captured = capsys.readouterr()
    assert captured.err.startswith('error: ')
    assert not captured.out
