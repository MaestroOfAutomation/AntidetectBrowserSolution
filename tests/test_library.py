import asyncio
import warnings
from collections.abc import Callable
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from antidetect.browser import ChromeSetup
from antidetect.constants import (
    DEVICE_TABLE,
    DISCRETE_GPU_PATTERN,
    HOST_DEVICE,
    PC_PARTS_TABLE,
    REROUTE_S_BY_HOST,
)
from antidetect.device import DeviceCatalog
from antidetect.history import ProfileHistory
from antidetect.launcher import BrowserSession, Launcher
from antidetect.library import (
    Antidetect,
    AsyncAntidetect,
    IdentityArgumentError,
    LaunchTarget,
    LibraryLaunch,
)
from antidetect.store import Store
from antidetect.structures import (
    BrowserKind,
    FingerprintPlatform,
    HeadlessMode,
    LaunchPlan,
    Profile,
    Settings,
    WebRtcPolicy,
)
from tests.conftest import rewrite_as_2_10
from tests.provider_proxy import ProviderProxy
from tests.test_manager import make_session


def test_saved_profile_created_and_updated_from_arguments(tmp_path: Path):
    """AsyncAntidetect(profile='work', proxy=...) создаёт профиль, кладёт прокси в пул и запоминает аргументы."""
    launch = LibraryLaunch(
        profile='work',
        proxy='1.2.3.4:8080:user:pass',
        timezone='Europe/Paris',
        webrtc='disabled',
        data_path=tmp_path,
    )
    target = launch.resolve_target()
    assert target.profile.name == 'work'
    assert target.profile.timezone == 'Europe/Paris'
    assert target.profile.webrtc is WebRtcPolicy.DISABLED
    assert target.proxy.url == 'http://user:pass@1.2.3.4:8080'
    assert target.user_data_dir == tmp_path / 'profiles' / target.profile.profile_id / 'browser'
    store = Store(tmp_path)
    store.load()
    assert store.get_profile('work').proxy_id == store.list_proxies()[0].proxy_id


def test_saved_profile_keeps_settings_without_arguments(tmp_path: Path):
    """Повторный вызов только с именем профиля берёт сохранённые прокси и настройки."""
    LibraryLaunch(profile='work', proxy='socks5://1.2.3.4:1080', language='fr-FR', data_path=tmp_path).resolve_target()
    target = LibraryLaunch(profile='work', data_path=tmp_path).resolve_target()
    assert target.proxy.url == 'socks5://1.2.3.4:1080'
    assert target.profile.language == 'fr-FR'


