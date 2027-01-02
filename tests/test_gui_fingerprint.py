import asyncio
import sys
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.testing import User
from nicegui.testing.user_interaction import UserInteraction
from nicegui.testing.user_simulation import user_simulation

from antidetect.abs_install import AbsInstallation
from antidetect.browser import ChromeSetup
from antidetect.constants import COOKIE_FILES, DEVICE_BOUND_KEYS
from antidetect.device import HostDevice
from antidetect.gui.constants import (
    CANVAS_HOST_TEXT,
    CANVAS_MAC_TEXT,
    CANVAS_NOISE_TEXT,
    DELETE_ONE_TEXT,
    DELETE_TEXT,
    NO_GPU_NOTE,
    REAL_HARDWARE_NOTE,
    RENEW_DELETED_TEXT,
    RENEW_MAC_TEXT,
    RENEW_NOISE_TEXT,
    RENEW_NOTHING_TEXT,
    RENEW_RUNNING_TEXT,
    RENEW_TEXT,
    RENEW_USED_TEXT,
    RENEWED_KEYS_BY_TITLE,
    RESET_TEXT,
    SEED_OFF_NOTE,
    UNCHECKED_PLACE_NOTE,
    UNCHECKED_WEBRTC_TEXT,
)
from antidetect.gui.fingerprint import FingerprintActions, FingerprintSummarizer
from antidetect.gui.state import GuiState
from antidetect.gui.sticky_field import StickyActions
from antidetect.gui.structures import FingerprintSummary
from antidetect.gui.widgets import Toast
from antidetect.manager import ProfileManager
from antidetect.structures import (
    BrowserKind,
    FingerprintPlatform,
    GeoInfo,
    Profile,
    ProxyCheck,
    utc_now,
)
from tests.conftest import add_browser_data, needs_posix, wait_until

PROXY_URL = 'socks5://user:secret@203.0.113.7:1080'
SESSION_URL = 'http://customer-bob:secret@pr.oxylabs.io:7777'
BERLIN = GeoInfo(ip='198.51.100.1', country_code='DE', city='Berlin', timezone='Europe/Berlin', latitude=52.5, longitude=13.4)


@pytest.fixture(autouse=True)
def old_abs(host_mac: Callable, monkeypatch: pytest.MonkeyPatch):
    """Мак на M2 Pro без сборки abs, которая умеет показать другой Мак."""
    host_mac(chip='Apple M2 Pro', model='MacBook Pro 14', cores=12, memory_mb=24576)
    monkeypatch.setattr(AbsInstallation, 'find_newest_build', lambda _: None)


@pytest.fixture
def manager(tmp_path: Path) -> ProfileManager:
    """Менеджер с пустым хранилищем."""
    return ProfileManager(tmp_path)


def find_value(summary: FingerprintSummary, title: str) -> str | None:
    """Значение строки, None — такой строки нет."""
    return next((line.value for line in summary.lines if line.title == title), None)


def list_notes(summary: FingerprintSummary) -> list[str]:
    """Тексты под строками."""
    return [note.text for note in summary.notes]


def test_summary_takes_device_with_own_changes(manager: ProfileManager):
    """Карточка берёт устройство вместе с правками профиля."""
    summary = FingerprintSummarizer(manager).summarize(Profile(
        name='Shop',
        browser=BrowserKind.ABS,
        fingerprint_platform=FingerprintPlatform.WINDOWS,
        device='windows-rtx-3060',
        fingerprint_config={'device_memory': 16},
    ))
    assert find_value(summary, 'Device').startswith('Windows · Desktop')
    assert find_value(summary, 'Graphics') == 'NVIDIA GeForce RTX 3060'
    assert find_value(summary, 'Processor') == '12 cores, 16 GB memory'
    assert find_value(summary, 'Screen') == '1920 × 1080'


@pytest.mark.parametrize(
    ('system', 'chip', 'gpu', 'has_no_gpu_note'),
    [
        ('darwin', 'Apple M2 Pro', 'Apple M2 Pro', False),
        ('darwin', None, 'The graphics card of this computer', False),
        ('linux', None, 'The graphics card of this computer', True),
    ],
)
def test_summary_host_names_no_gpu(
    manager: ProfileManager,
    monkeypatch: pytest.MonkeyPatch,
    system: str,
    chip: str | None,
    gpu: str,
    has_no_gpu_note: bool,
):
    """Своя ОС: память округлена, как у Chrome, а видеокарту карточка не выдумывает."""
    monkeypatch.setattr(sys, 'platform', system)
    monkeypatch.setattr(HostDevice, 'find_apple_chip', staticmethod(lambda: chip))
    summary = FingerprintSummarizer(manager).summarize(Profile(name='Shop', browser=BrowserKind.ABS))
    assert find_value(summary, 'Graphics') == gpu
    assert find_value(summary, 'Processor') == '12 cores, 16 GB memory'
    assert (NO_GPU_NOTE in list_notes(summary)) is has_no_gpu_note


