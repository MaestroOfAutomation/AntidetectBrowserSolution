import asyncio
from collections.abc import Iterator
from pathlib import Path
from time import monotonic

import pytest
from loguru import logger

from antidetect.constants import REROUTE_S_BY_HOST
from antidetect.proxy_family import ProxyFamilies
from antidetect.sticky import ExitUnavailableError, StickySessionError
from antidetect.store import ProxyPortsTakenError, Store
from antidetect.structures import (
    ExitFailure,
    ExitOutcome,
    FamilyKind,
    GeoInfo,
    Profile,
    ProfileStatus,
    ProxyCheck,
    ProxyEntry,
)
from tests.family_tools import (
    TEMPLATE,
    add_children,
    add_parent,
    list_ips,
    make_families,
    make_parent,
    set_status,
)
from tests.provider_proxy import ProviderProxy

EXIT_FIELDS = {'proxy_id', 'proxy_port', 'sticky_exit', 'sticky_key', 'sticky_session'}
OWN_KINDS = [FamilyKind.SESSION, FamilyKind.PORTS]
OXYLABS_URL = 'http://customer-bob:secret@pr.oxylabs.io:7777'
PORTS_URL = 'http://bob:secret@203.0.113.7:10000-10003'


@pytest.fixture
def families(tmp_path: Path) -> ProxyFamilies:
    """Прокси со своими профилями на пустой папке."""
    return make_families(tmp_path)


@pytest.fixture
def log_lines() -> Iterator[list[str]]:
    """Строки журнала вместе со значениями."""
    lines: list[str] = []
    logger.enable('antidetect')
    sink_id = logger.add(lines.append, format='{message} {extra}')
    yield lines
    logger.remove(sink_id)
    logger.disable('antidetect')


async def make_family(
    families: ProxyFamilies,
    provider: ProviderProxy,
    kind: FamilyKind,
    count: int,
) -> tuple[ProxyEntry, list[Profile]]:
    """Общий прокси и профили, у которых уже есть проверенные адреса."""
    entry = await make_parent(families, provider, kind)
    profiles = add_children(families, entry, count=count)
    await families.check_children(entry.proxy_id)

    return entry, [families.store.get_profile(profile.profile_id) for profile in profiles]


def read_exit(families: ProxyFamilies, profile: Profile) -> dict:
    """Всё, от чего зависит адрес профиля."""
    return families.store.get_profile(profile.profile_id).model_dump(include=EXIT_FIELDS)


@pytest.mark.parametrize('kind', OWN_KINDS)
async def test_new_ip_for_one_child(families: ProxyFamilies, provider: ProviderProxy, kind: FamilyKind):
    """«Новый IP» меняет адрес одного профиля, соседи остаются при своих."""
    entry, profiles = await make_family(families, provider, kind, count=3)
    old_ips = list_ips(families, entry)
    child = await families.renew(profiles[0].profile_id)
    assert child.ip not in old_ips
    assert child.is_alive
    assert child.changed_at
    assert list_ips(families, entry) == [child.ip, *old_ips[1:]]


async def test_new_ip_comes_from_steady_home(
    families: ProxyFamilies, provider: ProviderProxy, monkeypatch: pytest.MonkeyPatch, log_lines: list[str],
):
    """Шлюз, который отдаёт сессии чужим домам: «Новый IP» сначала ищет дом и берёт его с первой попытки."""
    entry, (profile, _) = await make_family(families, provider, FamilyKind.SESSION, count=2)
    monkeypatch.setitem(REROUTE_S_BY_HOST, '127.0.0.1', 1.7)
    provider.address_count = 0
    provider.stock = [list_ips(families, entry)[1], '203.0.113.200', '203.0.113.201']
    child = await families.renew(profile.profile_id)
    assert child.ip == '203.0.113.200'
    assert not any('New exit does not fit' in line for line in log_lines)


@pytest.mark.parametrize('kind', OWN_KINDS)
async def test_new_ips_at_once_differ(families: ProxyFamilies, provider: ProviderProxy, kind: FamilyKind):
    """Три «Новых IP» одновременно: три разных новых адреса, а не один на двоих."""
    entry, profiles = await make_family(families, provider, kind, count=3)
    old_ips = list_ips(families, entry)
    # Провайдер раздаёт по два раза один адрес подряд.
    provider.stock = [f'203.0.113.{100 + index // 2}' for index in range(60)]
    await asyncio.gather(*(families.renew(profile.profile_id) for profile in profiles))
    assert len({*old_ips, *list_ips(families, entry)}) == 6