def test_new_profile_draws_seed_for_its_device(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Seed нового профиля подбирается уже под его ОС и устройство, а не под ОС компьютера, и только при создании."""
    drafts: list[Profile] = []

    def draw_seed(_, profile: Profile, others: list[Profile]) -> int:
        drafts.append(profile)

        return 77 + len(others)

    monkeypatch.setattr(DeviceCatalog, 'draw_seed', draw_seed)
    for _ in range(2):
        profile = LibraryLaunch(profile='work', device='windows-rtx-3060', data_path=tmp_path).resolve_target().profile
        assert profile.seed == 77
    assert [(draft.fingerprint_platform, draft.device, draft.browser) for draft in drafts] == [
        (FingerprintPlatform.WINDOWS, 'windows-rtx-3060', BrowserKind.ABS),
    ]


def test_throwaway_on_server_has_built_in_graphics(linux_server: None):
    """На сервере без видеокарты одноразовый профиль не называет себя мощной картой, а выбранный seed не меняется."""
    for _ in range(20):
        launch = LibraryLaunch(os='windows')
        profile = launch.resolve_target().profile
        launch.cleanup()
        device = DeviceCatalog().determine_device(profile=profile, platform=FingerprintPlatform.WINDOWS)
        assert not DISCRETE_GPU_PATTERN.search(device.gpu_renderer)
    launch = LibraryLaunch(os='windows', seed=3)
    assert launch.resolve_target().profile.seed == 3
    launch.cleanup()


def test_throwaway_profile_lives_in_temp_folder():
    """Без имени профиль одноразовый: папка браузера временная и удаляется после закрытия."""
    launch = LibraryLaunch(proxy='socks5://1.2.3.4:1080', browser='chromium')
    target = launch.resolve_target()
    assert target.profile.browser is BrowserKind.CHROMIUM
    assert target.user_data_dir.exists()
    launch.cleanup()
    assert not target.user_data_dir.exists()


@pytest.mark.parametrize('is_open', [False, True])
async def test_cancel_deletes_temp_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, is_open: bool):
    """
    Скрипт отменили во время загрузки страницы или работы, а потом ещё раз, пока браузер закрывается:
    временная папка с куками и кэшем всё равно удаляется. anyio так отменяет всегда.
    """
    library = AsyncAntidetect(browser='chromium', headless=True)
    loaded = asyncio.Event()

    async def launch(_, profile: Profile, **__) -> BrowserSession:
        session = make_session(tmp_path, profile, pages=[], headless=True)
        session.context.close = AsyncMock(side_effect=partial(asyncio.sleep, 0.05))

        return session

    async def open_pages(*_, **__):
        loaded.set()
        if not is_open:
            await asyncio.Event().wait()

    async def work():
        async with library:
            await asyncio.Event().wait()

    monkeypatch.setattr(Launcher, 'launch', launch)
    monkeypatch.setattr(Launcher, 'open_pages', open_pages)
    task = asyncio.create_task(work())
    await loaded.wait()
    folder = library.temp_path
    assert folder.exists()
    while not task.done():
        task.cancel()
        await asyncio.sleep(0.01)
    assert task.cancelled()
    assert not folder.exists()


def test_throwaway_profile_uses_given_folder(tmp_path: Path):
    """С user_data_dir одноразовый профиль хранит данные браузера там, и они не удаляются."""
    launch = LibraryLaunch(user_data_dir=tmp_path / 'browser', start_urls=['https://example.com'])
    target = launch.resolve_target()
    assert target.user_data_dir == tmp_path / 'browser'
    assert launch.determine_urls() == ['https://example.com']
    launch.cleanup()


@pytest.mark.parametrize(('has_abs', 'given', 'browser'), [
    (True, None, BrowserKind.ABS),
    (False, None, BrowserKind.CHROME),
    (True, 'chrome', BrowserKind.CHROME),
])
@pytest.mark.parametrize('headless', [True, 'virtual'])
def test_new_profile_browser(
    tmp_path: Path, abs_state, has_abs: bool, given: str | None, browser: BrowserKind, headless: HeadlessMode,
):
    """Новый профиль из кода, сохранённый и одноразовый: скачанный abs, без него Google Chrome, как в 2.10."""
    abs_state(has_abs=has_abs)
    options = {'browser': given, 'headless': headless}
    saved = LibraryLaunch(profile='work', data_path=tmp_path, **options).resolve_target()
    throwaway = LibraryLaunch(user_data_dir=tmp_path / 'browser', **options).resolve_target()
    assert (saved.profile.browser, throwaway.profile.browser) == (browser, browser)


@pytest.mark.parametrize(('has_chromium', 'browser'), [(True, BrowserKind.CHROMIUM), (False, BrowserKind.ABS)])
def test_new_profile_without_chrome(
    tmp_path: Path, abs_state, monkeypatch: pytest.MonkeyPatch, has_chromium: bool, browser: BrowserKind,
):
    """Без abs и Google Chrome новый профиль из кода берёт готовый Chromium, а на пустом компьютере abs."""
    abs_state(has_abs=False)
    monkeypatch.setattr('antidetect.browser.ChromeSetup.find_chrome_path', lambda self: None)
    monkeypatch.setattr('antidetect.browser.ChromeSetup.is_chromium_ready', lambda self: has_chromium)
    target = LibraryLaunch(user_data_dir=tmp_path / 'browser').resolve_target()
    assert target.profile.browser is browser


def test_proxy_dict_of_playwright_accepted(tmp_path: Path):
    """Код с Playwright или Camoufox передаёт прокси словарём: профиль получает тот же прокси."""
    launch = LibraryLaunch(
        profile='work',
        proxy={'server': 'socks5://1.2.3.4:1080', 'username': 'user', 'password': 'pass'},
        data_path=tmp_path,
    )
    target = launch.resolve_target()
    assert target.proxy.url == 'socks5://user:pass@1.2.3.4:1080'


def test_window_argument_saved_to_profile(tmp_path: Path):
    """window=(ширина, высота) запоминается в профиле: следующий запуск без аргумента берёт тот же размер."""
    first_launch = LibraryLaunch(
        profile='work',
        window=(1366, 768),
        data_path=tmp_path,
    )
    first_launch.resolve_target()
    target = LibraryLaunch(profile='work', data_path=tmp_path).resolve_target()
    assert (target.profile.window_width, target.profile.window_height) == (1366, 768)


@pytest.mark.parametrize(
    ('arguments', 'platform', 'device'),
    [
        ({'os': 'windows'}, FingerprintPlatform.WINDOWS, None),
        ({'os': ['linux']}, FingerprintPlatform.LINUX, None),
        ({'device': 'windows-rtx-3060'}, FingerprintPlatform.WINDOWS, 'windows-rtx-3060'),
        ({'device': ['macbook-air-13-m1-8']}, FingerprintPlatform.MACOS, 'macbook-air-13-m1-8'),
        ({'seed': 42}, None, None),
    ],
)
def test_identity_arguments_choose_abs(arguments: dict, platform: FingerprintPlatform | None, device: str | None):
    """os, device и seed выбирают abs, список даёт один элемент, а устройство само задаёт свою ОС."""
    launch = LibraryLaunch(**arguments)
    target = launch.resolve_target()
    assert target.profile.browser is BrowserKind.ABS
    assert target.profile.fingerprint_platform is platform
    assert target.profile.device == device
    launch.cleanup()


@pytest.mark.parametrize('launch_class', [AsyncAntidetect, Antidetect])
def test_foreign_argument_says_what_to_take(launch_class: type[LibraryLaunch]):
    """Аргументы Camoufox и Playwright получают в ошибке замену, опечатка похожее имя."""
    with pytest.raises(TypeError) as failure:
        launch_class(headless=True, geoip=True, locale='de-DE', oss='windows', wings=2)

    assert str(failure.value).splitlines() == [
        f'{launch_class.__name__} does not take:',
        'geoip: leave it out, behind a proxy it is always on',
        "locale: take language='de-DE', without it the language comes from the exit IP",
        'oss: did you mean os?',
        'wings: there is no such argument',
    ]


def test_seed_argument_pins_identity():
    """seed= задаёт сид профиля, без него каждый одноразовый запуск получает новый."""
    pinned = LibraryLaunch(seed=1234)
    first = LibraryLaunch(os='windows')
    second = LibraryLaunch(os='windows')
    assert pinned.resolve_target().profile.seed == 1234
    assert first.resolve_target().profile.seed != second.resolve_target().profile.seed
    for launch in (pinned, first, second):
        launch.cleanup()


@pytest.mark.parametrize(
    ('restore_tabs', 'opened'),
    [
        (False, ['https://start.example']),
        (True, ['https://saved.example']),
    ],
)
def test_saved_tabs_only_on_request(tmp_path: Path, restore_tabs: bool, opened: list[str]):
    """Скрипт открывает start_urls, а вкладки прошлого запуска — только с restore_tabs=True."""
    store = Store(tmp_path)
    store.load()
    store.save_profile(Profile(name='work', tabs=['https://saved.example']))
    launch = LibraryLaunch(
        profile='work',
        start_urls=['https://start.example'],
        restore_tabs=restore_tabs,
        data_path=tmp_path,
    )
    launch.resolve_target()
    assert launch.determine_urls() == opened
    launch.save_tabs(['https://script.example'])
    store.load()
    expected_tabs = ['https://script.example'] if restore_tabs else ['https://saved.example']
    assert store.get_profile('work').tabs == expected_tabs


def test_script_of_deleted_profile_ends(tmp_path: Path):
    """Профиль удалили, пока скрипт работал: конец скрипта не падает, и профиль не возвращается."""
    store = Store(tmp_path)
    store.load()
    profile = store.save_profile(Profile(name='work'))
    launch = LibraryLaunch(profile='work', restore_tabs=True, data_path=tmp_path)
    launch.resolve_target()
    store.delete_profile(profile.profile_id)
    launch.save_tabs(['https://script.example'])
    launch.cleanup()
    store.load()
    assert not list((tmp_path / 'profiles').iterdir())


def test_closed_tabs_named_after_2_10(tmp_path: Path):
    """Первый скрипт после 2.10 узнаёт, что вкладки больше не открываются сами, второй раз об этом не говорят."""
    store = Store(tmp_path)
    store.load()
    profile = store.save_profile(Profile(name='work', tabs=['https://saved.example']))
    rewrite_as_2_10(tmp_path)
    with pytest.warns(UserWarning, match='1 saved tabs of work stay closed: .* only with restore_tabs=True'):
        LibraryLaunch(profile='work', data_path=tmp_path).resolve_target()
    store.load()
    store.mark_started(profile_id=profile.profile_id, device_table=1, headless=False, has_proxy=False)
    with warnings.catch_warnings():
        warnings.simplefilter('error')
        LibraryLaunch(profile='work', data_path=tmp_path).resolve_target()


def test_lean_argument_saved():
    """lean= включает экономию памяти в профиле."""
    launch = LibraryLaunch(lean=True)
    assert launch.resolve_target().profile.lean
    launch.cleanup()


@pytest.mark.parametrize(
    'arguments',
    [
        {'os': 'windows', 'fingerprint_platform': 'linux'},
        {'os': 'linux', 'device': 'windows-rtx-3060'},
        {'device': 'no-such-device'},
        {'browser': 'chrome', 'os': 'windows'},
        {'os': 'windows', 'seed': 0},
    ],
)
def test_contradicting_identity_arguments_refused(arguments: dict):
    """Противоречивые аргументы личности дают понятную ошибку до запуска."""
    with pytest.raises(IdentityArgumentError):
        LibraryLaunch(**arguments)


@pytest.mark.parametrize(
    ('arguments', 'text'),
    [
        ({'timezone': 'Paris'}, 'timezone: No time zone "Paris". Write one like Europe/Berlin.'),
        ({'language': 'english'}, 'language: No language code "english". Write one like fr-CA.'),
        ({'window': (10, 900)}, 'window.width: Input should be greater than or equal to 200'),
        ({'window': (1440,)}, 'window.height: Field required'),
        ({'start_urls': 'example.com'}, 'start_urls: Input should be a valid list'),
        ({'browser': 'firefox'}, "browser: Input should be 'chrome', 'chromium' or 'abs'"),
        ({'os': 'win'}, "os: Input should be 'windows', 'macos' or 'linux'"),
        ({'headless': 'new'}, "headless is True, False or 'virtual', not 'new'"),
        ({'profile': '  '}, 'profile is a name, not a space'),
    ],
)
def test_wrong_argument_is_named(arguments: dict, text: str):
    """Опечатка в аргументе останавливает скрипт одной строкой: раньше сайт получал пояс undefined или открывалось окно."""
    with pytest.raises(ValueError) as caught:
        LibraryLaunch(**arguments)
    assert str(caught.value) == text


@pytest.mark.parametrize('seed', [2**63, -5])
def test_any_number_is_seed(seed: int):
    """Скрипт хранит у себя 64-битный seed или берёт его из hash(): он работал и работает с тем же устройством."""
    assert LibraryLaunch(seed=seed).resolve_target().profile.seed == seed


def test_language_argument_written_as_chrome_does(tmp_path: Path):
    """fr_ca уходит сайтам как fr-CA, а пустая строка возвращает профилю язык и пояс его прокси."""
    launch = LibraryLaunch(profile='work', language='fr_ca', timezone='Europe/Paris', data_path=tmp_path)
    assert launch.resolve_target().profile.language == 'fr-CA'
    launch = LibraryLaunch(profile='work', language='', timezone='', data_path=tmp_path)
    profile = launch.resolve_target().profile
    assert (profile.language, profile.timezone) == ('', '')


@pytest.mark.parametrize(
    ('device', 'abs_version', 'is_ignored'),
    [
        ('macbook-air-136-m2-16', '159.0.8154.59-7', True),
        ('macbook-air-136-m2-16', '159.0.8154.113-1', False),
        ('windows-rtx-3060', '159.0.8154.59-7', False),
        ('host', '159.0.8154.59-7', False),
        (None, '159.0.8154.59-7', False),
    ],
)
def test_device_of_own_os_warns(
    tmp_path: Path,
    host_mac: Callable,
    device: str | None,
    abs_version: str,
    is_ignored: bool,
):
    """Старый abs не показывает на Маке выбранную модель Mac, и библиотека при запуске об этом пишет."""
    host_mac(abs_version=abs_version)
    launch = LibraryLaunch(device=device, browser='abs', user_data_dir=tmp_path)
    plan = ChromeSetup(Settings()).generate_plan(
        profile=launch.resolve_target().profile,
        user_data_dir=tmp_path,
        proxy=None,
        browser_proxy=None,
        geo=None,
        headless=True,
        cdp=False,
        extension_paths=[],
    )
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        launch._warn_about_device(plan)
    assert any('is ignored' in str(warning.message) for warning in caught) is is_ignored


def generate_device_plan(launch: LibraryLaunch, path: Path, headless: bool) -> LaunchPlan:
    """План запуска abs с выбранным устройством, без прокси и расширений."""
    return ChromeSetup(Settings()).generate_plan(
        profile=launch.resolve_target().profile,
        user_data_dir=path,
        proxy=None,
        browser_proxy=None,
        geo=None,
        headless=headless,
        cdp=False,
        extension_paths=[],
    )


@pytest.mark.parametrize(
    ('device', 'vendor', 'abs_version', 'warning'),
    [
        ('windows-rtx-3060', 'NVIDIA', '159.0.8154.113-1', None),
        ('windows-rtx-3060', 'AMD', '159.0.8154.113-1', 'another vendor'),
        ('windows-rtx-5070-i5-14600k', 'NVIDIA', '159.0.8154.113-1', 'can have a video codec'),
        ('windows-rtx-3060', 'NVIDIA', '159.0.8154.59-7', 'is ignored'),
        ('host', 'AMD', '159.0.8154.113-1', None),
        (None, 'AMD', '159.0.8154.113-1', None),
    ],
)
def test_device_on_windows_warns(
    tmp_path: Path,
    host_pc: Callable,
    device: str | None,
    vendor: str,
    abs_version: str,
    warning: str | None,
):
    """Чужая видеокарта рисует по-своему, а у новой есть лишние кодеки: библиотека предупреждает."""
    host_pc(vendor=vendor, abs_version=abs_version)
    launch = LibraryLaunch(device=device, browser='abs', user_data_dir=tmp_path)
    plan = generate_device_plan(launch=launch, path=tmp_path, headless=True)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        launch._warn_about_device(plan)
    texts = [str(item.message) for item in caught]
    assert len(texts) == int(bool(warning))
    assert warning is None or warning in texts[0]


@pytest.mark.parametrize('headless', [False, True])
def test_device_on_windows_reaches_abs(tmp_path: Path, host_pc: Callable, headless: bool):
    """На Windows выбранный ПК меняет карту, ядра и память, а шрифты, голоса и версия Windows остаются настоящими."""
    launch = LibraryLaunch(device='windows-gtx-1650', browser='abs', user_data_dir=tmp_path)
    plan = generate_device_plan(launch=launch, path=tmp_path, headless=headless)
    keys = ChromeSetup(Settings()).generate_fingerprint(plan)
    assert 'GTX 1650' in keys['gpu_renderer']
    assert (keys['hardware_concurrency'], keys['device_memory']) == (8, 16)
    assert not {'fonts', 'font_aliases', 'voices', 'platform_version', 'webgl_parameters'} & set(keys)
    # Экран настоящий и без окна: у профиля он один и тот же в обоих видах запуска.
    assert not {'screen_width', 'screen_height'} & set(keys)
    assert keys['media_devices']['audiooutput'][0].startswith(('Динамики', 'Наушники'))


@pytest.mark.parametrize('device', [HOST_DEVICE, 'windows-gtx-1650'])
@pytest.mark.parametrize(
    ('language', 'voice', 'microphone'),
    [
        ('de-DE', 'Microsoft Hedda - German (Germany)', 'Mikrofon ('),
        ('de-AT', 'Microsoft Hedda - German (Germany)', 'Mikrofon ('),
        ('en-US', 'Microsoft David - English (United States)', 'Microphone ('),
        ('ru-RU', None, None),
        ('ru-KZ', None, None),
    ],
)
def test_foreign_language_on_windows_changes_voices(
    tmp_path: Path, host_pc: Callable, device: str, language: str, voice: str | None, microphone: str | None,
):
    """Голоса и имена звука идут за языком профиля, а с языком самой Windows остаются настоящими."""
    launch = LibraryLaunch(device=device, language=language, browser='abs', user_data_dir=tmp_path)
    plan = generate_device_plan(launch=launch, path=tmp_path, headless=False)
    keys = ChromeSetup(Settings()).generate_fingerprint(plan)
    if not voice:
        assert 'voices' not in keys
        assert ('media_devices' in keys) is (device != HOST_DEVICE)
        return

    assert keys['voices'][0] == {'name': voice, 'lang': 'de-DE' if 'German' in voice else 'en-US', 'default': True}
    assert keys['media_devices']['audioinput'][0].startswith(microphone)
    # Имя камеры у своего ПК настоящее: языка в нём нет.
    assert ('videoinput' in keys['media_devices']) is (device != HOST_DEVICE)


def test_old_abs_on_windows_keeps_voices(tmp_path: Path, host_pc: Callable):
    """Сборка до 159.0.8154.113 чужую личность на Windows не показывает, голоса остаются настоящими."""
    host_pc(abs_version='159.0.8154.59-7')
    launch = LibraryLaunch(language='de-DE', browser='abs', user_data_dir=tmp_path)
    keys = ChromeSetup(Settings()).generate_fingerprint(generate_device_plan(launch=launch, path=tmp_path, headless=False))
    assert not {'voices', 'media_devices'} & set(keys)


def test_auto_device_on_windows_is_this_pc(tmp_path: Path, host_pc: Callable):
    """Без выбора устройства abs на Windows показывает этот ПК, с выбранным — другой, шум на картинках есть у обоих."""
    setup = ChromeSetup(Settings())
    profile = Profile(name='Shop', browser=BrowserKind.ABS)
    assert setup.determine_device_platform(profile) is None
    assert setup.has_canvas_noise(profile)
    other = profile.model_copy(update={'device': 'windows-rtx-3060'})
    assert setup.is_other_pc(other)
    assert setup.has_canvas_noise(other)
    assert 'RTX 3060' in DeviceCatalog().determine_traits(other).hardware[0]


@pytest.mark.parametrize(
    ('card_id', 'cores', 'memory_mb', 'expected'),
    [
        # Строка таблицы с той же картой, RTX 4060 для настольного ПК.
        ('2882', 16, 32618, {(12, 16), (12, 32), (16, 16), (16, 32)}),
        ('2882', 12, 16234, {(12, 16)}),
        # Карты нет в таблице: пары берутся из настольных ПК, ядер не больше настоящих.
        ('FFFF', 8, 16234, {(8, 16), (4, 16)}),
        # С памятью меньше 8 ГБ страница видит меньший предел кучи V8, другой ПК это выдал бы.
        ('2882', 16, 8100, {(12, 8), (16, 8)}),
        # Ни одного ПК с таким малым числом ядер: остаются настоящие.
        ('2882', 2, 16234, {(2, 16)}),
    ],
)
def test_pc_parts_fit_this_pc(
    tmp_path: Path,
    host_pc: Callable,
    card_id: str,
    cores: int,
    memory_mb: int,
    expected: set[tuple[int, int]],
):
    """Auto с другими ядрами и памятью не показывает больше, чем есть, а карту и экран оставляет настоящими."""
    host_pc(card_id=card_id, cores=cores, memory_mb=memory_mb)
    setup = ChromeSetup(Settings())
    seen = set()
    for seed in range(1, 400):
        profile = Profile(name='Shop', browser=BrowserKind.ABS, seed=seed, device_table=PC_PARTS_TABLE)
        keys = DeviceCatalog().generate_device_keys(profile=profile, platform=FingerprintPlatform.WINDOWS)
        assert set(keys) == {'hardware_concurrency', 'device_memory'}
        seen.add((keys['hardware_concurrency'], keys['device_memory']))
    assert seen == expected
    assert setup.determine_screen(profile=profile, headless=True) is None
    assert setup.has_canvas_noise(profile)


@pytest.mark.parametrize(
    ('changes', 'is_varied'),
    [
        ({}, True),
        ({'device_table': DEVICE_TABLE}, False),
        ({'device': 'host'}, False),
        ({'device': 'windows-rtx-3060'}, False),
        ({'fingerprint_platform': FingerprintPlatform.LINUX}, False),
        ({'fingerprint_config': {'seed': None}}, False),
    ],
)
def test_pc_parts_are_off(host_pc: Callable, changes: dict, is_varied: bool):
    """Новые профили показывают этот ПК как есть: другие ядра и память включит номер таблицы."""
    profile = Profile(name='Shop', browser=BrowserKind.ABS, seed=7, device_table=PC_PARTS_TABLE).model_copy(update=changes)
    assert DeviceCatalog().is_pc_varied(profile) is is_varied


def test_pc_parts_reach_abs(tmp_path: Path, host_pc: Callable):
    """В файле личности с другими ядрами нет ни видеокарты, ни экрана."""
    host_pc(abs_version='160.0.8195.45-1')
    launch = LibraryLaunch(browser='abs', user_data_dir=tmp_path)
    target = launch.resolve_target()
    profile = target.profile.model_copy(update={'device_table': PC_PARTS_TABLE, 'device': None, 'seed': 7})
    setup = ChromeSetup(Settings())
    plan = generate_device_plan(launch=SimpleNamespace(resolve_target=lambda: SimpleNamespace(profile=profile)), path=tmp_path, headless=True)
    keys = setup.generate_fingerprint(plan)
    assert not {'gpu_renderer', 'screen_width', 'screen_height', 'platform_version', 'fonts'} & set(keys)
    assert keys['hardware_concurrency'] in {12, 16}
    assert keys['media_devices']['videoinput']
    assert setup.generate_device_title(profile).startswith('Windows · Desktop · ')


def test_sticky_session_kept_between_runs(tmp_path: Path):
    """sticky_session=True запоминается: логин с сессией тот же в каждом запуске, new_ip даёт другой."""
    proxy = 'http://customer-bob:pw@pr.oxylabs.io:7777'
    first = LibraryLaunch(profile='work', proxy=proxy, sticky_session=True, data_path=tmp_path).resolve_target()
    again = LibraryLaunch(profile='work', data_path=tmp_path).resolve_target()
    renewed = LibraryLaunch(profile='work', new_ip=True, data_path=tmp_path).resolve_target()
    kept = LibraryLaunch(profile='work', data_path=tmp_path).resolve_target()
    assert first.proxy.username.startswith('customer-bob-sessid_oneip-')
    assert again.proxy == first.proxy
    assert renewed.proxy != first.proxy
    assert kept.proxy == renewed.proxy


def test_new_ip_takes_another_port(tmp_path: Path):
    """У диапазона портов new_ip даёт другой порт, дальше профиль держится за него."""
    proxy = 'http://bob:pw@proxy.example:10000-10009'
    first = LibraryLaunch(profile='work', proxy=proxy, data_path=tmp_path).resolve_target()
    renewed = LibraryLaunch(profile='work', new_ip=True, data_path=tmp_path).resolve_target()
    kept = LibraryLaunch(profile='work', data_path=tmp_path).resolve_target()
    assert (first.proxy.port, renewed.proxy.port, kept.proxy.port) == (10000, 10001, 10001)
    assert renewed.proxy.last_port is None


@pytest.mark.parametrize(
    ('proxy', 'text'),
    [
        ('http://bob:pw@proxy.example:80', 'cannot change the IP'),
        ('http://customer-bob:pw@pr.oxylabs.io:7777', '"Keep one IP" is off'),
        (None, 'No proxy'),
    ],
)
def test_impossible_new_ip_warns(tmp_path: Path, proxy: str | None, text: str):
    """Нового адреса у прокси нет: предупреждение с причиной без пароля, а не тихий старый адрес."""
    launch = LibraryLaunch(profile='work', proxy=proxy, new_ip=True, data_path=tmp_path)
    with pytest.warns(UserWarning, match=text) as caught:
        launch.resolve_target()
    assert 'pw' not in str(caught[0].message)


def test_damaged_profile_file_is_named(tmp_path: Path):
    """
    profile.json не читается, и скрипт получает новый профиль с тем же именем и другим устройством.

    Библиотека называет сломанный файл: иначе аккаунты увидят чужой компьютер, а скрипт промолчит.
    """
    saved = LibraryLaunch(profile='work', data_path=tmp_path).resolve_target().profile
    profile_file = tmp_path / 'profiles' / saved.profile_id / 'profile.json'
    profile_file.write_bytes(bytes(900))
    launch = LibraryLaunch(profile='work', data_path=tmp_path)
    with pytest.warns(UserWarning, match='work is a new profile') as caught:
        target = launch.resolve_target()
    assert target.profile.seed != saved.seed
    assert str(profile_file) in str(caught[0].message)


def test_throwaway_profiles_take_different_ports(tmp_path: Path):
    """Десять одноразовых профилей одного скрипта на десяти портах: каждый на своём."""
    launches = [
        LibraryLaunch(proxy='http://bob:pw@ports.example:10000-10009', user_data_dir=tmp_path / str(index))
        for index in range(10)
    ]
    ports = {launch.resolve_target().proxy.port for launch in launches}
    assert ports == set(range(10000, 10010))


@pytest.mark.parametrize('profile', ['work', None])
def test_sticky_template_from_argument(tmp_path: Path, profile: str | None):
    """Строка в sticky_session — шаблон логина: он работает и у сохранённого, и у одноразового профиля."""
    launch = LibraryLaunch(
        profile=profile,
        proxy='http://bob:pw@proxy.example:80',
        sticky_session='{user}-s-{session}',
        data_path=tmp_path,
    )
    assert launch.resolve_target().proxy.username.startswith('bob-s-')
    launch.cleanup()


@pytest.mark.parametrize('profile', ['work', None])
@pytest.mark.parametrize(
    ('login', 'sticky_session', 'keeps_ip'),
    [
        # Свой id в логине: IP держит провайдер, и без sticky_session сайты открываются бережно.
        ('customer-bob-sessid-mine1234', False, True),
        ('customer-bob-sessid-mine1234', True, True),
        ('customer-bob', True, True),
        ('customer-bob', False, False),
    ],
)
def test_script_with_one_ip(tmp_path: Path, profile: str | None, login: str, sticky_session: bool, keeps_ip: bool):
    """Запуск знает, что прокси держит один IP, а логин без sticky_session уходит таким, каким его дал скрипт."""
    launch = LibraryLaunch(
        profile=profile,
        proxy=f'http://{login}:pw@pr.oxylabs.io:7777',
        sticky_session=sticky_session,
        data_path=tmp_path,
    )
    target = launch.resolve_target()
    assert target.keeps_ip is keeps_ip
    assert (target.proxy.username == login) is ('sessid' in login or not sticky_session)
    launch.cleanup()


@pytest.mark.parametrize('profile', ['work', None])
@pytest.mark.parametrize(
    ('login', 'sticky_session', 'is_probed'),
    [
        ('bob', '{user}-s-{session}', True),
        # Свой id в логине: другого дома скрипт не просил.
        ('bob-session-mine12345678', False, False),
        ('bob-session-mine12345678', True, False),
        ('bob', False, False),
    ],
)
async def test_script_takes_steady_home(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: ProviderProxy,
    profile: str | None,
    login: str,
    sticky_session: str | bool,
    is_probed: bool,
):
    """Скрипт с новой сессией ищет дом до браузера и помнит его, готовый логин идёт как есть и без проб."""
    monkeypatch.setitem(REROUTE_S_BY_HOST, '127.0.0.1', 1.7)
    provider.moving_count = 1
    options = {
        'profile': profile,
        'proxy': f'http://{login}:secret@127.0.0.1:{provider.port}',
        'sticky_session': sticky_session,
        'data_path': tmp_path,
    }
    launch = LibraryLaunch(**options)
    first = launch.resolve_target()
    settled = await launch.settle_session()
    launch.cleanup()
    assert (settled.proxy != first.proxy) is is_probed
    assert bool(provider.requests) is is_probed
    if profile:
        assert LibraryLaunch(**options).resolve_target().proxy == settled.proxy


@pytest.mark.parametrize('profile', ['work', None])
def test_sticky_unknown_login_warns(tmp_path: Path, profile: str | None):
    """Формат логина неизвестен: предупреждение, а прокси остаётся как есть."""
    launch = LibraryLaunch(
        profile=profile,
        proxy='http://bob:pw@proxy.example:80',
        sticky_session=True,
        data_path=tmp_path,
    )
    with pytest.warns(UserWarning, match=r'proxy\.example'):
        target = launch.resolve_target()
    assert target.proxy.username == 'bob'
    launch.cleanup()


def make_plan(target: LaunchTarget) -> LaunchPlan:
    """План запуска без прокси и без окна."""
    return ChromeSetup(Settings()).generate_plan(
        profile=target.profile,
        user_data_dir=target.user_data_dir,
        proxy=None,
        browser_proxy=None,
        geo=None,
        headless=True,
        cdp=False,
        extension_paths=[],
    )


def test_run_goes_into_history(tmp_path: Path):
    """Скрипт пишет запуск сохранённого профиля в ту же историю, что и приложение, конец ставится один раз."""
    launch = LibraryLaunch(profile='work', data_path=tmp_path)
    launch.plan = make_plan(launch.resolve_target())
    launch.save_start(proxy_check=None, headless=True, browser_version='159.0.8154.113')
    history = ProfileHistory(launch.store)
    profile_id = launch.target.profile.profile_id
    assert history.list_events(profile_id)[0].stopped_at is None
    launch.cleanup()
    stopped = history.list_events(profile_id)
    assert (len(stopped), stopped[0].browser_version) == (1, '159.0.8154.113')
    assert stopped[0].stopped_at
    launch.cleanup()
    assert history.list_events(profile_id) == stopped


@pytest.mark.parametrize(
    ('abs_version', 'table'),
    [('159.0.8154.59-7', 3), ('159.0.8154.113-1', 4), ('159.0.8154.113-7', 5), ('160.0.8195.45-1', DEVICE_TABLE)],
)
def test_start_settles_device_table(tmp_path: Path, host_mac: Callable, abs_version: str, table: int):
    """Первый запуск запоминает, показал ли abs настоящий Мак: после обновления abs профиль не меняет железо."""
    host_mac(abs_version=abs_version)
    launch = LibraryLaunch(profile='work', browser='abs', data_path=tmp_path)
    target = launch.resolve_target()
    launch.plan = make_plan(target)
    launch.save_start(proxy_check=None, headless=True, browser_version=abs_version)
    store = Store(tmp_path)
    store.load()
    assert store.get_profile('work').device_table == table
    assert store.get_profile('work').seed == target.profile.seed
    assert store.get_profile('work').last_started_headless


def test_humanize_types_on_layouts_of_plan(monkeypatch: pytest.MonkeyPatch):
    """Первая раскладка для ввода humanize по языку компьютера, швейцарская: в списке языков Chrome стоит de-DE."""
    attach_humanize = Mock()
    monkeypatch.setattr('antidetect.library.attach_humanize', attach_humanize)
    launch = LibraryLaunch(humanize=True)
    launch.plan = SimpleNamespace(profile=Profile(name='ann'), display_language='de-CH', languages=['de-DE', 'de'])
    launch.attach_humanize(context=None)
    assert attach_humanize.call_args.kwargs['languages'] == ['de-CH', 'de-DE', 'de']


@pytest.mark.parametrize(('options', 'is_known'), [({'profile': 'ann'}, True), ({'seed': 5}, True), ({}, False)])
def test_hand_belongs_to_kept_seed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, options: dict, is_known: bool):
    """Рука сохранённого профиля идёт из его зерна. У одноразового зерно новое каждый раз, его повторяет свой seed."""
    attach_humanize = Mock()
    monkeypatch.setattr('antidetect.library.attach_humanize', attach_humanize)
    launch = LibraryLaunch(humanize={'seed': 7}, data_path=tmp_path, **options)
    if options.get('profile'):
        launch.resolve_target()
    launch.plan = SimpleNamespace(profile=Profile(name='ann', seed=5), display_language='en-US', languages=[])
    launch.attach_humanize(context=None)
    assert attach_humanize.call_args.kwargs['seed'] == (5 if is_known else None)
