import asyncio
from collections.abc import AsyncIterator, Callable
from functools import partial
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from nicegui.testing import User
from nicegui.testing.user_simulation import user_simulation

from antidetect.browser import ChromeSetup
from antidetect.constants import ENGINE_UNSUPPORTED_TEXT
from antidetect.geo import GeoLookupError
from antidetect.gui.constants import TUNNEL_NEEDED_TEXT
from antidetect.gui.editor import ProfileEditor
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.proxies import ProxiesPage, ProxyPaste
from antidetect.gui.rows import RowGenerator
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Toast
from antidetect.launcher import Launcher
from antidetect.manager import ProfileManager
from antidetect.structures import (
    BrowserKind,
    EngineFile,
    Profile,
    Proxy,
    SubscriptionChange,
    utc_now,
)
from antidetect.subscription import SubscriptionError, Subscriptions
from antidetect.tunnel_engine import EngineInstallError, TunnelEngine
from antidetect.warm_up.structures import WarmUpPlan, WarmUpRun, WarmUpStatus
from tests.conftest import show_editor
from tests.test_gui_cookies import wait_for
from tests.test_links import WIREGUARD_FILE

SERVER_LINK = 'trojan://s3cret@203.0.113.7:443?security=tls&sni=a.example#Berlin'
SUBSCRIPTION_URL = 'https://sub.example/s/k3y'


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> GuiState:
    """Состояние окна на компьютере, для которого есть сборка движка, но она ещё не скачана."""
    file = EngineFile(name='mihomo.gz', size_bytes=23_000_000, sha256='')
    monkeypatch.setattr(TunnelEngine, 'file', file)

    return GuiState(ProfileManager(tmp_path))