@pytest.mark.parametrize('kind', OWN_KINDS)
@pytest.mark.parametrize(
    ('refusal', 'failure', 'text', 'try_count'),
    [
        ((407, {}), ExitFailure.BAD_LOGIN, 'user and the password', 1),
        ((402, {}), ExitFailure.NO_TRAFFIC, 'traffic', 1),
        ((502, {'x-brd-err-code': 'client_10100'}), ExitFailure.NO_TRAFFIC, 'traffic', 1),
        ((429, {}), ExitFailure.TOO_MANY, 'fewer profiles', 5),
        ((502, {}), ExitFailure.DEAD, 'does not answer', 3),
        # Evomi и IPRoyal: устройство сессии ушло. Massive — 472 и 475. SOAX: id занят минуту назад.
        *(((status, {}), ExitFailure.DEAD, 'does not answer', 3) for status in (409, 410, 472, 475)),
    ],
)
async def test_failed_new_ip_keeps_old_one(
    families: ProxyFamilies,
    provider: ProviderProxy,
    kind: FamilyKind,
    refusal: tuple[int, dict[str, str]],
    failure: ExitFailure,
    text: str,
    try_count: int,
    log_lines: list[str],
):
    """Провайдер не дал новый адрес: причина своя у каждого отказа, старый адрес цел, пароля нигде нет."""
    entry, (profile, _) = await make_family(families, provider, kind, count=2)
    old_exit = read_exit(families, profile)
    old_ip = list_ips(families, entry)[0]
    provider.refusal = refusal
    with pytest.raises(ExitUnavailableError, match=text) as caught:
        await families.renew(profile.profile_id)
    assert caught.value.failure is failure
    assert f'Shop 1 keeps {old_ip}.' in str(caught.value)
    assert sum('New exit does not fit' in line for line in log_lines) == try_count
    assert read_exit(families, profile) == old_exit
    assert 'secret' not in f'{caught.value} {log_lines}'


async def test_silent_server_is_down(families: ProxyFamilies, provider: ProviderProxy):
    """Сервер прокси не принимает соединение: причина — адрес и порт, сессия профиля прежняя."""
    _, (profile,) = await make_family(families, provider, FamilyKind.SESSION, count=1)
    old_exit = read_exit(families, profile)
    provider.stop()
    with pytest.raises(ExitUnavailableError, match='address and port') as caught:
        await families.renew(profile.profile_id)
    assert caught.value.failure is ExitFailure.DOWN
    assert read_exit(families, profile) == old_exit


async def test_provider_runs_out_of_ips(families: ProxyFamilies, provider: ProviderProxy):
    """У провайдера три адреса на всех: четвёртого нет, профиль остаётся при своём и не садится на чужой."""
    provider.stock = [f'203.0.113.{index}' for index in (11, 12, 13)]
    entry, profiles = await make_family(families, provider, FamilyKind.SESSION, count=3)
    old_ips = list_ips(families, entry)
    assert set(old_ips) == set(provider.stock)
    with pytest.raises(ExitUnavailableError) as caught:
        await families.renew(profiles[0].profile_id)
    assert caught.value.failure in (ExitFailure.TAKEN, ExitFailure.NOT_CHANGED)
    assert list_ips(families, entry) == old_ips
    assert len(provider.requests) < 40


async def test_no_other_port(families: ProxyFamilies, provider: ProviderProxy):
    """Все порты диапазона розданы: отказ сразу, без единого запроса, порты прежние."""
    entry, profiles = await make_family(families, provider, FamilyKind.PORTS, count=8)
    ports = [profile.proxy_port for profile in profiles]
    provider.requests.clear()
    with pytest.raises(StickySessionError, match='Every other port'):
        await families.renew(profiles[0].profile_id)
    assert not provider.requests
    assert [child.port for child in families.list_children(entry.proxy_id)] == ports


async def test_dead_exit_is_replaced(families: ProxyFamilies, provider: ProviderProxy):
    """Устройство сессии замолчало: «Новый IP» даёт профилю другой живой выход того же прокси."""
    entry, (profile,) = await make_family(families, provider, FamilyKind.SESSION, count=1)
    old_child = families.get_child(profile.profile_id)
    provider.dead_sessions.add(old_child.session_id)
    assert not (await families.check_children(entry.proxy_id))[0].is_alive
    child = await families.renew(profile.profile_id)
    assert child.is_alive
    assert child.session_id != old_child.session_id
    assert child.ip != old_child.ip


