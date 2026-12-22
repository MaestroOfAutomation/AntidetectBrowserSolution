import json
import shutil
from pathlib import Path

import pytest

from antidetect import traffic
from antidetect.browser import ChromeSetup
from antidetect.structures import LaunchPlan, Profile, Settings, TrafficSaving
from antidetect.traffic import TrafficSaver


@pytest.fixture(autouse=True)
def shared_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Общая папка компонентов во временной папке, а не в домашней."""
    path = tmp_path / 'shared'
    monkeypatch.setattr(traffic, 'SHARED_COMPONENTS_PATH', path)

    return path / 'chrome'


def make_plan(
    browser_path: Path,
    level: TrafficSaving = TrafficSaving.CAREFUL,
    extension_paths: list[str] | None = None,
) -> LaunchPlan:
    """План запуска профиля с экономией трафика."""
    return ChromeSetup(Settings()).generate_plan(
        profile=Profile(name='Shop', save_traffic=level),
        user_data_dir=browser_path,
        proxy=None,
        browser_proxy=None,
        geo=None,
        headless=False,
        cdp=False,
        extension_paths=extension_paths or [],
    )


def add_component(root_path: Path, name: str, text: str = ''):
    """Кладёт в папку браузера скачанный компонент: 'PKIMetadata/1868'."""
    version_path = root_path / name
    version_path.mkdir(parents=True)
    (version_path / 'manifest.json').write_text('{}')
    (version_path / 'payload').write_text(text)


def list_components(root_path: Path) -> list[str]:
    """Список папок с версиями компонентов."""
    return sorted(
        path.parent.relative_to(root_path).as_posix()
        for path in root_path.rglob('manifest.json')
    )


def test_new_profile_takes_components(tmp_path: Path, shared_path: Path):
    """Компоненты, которые скачал один профиль, новый профиль получает до запуска браузера."""
    first_path, second_path = tmp_path / 'first', tmp_path / 'second'
    names = ['PKIMetadata/1868', 'Subresource Filter/Unindexed Rules/9.74.0']
    for name in names:
        add_component(first_path, name, text='rules')
    TrafficSaver(make_plan(first_path)).save_components()
    TrafficSaver(make_plan(second_path)).prepare()
    assert list_components(second_path) == names
    assert (second_path / names[0] / 'payload').read_text() == 'rules'


def test_only_components_leave_profile(tmp_path: Path, shared_path: Path):
    """Данные профиля и его расширения в общую папку не попадают."""
    browser_path = tmp_path / 'browser'
    add_component(browser_path, 'PKIMetadata/1868')
    add_component(browser_path, 'Default/Extensions/abcdef/1.0_0')
    (browser_path / 'Default' / 'Cookies').write_text('secret')
    (browser_path / 'Local State').write_text('{}')
    TrafficSaver(make_plan(browser_path, level=TrafficSaving.MAXIMUM)).write_extension()
    TrafficSaver(make_plan(browser_path)).save_components()
    assert list_components(shared_path) == ['PKIMetadata/1868']
    assert [path.name for path in shared_path.iterdir()] == ['PKIMetadata']


@pytest.mark.parametrize(
    ('shared_version', 'own_version', 'expected'),
    [
        ('11008', '9999', '11008'),
        ('9.74.0', '9.8.0', '9.74.0'),
        ('9999', '11008', '11008'),
        ('1868', '1868', '1868'),
    ],
)
def test_newest_component_wins(
    tmp_path: Path,
    shared_path: Path,
    shared_version: str,
    own_version: str,
    expected: str,
):
    """Версии сравниваются числами, а старая уходит: Chrome остаётся на той, что записал сам."""
    browser_path = tmp_path / 'browser'
    add_component(shared_path, f'CertificateRevocation/{shared_version}')
    add_component(browser_path, f'CertificateRevocation/{own_version}')
    saver = TrafficSaver(make_plan(browser_path))
    saver.prepare()
    assert list_components(browser_path) == [f'CertificateRevocation/{expected}']
    saver.save_components()
    assert list_components(shared_path) == [f'CertificateRevocation/{expected}']


def test_broken_copy_does_not_stop_start(
    tmp_path: Path,
    shared_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Не скопированный компонент не мешает запуску и не оставляет половину папки."""
    add_component(shared_path, 'PKIMetadata/1868')
    browser_path = tmp_path / 'browser'

    def copy_half(source: Path, target: Path):
        """Обрывает копию, как при удалении старой версии другим профилем."""
        target.mkdir(parents=True)
        (target / 'payload').write_text('half')
        raise shutil.Error('no such file')

    monkeypatch.setattr(traffic.shutil, 'copytree', copy_half)
    TrafficSaver(make_plan(browser_path)).prepare()
    assert list((browser_path / 'PKIMetadata').iterdir()) == []


def test_closed_shared_folder_does_not_stop_close(tmp_path: Path, shared_path: Path):
    """В общую папку не записать (тут на её месте файл): закрытие браузера идёт дальше."""
    add_component(tmp_path / 'browser', 'PKIMetadata/1868')
    shared_path.parent.write_text('', encoding='utf-8')
    TrafficSaver(make_plan(tmp_path / 'browser')).save_components()


def test_nothing_shared_when_off(tmp_path: Path, shared_path: Path):
    """Выключенный режим не трогает ни профиль, ни общую папку."""
    browser_path = tmp_path / 'browser'
    add_component(shared_path, 'PKIMetadata/1868')
    add_component(browser_path, 'SafetyTips/3092')
    saver = TrafficSaver(make_plan(browser_path, level=TrafficSaving.OFF))
    saver.prepare()
    saver.save_components()
    assert list_components(browser_path) == ['SafetyTips/3092']
    assert list_components(shared_path) == ['PKIMetadata/1868']


def test_extension_cuts_all_but_bot_checks(tmp_path: Path):
    """Расширение режет картинки, шрифты и видео, но не капчи: их правила сильнее, номера не повторяются."""
    saver = TrafficSaver(make_plan(tmp_path, level=TrafficSaving.MAXIMUM))
    saver.prepare()
    manifest = json.loads((saver.extension_path / 'manifest.json').read_text(encoding='utf-8'))
    assert manifest['permissions'] == ['declarativeNetRequest']
    rules = json.loads((saver.extension_path / 'rules.json').read_text(encoding='utf-8'))
    block_rule = rules[0]
    assert block_rule['action'] == {'type': 'block'}
    assert block_rule['condition'] == {'resourceTypes': ['image', 'font', 'media']}
    assert len({rule['id'] for rule in rules}) == len(rules)
    allow_rules = rules[1:]
    assert all(rule['priority'] > block_rule['priority'] for rule in allow_rules)
    allowed_parts = {rule['condition']['urlFilter'] for rule in allow_rules}
    assert {'captcha', 'arkoselabs', 'challenges.cloudflare.com'} <= allowed_parts


@pytest.mark.parametrize(
    ('level', 'extension_paths', 'expected'),
    [
        (TrafficSaving.MAXIMUM, [], True),
        (TrafficSaving.MAXIMUM, ['/ext/a'], False),
        (TrafficSaving.CAREFUL, [], False),
        (TrafficSaving.OFF, [], False),
    ],
)
def test_extension_through_driver(
    tmp_path: Path,
    level: TrafficSaving,
    extension_paths: list[str],
    expected: bool,
):
    """Рядом с распакованными расширениями юзера наше грузят ключи Chrome, а не команда драйвера."""
    plan = make_plan(tmp_path, level=level, extension_paths=extension_paths)
    assert TrafficSaver(plan).is_load_needed is expected