@pytest.mark.parametrize(
    ('abs_version', 'device', 'device_table', 'title', 'canvas'),
    [
        ('159.0.8154.113-1', 'macbook-pro-14-m3-pro-16', 4, 'MacBook Pro 14″ · M3 Pro', CANVAS_MAC_TEXT),
        ('159.0.8154.113-1', 'macbook-pro-14-m3-pro-16', 3, 'This Mac', CANVAS_NOISE_TEXT),
        ('159.0.8154.113-1', 'host', 4, 'This Mac', CANVAS_NOISE_TEXT),
        ('159.0.8154.59-7', 'macbook-pro-14-m3-pro-16', 4, 'This Mac', CANVAS_NOISE_TEXT),
    ],
)
def test_summary_mac_says_what_abs_shows(
    manager: ProfileManager,
    host_mac: Callable,
    abs_version: str,
    device: str,
    device_table: int,
    title: str,
    canvas: str,
):
    """Мак в карточке — тот, что покажет эта сборка abs: старая сборка и старый профиль показывают настоящий."""
    host_mac(abs_version=abs_version)
    summary = FingerprintSummarizer(manager).summarize(Profile(
        name='Shop',
        browser=BrowserKind.ABS,
        device=device,
        device_table=device_table,
    ))
    assert find_value(summary, 'Device') == title
    assert find_value(summary, 'Canvas, WebGL') == canvas
    is_real = REAL_HARDWARE_NOTE.format(browser='ABS') in list_notes(summary)
    assert is_real is (title == 'This Mac')


def test_summary_ignores_wrong_value(manager: ProfileManager):
    """Неверное значение ключа abs молча пропускает: карточка показывает настоящую память, а не «much GB»."""
    summary = FingerprintSummarizer(manager).summarize(Profile(
        name='Shop',
        browser=BrowserKind.ABS,
        fingerprint_config={'device_memory': 'much'},
    ))
    assert find_value(summary, 'Processor') == '12 cores, 16 GB memory'


def test_summary_warns_about_missing_noise(manager: ProfileManager, host_mac: Callable):
    """Человек сам выключил шум ключом: все его профили рисуют одинаково, и карточка об этом предупреждает."""
    summary = FingerprintSummarizer(manager).summarize(Profile(
        name='Shop',
        browser=BrowserKind.ABS,
        device='host',
        fingerprint_config={'noise': False},
    ))
    assert find_value(summary, 'Canvas, WebGL') == CANVAS_HOST_TEXT
    tone_by_text = {note.text: note.tone for note in summary.notes}
    assert tone_by_text[REAL_HARDWARE_NOTE.format(browser='ABS')] == 'warn'


@pytest.mark.parametrize(
    ('abs_version', 'fingerprint_platform', 'fingerprint_config', 'text'),
    [
        ('159.0.8154.113-1', None, {}, RENEW_MAC_TEXT),
        ('159.0.8154.113-1', 'windows', {}, RENEW_TEXT),
        ('159.0.8154.59-7', None, {}, RENEW_NOISE_TEXT),
        ('159.0.8154.59-7', None, {'disable_spoofing': 'canvas'}, RENEW_NOTHING_TEXT),
    ],
)
def test_renew_promises_only_real_changes(
    manager: ProfileManager,
    host_mac: Callable,
    abs_version: str,
    fingerprint_platform: str | None,
    fingerprint_config: dict,
    text: str,
):
    """Вопрос о новом отпечатке обещает другое устройство, только шум или ничего — смотря что умеет сборка и что в ключах."""
    host_mac(abs_version=abs_version)
    profile = Profile(
        name='Shop',
        browser=BrowserKind.ABS,
        fingerprint_platform=fingerprint_platform,
        fingerprint_config=fingerprint_config,
    )
    actions = FingerprintActions(GuiState(manager))
    assert actions._generate_renew_text(profiles=[profile], other_count=0) == text