@pytest.mark.parametrize('kind', OWN_KINDS)
async def test_failed_save_keeps_old_exit(
    families: ProxyFamilies,
    provider: ProviderProxy,
    monkeypatch: pytest.MonkeyPatch,
    kind: FamilyKind,
):
    """Диск полон: ошибка, а в памяти и в файле прежние ключ, порт и адрес, лишних файлов нет."""
    _, (profile,) = await make_family(families, provider, kind, count=1)
    old_exit = read_exit(families, profile)

    def refuse(*_):
        raise OSError(28, 'No space left on device')

    monkeypatch.setattr('antidetect.store.os.replace', refuse)
    with pytest.raises(OSError, match='No space'):
        await families.renew(profile.profile_id)
    monkeypatch.undo()
    data_path = families.store.data_path
    reread = Store(data_path)
    reread.load()
    assert read_exit(families, profile) == old_exit
    assert reread.get_profile(profile.profile_id).model_dump(include=EXIT_FIELDS) == old_exit
    assert not list(data_path.rglob('.tmp-*'))


async def test_start_does_not_wait_for_new_ip(
    families: ProxyFamilies,
    provider: ProviderProxy,
    monkeypatch: pytest.MonkeyPatch,
):
    """Провайдер отвечает долго: профиль тем временем запускается со старым адресом."""
    entry, (profile,) = await make_family(families, provider, FamilyKind.SESSION, count=1)
    old_ip = list_ips(families, entry)[0]
    is_open = asyncio.Event()
    check_proxy = families.manager.locator.check_proxy

    async def answer_late(proxy) -> ProxyCheck:
        await is_open.wait()

        return await check_proxy(proxy)

    monkeypatch.setattr(families.manager.locator, 'check_proxy', answer_late)
    renewal = asyncio.create_task(families.renew(profile.profile_id))
    await asyncio.sleep(0.01)
    claimed = families.sticky.claim_session(families.store.get_profile(profile.profile_id))
    assert families.sticky.determine_proxy(claimed)[1].ip == old_ip
    set_status(families, profile)
    is_open.set()
    child = await renewal
    assert child.ip != old_ip


async def test_proxy_change_stops_new_ip(
    families: ProxyFamilies,
    provider: ProviderProxy,
    monkeypatch: pytest.MonkeyPatch,
):
    """Пока искали новый адрес, профиль перевели на другой прокси: он там и остаётся."""
    _, (profile,) = await make_family(families, provider, FamilyKind.SESSION, count=1)
    other = add_parent(families, OXYLABS_URL)
    check_proxy = families.manager.locator.check_proxy

    async def move_and_check(proxy) -> ProxyCheck:
        families.store.update_profile(profile_id=profile.profile_id, changes={'proxy_id': other.proxy_id})

        return await check_proxy(proxy)

    monkeypatch.setattr(families.manager.locator, 'check_proxy', move_and_check)
    with pytest.raises(StickySessionError, match='changed meanwhile'):
        await families.renew(profile.profile_id)
    moved = families.store.get_profile(profile.profile_id)
    assert (moved.proxy_id, moved.sticky_key) == (other.proxy_id, profile.sticky_key)


@pytest.mark.parametrize('kind', OWN_KINDS)
async def test_late_check_leaves_new_ip(
    families: ProxyFamilies,
    provider: ProviderProxy,
    monkeypatch: pytest.MonkeyPatch,
    kind: FamilyKind,
):
    """Проверка началась до «Нового IP» и кончилась после: старый адрес не ложится на новую сессию."""
    _, (profile,) = await make_family(families, provider, kind, count=1)
    is_open = asyncio.Event()
    check_proxy = families.manager.locator.check_proxy

    async def answer_late(proxy) -> ProxyCheck:
        check = await check_proxy(proxy)
        await is_open.wait()

        return check

    monkeypatch.setattr(families.manager.locator, 'check_proxy', answer_late)
    late_check = asyncio.create_task(families.check_child(profile.profile_id))
    await asyncio.sleep(0.05)
    monkeypatch.undo()
    monkeypatch.setattr('antidetect.geo.GEO_SOURCE_URL_BY_NAME', {'ipwho.is': 'http://ipwho.is/'})
    child = await families.renew(profile.profile_id)
    is_open.set()
    await late_check
    assert families.get_child(profile.profile_id).ip == child.ip