@pytest.fixture
def checked_ids(state: GuiState, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Прокси, которые окно проверило, сами проверки не ходят в сеть."""
    proxy_ids: list[str] = []

    async def check_proxy(_: ProfileManager, proxy_id: str):
        proxy_ids.append(proxy_id)

        return state.manager.store.get_proxy(proxy_id)

    monkeypatch.setattr(ProfileManager, 'check_proxy', check_proxy)

    return proxy_ids


@pytest.fixture
def toasts(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Сообщения, которые увидел человек."""
    texts: list[str] = []
    monkeypatch.setattr(Toast, 'show', texts.append)
    monkeypatch.setattr(Toast, 'error', texts.append)

    return texts


@pytest.fixture
def install(monkeypatch: pytest.MonkeyPatch) -> Callable[[Exception | None], asyncio.Event]:
    """Загрузка движка, которая ждёт разрешения закончиться, удачно или с ошибкой."""

    def set_up(error: Exception | None = None) -> asyncio.Event:
        finish = asyncio.Event()

        async def run(engine: TunnelEngine):
            engine.progress.done_bytes = 10_000_000
            await finish.wait()
            if error:
                raise error

            engine.folder_path.mkdir(parents=True)
            engine.path.write_bytes(b'program')

        monkeypatch.setattr(TunnelEngine, 'install', run)

        return finish

    return set_up


def add_servers(state: GuiState, *lines: str) -> list[str]:
    """Сохранённые прокси из вставленных строк."""
    store = state.manager.store
    entries = store.add_pasted(pasted=store.parser.parse_lines('\n'.join(lines))[0], tags=[])

    return [entry.proxy_id for entry in entries]


@pytest.fixture
async def opened(state: GuiState, toasts: list[str]) -> AsyncIterator[tuple[ProxiesPage, User]]:
    """Открытая страница прокси с одной ссылкой и одним обычным прокси."""
    add_servers(state, SERVER_LINK, '203.0.113.9:8080')
    page = ProxiesPage(state=state, open_profiles=lambda: None)
    async with user_simulation(page.render) as user:
        await user.open('/')
        yield page, user


async def test_download_is_offered_and_checks_links(
    state: GuiState,
    opened: tuple[ProxiesPage, User],
    checked_ids: list[str],
    install: Callable,
):
    """Есть ссылка, а движка нет: страница предлагает загрузку, показывает её ход и потом сама проверяет ссылку."""
    page, user = opened
    finish = install()
    notice = page.tunnel_notice
    assert notice.box.visible
    user.find('Download, 23 MB').click()
    await wait_for(lambda: state.tunnel.download)
    notice.refresh()
    assert (notice.offer_line.visible, notice.progress_box.visible) == (False, True)
    assert notice.progress_label.text == 'Downloading Mihomo, 10 of 23 MB'
    finish.set()
    await wait_for(lambda: checked_ids)
    notice.refresh()
    assert not notice.box.visible
    assert checked_ids == [add_servers(state, SERVER_LINK)[0]]


async def test_failed_download_can_be_repeated(state: GuiState, opened: tuple[ProxiesPage, User], install: Callable):
    """Загрузка не удалась: причина под кнопкой, кнопка снова на месте."""
    page, user = opened
    install(EngineInstallError('GitHub is not reachable, check the internet')).set()
    user.find('Download, 23 MB').click()
    await wait_for(lambda: state.tunnel.error)
    page.tunnel_notice.refresh()
    assert page.tunnel_notice.offer_line.visible
    assert page.tunnel_notice.error_label.text == 'GitHub is not reachable, check the internet. Try again.'


async def test_stopped_download_offers_again(state: GuiState, opened: tuple[ProxiesPage, User], install: Callable):
    """Загрузку остановили: без ошибки, кнопка снова на месте."""
    page, user = opened
    install()
    user.find('Download, 23 MB').click()
    await wait_for(lambda: state.tunnel.download)
    state.tunnel.stop()
    await wait_for(lambda: not state.tunnel.download)
    page.tunnel_notice.refresh()
    assert page.tunnel_notice.offer_line.visible
    assert not page.tunnel_notice.error_label.visible


async def test_check_all_leaves_waiting_links(opened: tuple[ProxiesPage, User], checked_ids: list[str], state: GuiState):
    """Проверка всех без движка: обычные прокси проверены, ссылка не названа мёртвой."""
    page, _ = opened
    await page._check_all()
    assert checked_ids == [add_servers(state, '203.0.113.9:8080')[0]]


async def test_plain_proxies_offer_nothing(state: GuiState):
    """Человеку без ссылок страница про движок не говорит."""
    add_servers(state, '203.0.113.9:8080')
    page = ProxiesPage(state=state, open_profiles=lambda: None)
    async with user_simulation(page.render) as user:
        await user.open('/')
        assert not page.tunnel_notice.box.visible
        assert not page.update_button.visible


async def test_row_hides_keys(state: GuiState, opened: tuple[ProxiesPage, User]):
    """В строке ссылки видны её вид, сервер и имя, ключ только у кнопки копирования."""
    page, _ = opened
    [row] = [row for row in page.table.rows if row['label'] == 'Berlin']
    assert (row['host'], row['details'], row['copy_hint']) == ('203.0.113.7:443', 'trojan', 'Copy the link with its key')
    assert 's3cret' not in str({name: value for name, value in row.items() if name != 'proxy_url'})


@pytest.mark.parametrize('error', [None, SubscriptionError('sub.example does not answer')])
async def test_subscription_is_pasted_like_proxies(
    state: GuiState,
    opened: tuple[ProxiesPage, User],
    toasts: list[str],
    monkeypatch: pytest.MonkeyPatch,
    error: Exception | None,
):
    """Адрес подписки вставлен рядом с прокси: серверы загружены, а при ошибке текст и причина остаются на месте."""
    change = SubscriptionChange(added_ids=[], changed_ids=[], removed_count=0, left_ids=[])
    load = AsyncMock(return_value=change, side_effect=error)
    monkeypatch.setattr(Subscriptions, 'load', load)
    page, _ = opened
    text = f'203.0.113.10:8080\n{SUBSCRIPTION_URL}'
    with page.table:
        paste = ProxyPaste(page)
        paste.render()
        paste.form.check_after_add = False
        paste.area.set_value(text)
        assert paste.exits_label.text == 'sub.example: the app loads all servers of this subscription.'
        assert not paste.bad_label.text
        await paste._add()
    load.assert_awaited_once_with(url=SUBSCRIPTION_URL, tags=[])
    assert paste.area.value == (text if error else '')
    assert paste.bad_label.text == ('sub.example does not answer.' if error else '')
    assert toasts == ([] if error else ['sub.example: added 0 servers.'])
    assert paste.add_button.enabled is bool(error)


@pytest.mark.parametrize(('removed_count', 'text'), [
    (0, 'The servers have not changed.'),
    (2, 'Servers updated: 0 new, 0 changed, 2 removed.'),
])
async def test_update_says_what_changed(
    state: GuiState,
    opened: tuple[ProxiesPage, User],
    toasts: list[str],
    checked_ids: list[str],
    monkeypatch: pytest.MonkeyPatch,
    removed_count: int,
    text: str,
):
    """Обновление подписок одной кнопкой: сказано, что изменилось и какие занятые серверы пропали."""
    page, user = opened
    store = state.manager.store
    pasted = store.parser.parse_lines('trojan://a@203.0.113.8:443#Paris')[0]
    [paris] = store.take_subscription(url=SUBSCRIPTION_URL, servers=pasted, tags=[]).added_ids
    page.refresh()
    assert page.update_button.visible
    change = SubscriptionChange(added_ids=[], changed_ids=[], removed_count=removed_count, left_ids=[paris])
    monkeypatch.setattr(Subscriptions, 'load', AsyncMock(return_value=change))
    user.find('Update servers').click()
    await wait_for(lambda: toasts)
    assert toasts == [f'{text} Not in the subscription any more, but profiles use them: Paris.']


async def test_wireguard_file_goes_into_profile(state: GuiState, checked_ids: list[str]):
    """В поле профиля вставлен целый файл WireGuard: он сохранён и выбран, под полем предложена загрузка."""
    profile = state.manager.store.save_profile(Profile(name='Shop'))
    editor = ProfileEditor(state=state, starter=ProfileStarter(state), on_created=lambda profile_id: None)
    async with user_simulation(partial(show_editor, editor, profile.profile_id)) as user:
        await user.open('/')
        await user.should_not_see('Download, 23 MB')
        with user:
            editor.proxy_field._mark_paste(line_count=1, wireguard_text=WIREGUARD_FILE.strip())
        assert not editor.proxy_field.paste_input.value
        await user.should_see('Download, 23 MB')
        editor._close()
    [entry] = state.manager.store.list_proxies()
    assert state.manager.store.get_profile(profile.profile_id).proxy_id == entry.proxy_id
    assert state.manager.store.parse_proxy(entry).masked == 'wireguard://***@203.0.113.7:51820'


@pytest.fixture
def profiles(state: GuiState, monkeypatch: pytest.MonkeyPatch) -> list[Profile]:
    """Два профиля на одной ссылке, браузер у них есть. С движком запуск доходит до браузера и там кончается."""
    monkeypatch.setattr(ChromeSetup, 'check_browser', lambda self, browser: None)
    take_tunnel = Launcher._take_tunnel

    async def stop_with_engine(proxy: Proxy | None) -> object:
        if TunnelEngine().is_installed:
            raise OSError('went on')

        return await take_tunnel(proxy)

    monkeypatch.setattr(Launcher, '_take_tunnel', staticmethod(stop_with_engine))
    [server_id] = add_servers(state, SERVER_LINK)

    return [
        state.manager.store.save_profile(Profile(name=name, browser=BrowserKind.CHROME, proxy_id=server_id))
        for name in ('Shop', 'Mail')
    ]


def make_row(state: GuiState, profile: Profile) -> dict:
    """Строка профиля в таблице."""
    return RowGenerator(state).generate_profile_row(profile=profile, new_profile_id=None)


async def test_row_downloads_and_opens_profile(state: GuiState, profiles: list[Profile], install: Callable):
    """Движка нет: в строке кнопка загрузки без команды. После неё видно ход, и профиль открывается сам."""
    shop, mail = profiles
    starter = ProfileStarter(state)
    for profile in profiles:
        assert not await starter.start(profile.profile_id)
        row = make_row(state, profile)
        assert (row['reason'], row['tunnel_title']) == (TUNNEL_NEEDED_TEXT, 'Download, 23 MB')
    finish = install()
    opening = asyncio.create_task(starter.start_with_tunnel(shop.profile_id))
    await wait_for(lambda: shop.profile_id in state.waiting_profile_ids)
    for profile in profiles:
        row = make_row(state, profile)
        assert 'Downloading Mihomo, 10 of 23 MB' in (row.get('state_note'), row['place_note'])
        assert not row.get('tunnel_title')
    finish.set()
    await opening
    assert state.find_problem(shop.profile_id) == 'went on'
    assert state.find_problem(mail.profile_id) == ''
    assert make_row(state, mail)['state_text'] == 'Never started'


async def test_start_waits_for_running_download(state: GuiState, profiles: list[Profile], install: Callable):
    """Загрузка уже идёт, её начали на странице прокси: второй профиль ждёт её, а не отказывает. Stop в строке отменяет запуск."""
    shop, mail = profiles
    finish = install()
    starter = ProfileStarter(state)
    state.tunnel.begin()
    starts = [asyncio.create_task(starter.start(profile.profile_id)) for profile in profiles]
    await wait_for(lambda: len(state.waiting_profile_ids) == 2)
    await starter.stop(mail.profile_id)
    finish.set()
    await asyncio.gather(*starts)
    assert state.find_problem(shop.profile_id) == 'went on'
    assert state.find_problem(mail.profile_id) == ''


@pytest.mark.parametrize('is_browser', [False, True])
async def test_proxy_taken_while_download_runs(
    state: GuiState,
    profiles: list[Profile],
    install: Callable,
    monkeypatch: pytest.MonkeyPatch,
    is_browser: bool,
):
    """Прокси убрали, пока качается браузер или движок: после загрузки профиль не открывается сам со своим IP."""
    shop, _ = profiles
    finish = install()
    if is_browser:
        monkeypatch.setattr(state, 'is_download_needed', lambda _: True)
        monkeypatch.setattr(state, 'ensure_browser', lambda _: finish.wait())
    else:
        state.tunnel.begin()
    launch = AsyncMock()
    monkeypatch.setattr(Launcher, 'launch', launch)
    opening = asyncio.create_task(ProfileStarter(state).start(shop.profile_id))
    await wait_for(lambda: shop.profile_id in state.waiting_profile_ids)
    state.manager.store.update_profile(shop.profile_id, {'proxy_id': None})
    finish.set()
    await opening
    launch.assert_not_awaited()


async def test_row_repeats_failed_download(state: GuiState, profiles: list[Profile], install: Callable):
    """Загрузка не удалась: в строке причина, и кнопка снова на месте."""
    shop, _ = profiles
    starter = ProfileStarter(state)
    await starter.start(shop.profile_id)
    install(EngineInstallError('GitHub is not reachable, check the internet')).set()
    await starter.start_with_tunnel(shop.profile_id)
    row = make_row(state, shop)
    assert row['reason'] == 'GitHub is not reachable, check the internet. Try again.'
    assert row['tunnel_title'] == 'Download, 23 MB'


async def test_command_stays_for_scripts(state: GuiState, profiles: list[Profile]):
    """Скрипту, API и командной строке ошибка называет команду."""
    with pytest.raises(GeoLookupError, match='or run: antidetect tunnel install'):
        await state.manager.start(profiles[0].profile_id)


async def test_download_after_warm_up_opens_no_window(state: GuiState, profiles: list[Profile], install: Callable):
    """Без движка не удался прогрев: кнопка в строке та же, но сама окно профиля не открывает."""
    shop, _ = profiles
    run = WarmUpRun(
        profile_id=shop.profile_id,
        profile_name=shop.name,
        plan=WarmUpPlan(),
        status=WarmUpStatus.FAILED,
        reason=state.tunnel.missing_text,
        ended_at=utc_now(),
    )
    state.warm_up.run_by_profile[shop.profile_id] = run
    assert make_row(state, shop)['tunnel_title'] == 'Download, 23 MB'
    install().set()
    await ProfileStarter(state).start_with_tunnel(shop.profile_id)
    await wait_for(lambda: state.tunnel.engine.is_installed)
    assert not state.waiting_profile_ids
    assert make_row(state, shop)['state_text'] == 'Never started'


async def test_unsupported_computer_gets_no_button(state: GuiState, profiles: list[Profile], monkeypatch: pytest.MonkeyPatch):
    """Для процессора нет сборки: в строке причина, кнопки нет."""
    monkeypatch.setattr(TunnelEngine, 'file', None)
    await ProfileStarter(state).start(profiles[0].profile_id)
    row = make_row(state, profiles[0])
    assert (row['state_text'], row['state_note']) == ('Did not open', ENGINE_UNSUPPORTED_TEXT)
    assert not row.get('tunnel_title')