@pytest.fixture
def toasts(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Сообщения, которые увидел человек."""
    texts: list[str] = []
    monkeypatch.setattr(Toast, 'show', texts.append)
    monkeypatch.setattr(Toast, 'error', texts.append)
    monkeypatch.setattr(Toast, 'show_undo', lambda text, on_undo: texts.append(text))

    return texts


def add_profile(manager: ProfileManager, name: str, proxy_url: str | None, is_sticky: bool = True) -> Profile:
    """Профиль на abs, который уже запускали."""
    store = manager.store
    proxy_id = None
    if proxy_url:
        proxy_id = store.add_proxies(proxies=[store.parser.parse(proxy_url)], tags=[])[0].proxy_id
    profile = store.save_profile(Profile(
        name=name,
        proxy_id=proxy_id,
        sticky_session=is_sticky,
        browser=BrowserKind.ABS,
        last_started_at=utc_now(),
    ))
    add_browser_data(store=store, profile=profile)

    return profile


@needs_posix
async def test_reset_takes_new_ip(manager: ProfileManager, toasts: list[str]):
    """Удаление данных браузера берёт и новый адрес: вопрос говорит об этом до нажатия, сообщение — после."""
    profile = add_profile(manager, name='Shop', proxy_url=SESSION_URL)
    actions = FingerprintActions(GuiState(manager))
    async with user_simulation(lambda: actions.show_reset([profile.profile_id])) as user:
        await user.open('/')
        await user.should_see('Settings, proxy, tags and the history of starts stay.')
        await user.should_see('New exit IP at the next start: a new session of')
        user.find('Delete data').click()
        await wait_until(lambda: toasts, 'Данные не удалились')
    assert manager.store.get_profile(profile.profile_id).sticky_key != profile.sticky_key
    assert toasts[0].startswith('The browser data of Shop is deleted. New exit IP at the next start:')
    assert 'secret' not in toasts[0]


async def test_reset_of_many_counts_new_ips(manager: ProfileManager, toasts: list[str]):
    """В выборке новый адрес получает не каждый: сообщение называет число, а не обещает всем."""
    profiles = [
        add_profile(manager, name='Own', proxy_url=SESSION_URL),
        add_profile(manager, name='Switch off', proxy_url=SESSION_URL, is_sticky=False),
        add_profile(manager, name='No proxy', proxy_url=None),
    ]
    actions = FingerprintActions(GuiState(manager))
    await actions._reset_many(profiles=profiles, is_renewed=False, keep_exit=False, on_done=None)
    assert toasts == ['The browser data of 3 of 3 profiles is deleted. New exit IP at the next start: 1.']


async def test_new_ip_of_deleted_profile(manager: ProfileManager, toasts: list[str]):
    """Профиль удалили в другой вкладке: вместо его номера простые слова."""
    assert await StickyActions(GuiState(manager)).renew('8b46e34e') is None
    assert toasts == ['This profile is deleted already.']


@needs_posix
async def test_new_ips_have_one_answer(manager: ProfileManager):
    """Новый IP не взял ни один из трёх профилей: на странице один итог с одной причиной, а не три ошибки."""
    profiles = [Profile(name=f'Shop {index}') for index in range(3)]
    actions = StickyActions(GuiState(manager))
    async with user_simulation(lambda: ui.button('New IP', on_click=lambda: actions.renew_many(profiles))) as user:
        await user.open('/')
        user.find('New IP').click()
        await wait_until(lambda: user.notify.messages, 'Итога нет')
        assert user.notify.messages == ['0 of 3 profiles have a new IP. This profile is deleted already.']


@needs_posix
@pytest.mark.parametrize('is_ip_renewed', [True, False])
@pytest.mark.parametrize('is_reset', [True, False])
async def test_new_fingerprint_asks_about_ip(
    manager: ProfileManager,
    monkeypatch: pytest.MonkeyPatch,
    toasts: list[str],
    host_mac: Callable,
    is_reset: bool,
    is_ip_renewed: bool,
):
    """Новый отпечаток берёт новый адрес один раз: вместе с данными без вопросов к прокси, без них — проверенный. Текст окна от переключателей не зависит."""
    host_mac()
    profile = add_profile(manager, name='Shop', proxy_url=SESSION_URL)
    plain = add_profile(manager, name='Plain', proxy_url=PROXY_URL)
    renewed_ids: list[str] = []

    async def renew(self: StickyActions, profiles: list[Profile]):
        renewed_ids.extend(profile.profile_id for profile in profiles)

    monkeypatch.setattr(StickyActions, 'renew_many', renew)
    actions = FingerprintActions(GuiState(manager))
    async with user_simulation(lambda: actions.show_renew([profile.profile_id, plain.profile_id])) as user:
        await user.open('/')
        await user.should_see('1 of 2 profiles get a new exit IP at their next start. No change for Plain.')
        if is_reset:
            user.find('Also delete cookies and logins of 2 profiles').click()
        if not is_ip_renewed:
            user.find('Also take a new IP').click()
        await user.should_see(RENEW_USED_TEXT)
        await user.should_see(RENEW_DELETED_TEXT)
        user.find('Change fingerprint').click()
        expected_ids = [profile.profile_id] if is_ip_renewed and not is_reset else []
        await wait_until(lambda: toasts and len(renewed_ids) == len(expected_ids), 'Отпечатки не сменились')
    saved = manager.store.get_profile(profile.profile_id)
    assert saved.seed != profile.seed
    assert (saved.sticky_key != profile.sticky_key) is (is_reset and is_ip_renewed)
    assert renewed_ids == expected_ids
    assert manager.store.has_browser_data(saved) is not is_reset


@needs_posix
@pytest.mark.parametrize(('config', 'text'), [
    ({'screen_width': 2560, 'screen_height': 1440, 'battery': '0.82,charging', 'fonts': 'all'}, 'Also goes back to Auto: screen, battery.'),
    ({'hardware_concurrency': 8, 'webgl_parameters': None}, 'Also goes back to Auto: graphics card, CPU cores.'),
    ({'fonts': 'all'}, None),
])
async def test_lost_values_are_named(manager: ProfileManager, config: dict, text: str | None):
    """Новый отпечаток стирает свой экран и батарею: окно называет только то, что задано и уйдёт, потом всё можно вернуть."""
    profile = manager.store.save_profile(Profile(name='Shop', browser=BrowserKind.ABS, fingerprint_config=config))
    actions = FingerprintActions(GuiState(manager))
    async with user_simulation(lambda: actions.show_renew([profile.profile_id])) as user:
        await user.open('/')
        await user.should_see('New fingerprint for Shop?')
        await (user.should_see(text) if text else user.should_not_see('Also goes back to Auto'))
    manager.store.renew_fingerprint(profile_id=profile.profile_id, seed=42)
    async with user_simulation(lambda: actions.show_renew([profile.profile_id])) as user:
        await user.open('/')
        await user.should_not_see('Also goes back to Auto')
        if text:
            user.find('Bring it back').click()
            await wait_until(lambda: manager.store.get_profile(profile.profile_id) == profile, 'Отпечаток не вернулся')


def test_every_lost_key_has_name():
    """Новый ключ устройства, который стирает новый отпечаток, получает и имя для окна."""
    assert frozenset().union(*RENEWED_KEYS_BY_TITLE.values()) == DEVICE_BOUND_KEYS - {'seed'}


@needs_posix
async def test_old_fingerprint_is_offered(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Проверка входа пришла через час: окно возвращает прежний отпечаток, а Undo снова даёт новый."""
    undos: list[Callable] = []
    monkeypatch.setattr(Toast, 'show_undo', lambda text, on_undo: undos.append(on_undo))
    profile = add_profile(manager, name='Shop', proxy_url=PROXY_URL)
    renewed = manager.store.renew_fingerprint(profile_id=profile.profile_id, seed=42)
    actions = FingerprintActions(GuiState(manager))
    async with user_simulation(lambda: actions.show_renew([profile.profile_id])) as user:
        await user.open('/')
        user.find('Bring it back').click().click()
        await asyncio.sleep(0.05)
    assert manager.store.get_profile(profile.profile_id) == profile
    undos[0]()
    assert (len(undos), manager.store.get_profile(profile.profile_id)) == (1, renewed)


@needs_posix
async def test_new_fingerprint_without_new_ip(manager: ProfileManager):
    """Прокси с одним адресом: переключателя нового адреса нет, а причина написана."""
    profile = add_profile(manager, name='Shop', proxy_url=PROXY_URL)
    actions = FingerprintActions(GuiState(manager))
    async with user_simulation(lambda: actions.show_renew([profile.profile_id])) as user:
        await user.open('/')
        await user.should_see('No new exit IP: the app cannot change the IP of')
        await user.should_not_see('Also take a new IP')


class RenewDialog:
    """Окно, открытое последним: закрытые остаются на странице вместе со своими кнопками."""

    def __init__(self, user: User):
        self.user: User = user
        dialog = max(user.find(ui.dialog).elements, key=lambda element: element.id)
        self.elements: list[ui.element] = list(dialog.descendants())

    @property
    def switches(self) -> dict[str, bool]:
        """Переключатели окна с их положением."""
        return {element.text: element.value for element in self.elements if isinstance(element, ui.switch)}

    async def press(self, *texts: str):
        """Нажимает переключатели и кнопки окна по очереди."""
        for text in texts:
            [target] = [
                element
                for element in self.elements
                if isinstance(element, (ui.button, ui.switch)) and element.text == text
            ]
            UserInteraction(self.user, {target}, None).click()
        await asyncio.sleep(0.2)


@needs_posix
async def test_new_fingerprint_remembers_choice(manager: ProfileManager):
    """Выбор запоминает кнопка, а не Cancel, и окно, где переключателей нет, его не стирает."""
    used = add_profile(manager, name='Shop', proxy_url=SESSION_URL)
    fresh = manager.store.save_profile(Profile(name='Fresh', browser=BrowserKind.ABS))
    actions = FingerprintActions(GuiState(manager))

    async def open_dialog(profile: Profile) -> RenewDialog:
        user.find(f'Open {profile.name}').click()
        await asyncio.sleep(0.2)

        return RenewDialog(user)

    def show_page():
        for profile in (used, fresh):
            ui.button(f'Open {profile.name}', on_click=partial(actions.show_renew, [profile.profile_id]))

    async with user_simulation(show_page) as user:
        await user.open('/')
        for button in ('Cancel', 'Change fingerprint'):
            dialog = await open_dialog(used)
            assert dialog.switches == {'Also delete cookies and logins': False, 'Also take a new IP': True}
            await dialog.press('Also delete cookies and logins', 'Also take a new IP', button)
        dialog = await open_dialog(fresh)
        assert dialog.switches == {}
        await dialog.press('Change fingerprint')
    add_browser_data(store=manager.store, profile=used)
    actions = FingerprintActions(GuiState(ProfileManager(manager.store.data_path)))
    async with user_simulation(show_page) as user:
        await user.open('/')
        dialog = await open_dialog(used)
        assert dialog.switches == {'Also delete cookies and logins': True, 'Also take a new IP': False}


@pytest.mark.parametrize('text', [RESET_TEXT, RENEW_DELETED_TEXT, DELETE_TEXT, DELETE_ONE_TEXT])
def test_deletion_names_wallets(text: str):
    """С папкой браузера пропадают данные расширений, и кошелёк без фразы не вернуть: окно говорит о них до нажатия."""
    assert 'wallet' in text


@needs_posix
async def test_new_fingerprint_names_what_is_deleted(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """Удаление касается не каждого выбранного профиля и закрывает открытый браузер: окно говорит это до нажатия. Загруженные до первого запуска куки тоже удаляются."""
    used = add_profile(manager, name='Shop', proxy_url=None)
    fresh, imported = (
        manager.store.save_profile(Profile(name=name, browser=BrowserKind.ABS))
        for name in ('Fresh', 'Imported')
    )
    cookies_path = manager.store.determine_browser_path(imported) / COOKIE_FILES[0]
    cookies_path.parent.mkdir(parents=True)
    cookies_path.touch()
    monkeypatch.setattr(ProfileManager, 'is_running', lambda self, profile_id: profile_id == used.profile_id)
    actions = FingerprintActions(GuiState(manager))
    chosen_ids = [profile.profile_id for profile in (used, fresh, imported)]
    async with user_simulation(lambda: actions.show_renew(chosen_ids)) as user:
        await user.open('/')
        await user.should_see('Also delete cookies and logins of 2 profiles')
        await user.should_see(RENEW_RUNNING_TEXT)


@needs_posix
async def test_new_fingerprint_skips_deleted_profile(manager: ProfileManager):
    """Один из выбранных профилей удалили в другом окне, пока вопрос открыт: остальные всё равно получают отпечаток."""
    shop, mail = (
        manager.store.save_profile(Profile(name=name, browser=BrowserKind.ABS))
        for name in ('Shop', 'Mail')
    )
    seed = mail.seed
    actions = FingerprintActions(GuiState(manager))
    async with user_simulation(lambda: actions.show_renew([shop.profile_id, mail.profile_id])) as user:
        await user.open('/')
        await manager.delete_profile(shop.profile_id)
        user.find('Change fingerprint').click()
        await wait_until(lambda: manager.store.get_profile(mail.profile_id).seed != seed, 'Отпечаток не сменился')


def test_summary_seed_off_says_real_device(manager: ProfileManager):
    """С seed off abs не берёт отпечаток: строк устройства нет, а причина написана."""
    summary = FingerprintSummarizer(manager).summarize(Profile(
        name='Shop',
        browser=BrowserKind.ABS,
        fingerprint_platform=FingerprintPlatform.WINDOWS,
        fingerprint_config={'seed': 'off'},
    ))
    assert find_value(summary, 'Device') is None
    assert SEED_OFF_NOTE in list_notes(summary)


def test_summary_chrome_says_real_hardware(manager: ProfileManager, monkeypatch: pytest.MonkeyPatch):
    """У Google Chrome вместо строк устройства одно предложение: железо настоящее."""
    monkeypatch.setattr(time, 'tzname', ('CET', 'CEST'))
    summary = FingerprintSummarizer(manager).summarize(Profile(name='Mail', browser=BrowserKind.CHROME))
    assert find_value(summary, 'Device') is None
    assert list_notes(summary) == [REAL_HARDWARE_NOTE.format(browser='Chrome')]


@pytest.mark.parametrize(
    ('check', 'place', 'timezone'),
    [
        (ProxyCheck(is_ok=True, geo=BERLIN), 'Berlin, DE · 198.51.100.1', 'Europe/Berlin'),
        (None, None, None),
    ],
)
def test_summary_place_follows_proxy(
    manager: ProfileManager,
    check: ProxyCheck | None,
    place: str | None,
    timezone: str | None,
):
    """Место и часовой пояс берутся из проверки прокси, а до неё карточка их не выдумывает."""
    entry = manager.store.add_proxies(proxies=[manager.store.parser.parse(PROXY_URL)], tags=[])[0]
    if check:
        manager.store.save_proxy_check(proxy_id=entry.proxy_id, check=check)
    summary = FingerprintSummarizer(manager).summarize(Profile(name='Shop', proxy_id=entry.proxy_id))
    assert (find_value(summary, 'Location'), find_value(summary, 'Time zone')) == (place, timezone)
    assert (UNCHECKED_PLACE_NOTE in list_notes(summary)) is (check is None)


@pytest.mark.parametrize(
    ('proxy_url', 'abs_version', 'proxied_udp', 'webrtc'),
    [
        (PROXY_URL, '159.0.8154.113-5', None, '198.51.100.1'),
        (PROXY_URL, '159.0.8154.113-6', None, UNCHECKED_WEBRTC_TEXT),
        (PROXY_URL, '159.0.8154.113-6', True, '198.51.100.1'),
        (PROXY_URL, '159.0.8154.113-6', False, 'Shows no IP'),
        (SESSION_URL, '159.0.8154.113-6', None, 'Shows no IP'),
    ],
)
def test_webrtc_line_by_proxy(
    manager: ProfileManager,
    host_mac: Callable,
    proxy_url: str,
    abs_version: str,
    proxied_udp: bool | None,
    webrtc: str,
):
    """IP выхода в WebRTC виден через прокси с UDP или у старой abs. Есть ли у SOCKS5 UDP, до запуска никто не знает."""
    host_mac(abs_version=abs_version)
    plan = ChromeSetup(manager.store.settings).generate_plan(
        profile=Profile(name='Shop', browser=BrowserKind.ABS),
        user_data_dir=manager.store.data_path,
        proxy=manager.store.parser.parse(proxy_url),
        browser_proxy=proxy_url,
        geo=BERLIN,
        headless=False,
        cdp=False,
        extension_paths=[],
        proxied_udp=proxied_udp,
    )
    assert FingerprintSummarizer(manager).generate_webrtc_line(plan=plan, geo=BERLIN).value == webrtc


def test_summary_deleted_proxy_has_no_place(manager: ProfileManager):
    """Удалённый прокси не показывается как свой IP: профиль без него не стартует."""
    summary = FingerprintSummarizer(manager).summarize(Profile(name='Shop', proxy_id='gone1234'))
    assert find_value(summary, 'Location') is None


def test_summary_forbidden_own_ip_has_no_place(manager: ProfileManager):
    """Настройки закрыли свой IP: окно не обещает место этого компьютера, пока профиль сам его не разрешил."""
    manager.store.update_settings({'never_own_ip': True})
    summarizer = FingerprintSummarizer(manager)
    assert find_value(summarizer.summarize(Profile(name='Shop')), 'Location') is None
    assert find_value(summarizer.summarize(Profile(name='Shop', allows_own_ip=True)), 'Location')