async def test_modem_names_open_profiles(families: ProxyFamilies, provider: ProviderProxy):
    """
    Через модем работает сосед: «Новый IP» отказывает и называет его, ссылку никто не звал. С явным
    согласием адрес меняется, а собственное окно профиля ему не мешает.
    """
    entry, (first, second) = await make_family(families, provider, FamilyKind.ROTATION, count=2)
    set_status(families, second, ProfileStatus.STARTING)
    set_status(families, first)
    for attempt in (
        families.renew(first.profile_id),
        families.manager.renew_exit(first.profile_id),
        families.manager.rotate_proxy(entry.proxy_id, profile_id=first.profile_id),
    ):
        with pytest.raises(ExitUnavailableError, match='open profiles too: Shop 2') as caught:
            await attempt
        assert caught.value.failure is ExitFailure.BUSY
    assert not provider.link_statuses
    assert families.manager.list_open_profiles(entry.proxy_id) == [first, second]
    assert families.manager.list_open_profiles(entry.proxy_id, except_id=first.profile_id) == [second]
    old_ip = families.store.get_proxy(entry.proxy_id).check.geo.ip
    child = await families.renew(first.profile_id, with_open_profiles=True)
    assert child.ip != old_ip
    set_status(families, second, ProfileStatus.STOPPED)
    assert (await families.renew(first.profile_id)).ip not in (old_ip, child.ip)
    assert provider.link_statuses == [200, 200]


async def test_modem_old_ip_is_checked_first(families: ProxyFamilies, provider: ProviderProxy):
    """Модем сам сменил адрес после последней проверки: новым называется адрес после ссылки, а не этот."""
    entry, (profile,) = await make_family(families, provider, FamilyKind.ROTATION, count=1)
    provider.expire('modem')
    change_modem = provider.change_modem
    provider.change_modem = lambda: (200, {})
    with pytest.raises(ExitUnavailableError, match='does not change, it is still') as caught:
        await families.renew(profile.profile_id)
    assert caught.value.failure is ExitFailure.NOT_CHANGED
    provider.change_modem = change_modem
    own_ip = families.store.get_proxy(entry.proxy_id).check.geo.ip
    status = await families.manager.renew_exit(profile.profile_id)
    assert status.current_exit.ip != own_ip


async def test_modem_link_waits_after_429(families: ProxyFamilies, provider: ProviderProxy):
    """Ссылка ответила 429 с Retry-After: приложение ждёт этот срок и меняет адрес."""
    provider.change_interval_s = 1.0
    entry, _ = await make_family(families, provider, FamilyKind.ROTATION, count=1)
    await families.manager.rotate_proxy(entry.proxy_id)
    started_at = monotonic()
    await asyncio.gather(*(families.manager.rotate_proxy(entry.proxy_id) for _ in range(2)))
    assert provider.link_statuses.count(200) == 3
    # Часы Windows до Python 3.13 идут шагом 16 мс.
    assert monotonic() - started_at >= 1.9


@pytest.mark.parametrize(
    ('link', 'text'),
    [
        ('http://127.0.0.1:1/change?key=token', 'does not answer'),
        ('http://127.0.0.1:{port}/missing?key=token', 'answered 407'),
        ('http://[127.0.0.1/change?key=token', 'does not answer'),
    ],
)
async def test_broken_link_hides_token(
    families: ProxyFamilies,
    provider: ProviderProxy,
    log_lines: list[str],
    link: str,
    text: str,
):
    """Ссылка смены не работает: ошибка называет прокси, а ключа из ссылки нет ни в ней, ни в журнале."""
    provider.is_modem = True
    entry = add_parent(families, f'http://bob:secret@127.0.0.1:{provider.port}')
    families.store.update_proxy(proxy_id=entry.proxy_id, changes={'rotate_url': link.format(port=provider.port)})
    profile = add_children(families, entry, count=1)[0]
    with pytest.raises(ExitUnavailableError, match=text) as caught:
        await families.renew(profile.profile_id)
    assert caught.value.failure is ExitFailure.NOT_CHANGED
    assert 'token' not in f'{caught.value} {caught.value.__cause__} {log_lines}'


@pytest.mark.parametrize(
    ('line', 'is_on', 'text'),
    [
        ('203.0.113.7:8080:bob:secret', False, 'The app cannot change the IP of'),
        (OXYLABS_URL, False, 'Turn on "Keep one IP" of Shop first'),
        ('http://customer-bob-sessid-mine1:secret@pr.oxylabs.io:7777', True, 'its own session id'),
        (None, True, 'Pick a proxy first'),
    ],
)
async def test_new_ip_refused_with_reason(families: ProxyFamilies, line: str | None, is_on: bool, text: str):
    """Прокси не умеет давать новый адрес: отказ объясняет почему, в сеть никто не идёт."""
    proxy_id = add_parent(families, line).proxy_id if line else None
    profile = families.store.save_profile(Profile(name='Shop', proxy_id=proxy_id, sticky_session=is_on))
    with pytest.raises(StickySessionError, match=text):
        await families.manager.renew_exit(profile.profile_id)
    assert families.store.get_profile(profile.profile_id) == profile


async def test_new_ip_turns_switch_on_after_success(families: ProxyFamilies, provider: ProviderProxy):
    """«Новый IP» на странице прокси включает «Keep one IP», но только если адрес нашёлся."""
    entry = await make_parent(families, provider, FamilyKind.SESSION)
    profile = families.store.save_profile(Profile(name='Shop', proxy_id=entry.proxy_id))
    provider.refusal = (402, {})
    with pytest.raises(ExitUnavailableError):
        await families.renew(profile.profile_id)
    assert not families.store.get_profile(profile.profile_id).sticky_session
    provider.refusal = None
    assert (await families.renew(profile.profile_id)).is_alive
    assert families.store.get_profile(profile.profile_id).sticky_session


def make_geo(ip: str) -> GeoInfo:
    """Место адреса."""
    return GeoInfo(ip=ip, country_code='DE', timezone='Europe/Berlin')


def save_exit(families: ProxyFamilies, profile: Profile, ip: str):
    """Записывает адрес, как после запуска профиля."""
    families.sticky.save_check(
        profile_id=profile.profile_id,
        proxy=families.sticky.determine_login(profile).proxy,
        check=ProxyCheck(is_ok=True, geo=make_geo(ip)),
    )


async def test_two_programs_give_different_ports(tmp_path: Path):
    """
    GUI и скрипт открыли одну папку: порты, которые раздал скрипт, GUI не выдаёт ещё раз, а говорит, что
    свободных нет, и через чужой порт ничего не проверяет.
    """
    gui, script = make_families(tmp_path), make_families(tmp_path)
    entry = add_parent(gui, PORTS_URL)
    script.store.load()
    ports = [
        add_children(families, entry, count=1)[0].proxy_port
        for families in (gui, script, script, script)
    ]
    assert ports == [10000, 10001, 10002, 10003]
    late = gui.store.save_profile(Profile(name='Late', proxy_id=entry.proxy_id))
    check = await gui.sticky.check(late)
    assert not check.is_ok
    assert 'Every port' in check.error
    with pytest.raises(ProxyPortsTakenError):
        gui.sticky.claim_session(late)


async def test_port_taken_during_new_ip(tmp_path: Path, provider: ProviderProxy, monkeypatch: pytest.MonkeyPatch):
    """Пока «Новый IP» проверял порт, скрипт отдал его своему профилю: порт остаётся за скриптом."""
    gui, script = make_families(tmp_path), make_families(tmp_path)
    ports = await provider.start_ports(2)
    entry = add_parent(gui, f'127.0.0.1:{ports.start}-{ports.stop - 1}:bob:secret')
    profile = add_children(gui, entry, count=1)[0]
    script.store.load()
    check_proxy = gui.manager.locator.check_proxy
    given: list[Profile] = []

    async def take_and_check(proxy) -> ProxyCheck:
        given.extend(add_children(script, entry, count=1))

        return await check_proxy(proxy)

    monkeypatch.setattr(gui.manager.locator, 'check_proxy', take_and_check)
    with pytest.raises(ExitUnavailableError):
        await gui.renew(profile.profile_id)
    assert given[0].proxy_port == ports.start + 1
    assert gui.store.get_profile(profile.profile_id).proxy_port == ports.start


def test_owner_keeps_shared_port(families: ProxyFamilies):
    """Два профиля с одним портом: уходит тот, кто через него ещё не работал, кто бы ни стартовал первым."""
    entry = add_parent(families, PORTS_URL)
    owner, guest = add_children(families, entry, count=2)
    families.store.update_profile(profile_id=guest.profile_id, changes={'proxy_port': owner.proxy_port})
    save_exit(families, owner, '203.0.113.50')
    assert families.sticky.claim_session(families.store.get_profile(owner.profile_id)).proxy_port == owner.proxy_port
    assert families.sticky.claim_session(families.store.get_profile(guest.profile_id)).proxy_port != owner.proxy_port


def test_port_follows_proxy(families: ProxyFamilies):
    """Профиль ушёл на другой прокси и вернулся: порт на время свободен, а потом снова его."""
    entry = add_parent(families, PORTS_URL)
    other = add_parent(families, OXYLABS_URL)
    first, second = add_children(families, entry, count=2)
    save_exit(families, second, '203.0.113.50')
    moved = families.store.update_profile(profile_id=second.profile_id, changes={'proxy_id': other.proxy_id})
    assert moved.proxy_port is None
    assert families.count_free_exits(entry) == 3
    returned = families.store.update_profile(profile_id=second.profile_id, changes={'proxy_id': entry.proxy_id})
    assert families.sticky.claim_session(returned).proxy_port == second.proxy_port
    families.assign(proxy_by_profile={first.profile_id: entry.proxy_id}, keep_one_ip=False)
    assert families.store.get_profile(first.profile_id).proxy_port == first.proxy_port


@pytest.mark.parametrize('url', [OXYLABS_URL, PORTS_URL])
def test_clone_has_own_exit(families: ProxyFamilies, url: str):
    """Копия профиля на том же прокси получает свою сессию или свой порт."""
    entry = add_parent(families, url)
    source = add_children(families, entry, count=1)[0]
    save_exit(families, source, '203.0.113.50')
    clone = families.sticky.claim_session(families.store.clone_profile(source.profile_id))
    assert clone.proxy_id == entry.proxy_id
    assert clone.sticky_exit is None
    logins = [families.sticky.determine_login(profile).proxy for profile in (source, clone)]
    assert logins[0] != logins[1]


RESET_CASES = [
    (OXYLABS_URL, True, ExitOutcome.SESSION, {'sticky_key', 'sticky_exit'}),
    (PORTS_URL, False, ExitOutcome.PORT, {'proxy_port', 'sticky_exit'}),
    (OXYLABS_URL, False, ExitOutcome.OFF, set()),
    ('http://customer-bob-sessid-mine1:secret@pr.oxylabs.io:7777', True, ExitOutcome.OWN, set()),
    ('203.0.113.7:8080:bob:secret', False, ExitOutcome.SINGLE, set()),
    ('203.0.113.7:8080:bob:secret http://modem.example/change?key=token', False, ExitOutcome.LINK, set()),
    (None, False, ExitOutcome.NO_PROXY, set()),
]


@pytest.mark.parametrize(('line', 'is_on', 'outcome', 'changed'), RESET_CASES)
async def test_reset_gives_new_exit(
    families: ProxyFamilies,
    line: str | None,
    is_on: bool,
    outcome: ExitOutcome,
    changed: set[str],
):
    """
    Сброс данных меняет сессию или порт, а у остальных прокси не трогает ничего. Что будет, известно заранее,
    прокси при этом никто не спрашивает: любой выход из теста в сеть его уронит.
    """
    proxy_id = add_parent(families, line).proxy_id if line else None
    saved = families.store.save_profile(Profile(name='Shop', proxy_id=proxy_id, sticky_session=is_on))
    profile = families.sticky.claim_session(saved)
    if proxy_id:
        save_exit(families, profile, '203.0.113.50')
    old_exit = read_exit(families, profile)
    forecast = families.manager.exit_renewal.forecast([profile.profile_id])
    exit_change = await families.manager.reset_browser_data(profile.profile_id)
    new_exit = read_exit(families, profile)
    assert exit_change.outcome is outcome
    assert forecast.changes == [exit_change]
    assert forecast.text == exit_change.text
    assert exit_change.is_new is bool(changed)
    assert {name for name in EXIT_FIELDS if new_exit[name] != old_exit[name]} == changed
    assert 'secret' not in exit_change.text
    assert 'token' not in exit_change.text


@pytest.mark.parametrize('url', [OXYLABS_URL, PORTS_URL])
async def test_reset_can_keep_exit(families: ProxyFamilies, url: str):
    """Адрес просили оставить: данные удалены, сессия и порт прежние."""
    entry = add_parent(families, url)
    profile = add_children(families, entry, count=1)[0]
    save_exit(families, profile, '203.0.113.50')
    old_exit = read_exit(families, profile)
    exit_change = await families.manager.reset_browser_data(profile.profile_id, keep_exit=True)
    assert (exit_change.is_new, exit_change.outcome) == (False, ExitOutcome.KEPT)
    assert read_exit(families, profile) == old_exit


async def test_reset_of_many_leaves_neighbours(families: ProxyFamilies, provider: ProviderProxy):
    """Сброшены два профиля из четырёх: у них новые адреса, у соседей прежние, все четыре разные."""
    entry, profiles = await make_family(families, provider, FamilyKind.PORTS, count=4)
    old_ips = list_ips(families, entry)
    provider.requests.clear()
    await asyncio.gather(*(
        families.manager.reset_browser_data(profile.profile_id)
        for profile in profiles[:2]
    ))
    assert not provider.requests
    assert list_ips(families, entry) == [None, None, *old_ips[2:]]
    children = await families.check_children(entry.proxy_id)
    assert not {children[0].ip, children[1].ip} & set(old_ips)
    assert len({child.ip for child in children}) == 4


async def test_reset_without_free_port(families: ProxyFamilies):
    """Свободных портов нет: данные удаляются, порт остаётся, причина названа."""
    entry = add_parent(families, PORTS_URL)
    profiles = add_children(families, entry, count=4)
    exit_change = await families.manager.reset_browser_data(profiles[0].profile_id)
    assert exit_change.outcome is ExitOutcome.NO_PORT
    assert 'every other port' in exit_change.text
    assert families.store.get_profile(profiles[0].profile_id).proxy_port == profiles[0].proxy_port


async def test_reset_with_deleted_proxy(families: ProxyFamilies):
    """Прокси профиля удалён из списка: сброс всё равно проходит."""
    entry = add_parent(families, OXYLABS_URL)
    profile = add_children(families, entry, count=1)[0]
    families.store.delete_proxies([entry.proxy_id])
    exit_change = await families.manager.reset_browser_data(profile.profile_id)
    assert exit_change.outcome is ExitOutcome.PROXY_GONE


def test_forecast_for_many(families: ProxyFamilies):
    """Одна фраза на всех выбранных: у всех новый адрес, у части, ни у кого."""
    ports = add_children(families, add_parent(families, PORTS_URL), count=2)
    single = add_children(families, add_parent(families, '203.0.113.7:8080:bob:secret'), count=5)
    forecast = families.manager.exit_renewal.forecast

    def tell(*profiles: Profile) -> tuple[int, str]:
        exits = forecast([profile.profile_id for profile in profiles])

        return exits.new_count, exits.text

    assert tell(*ports) == (2, 'All 2 profiles get a new exit IP at their next start.')
    assert tell(*ports, *single) == (
        2,
        '2 of 7 profiles get a new exit IP at their next start. No change for Shop 3, Shop 4, Shop 5 and 2 more.',
    )
    assert tell(*single) == (0, tell(single[0])[1])


def test_automatic_ids_do_not_repeat(families: ProxyFamilies, monkeypatch: pytest.MonkeyPatch):
    """Новый ключ дал занятый id сессии (у Webshare их 6561): берётся следующий."""
    entry = add_parent(families, '203.0.113.7:8080:bob:secret', template=TEMPLATE)
    first, second = add_children(families, entry, count=2)
    keys = iter([first.sticky_key, 'fresh'])
    monkeypatch.setattr('antidetect.sticky.generate_sticky_key', lambda: next(keys))
    assert families.sticky.draw_key(second) == 'fresh'


async def test_program_with_open_browser_is_seen(families: ProxyFamilies, monkeypatch: pytest.MonkeyPatch):
    """Профиль открыт скриптом в другой программе: модем об этом знает и адрес не меняет."""
    entry = add_parent(families, '203.0.113.7:8080:bob:secret http://modem.example/change?key=token')
    first, second = add_children(families, entry, count=2)
    monkeypatch.setattr(
        'antidetect.manager.ChromeProcess.is_running',
        lambda process: second.profile_id in process.browser_path.parts,
    )
    with pytest.raises(ExitUnavailableError, match='Shop 2'):
        await families.manager.renew_exit(first.profile_id)
