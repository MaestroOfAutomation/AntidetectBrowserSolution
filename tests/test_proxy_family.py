import asyncio
import json
from pathlib import Path

import pytest

from antidetect.proxy_family import ProxyFamilies
from antidetect.store import ProxyPortsTakenError
from antidetect.structures import ExitFailure, FamilyKind, Profile
from tests.family_tools import add_children, add_parent, list_ips, make_families, make_parent
from tests.provider_proxy import ProviderProxy

OXYLABS_LINE = 'customer-bob:secret@pr.oxylabs.io:7777'


@pytest.fixture
def families(tmp_path: Path) -> ProxyFamilies:
    """Прокси со своими профилями на пустой папке."""
    return make_families(tmp_path)


def add_profiles(families: ProxyFamilies, count: int, **fields) -> list[Profile]:
    """Профили без раздачи прокси."""
    first = len(families.store.profile_by_id) + 1

    return [
        families.store.save_profile(Profile(name=f'Shop {index}', **fields))
        for index in range(first, first + count)
    ]


@pytest.mark.parametrize(
    ('line', 'kind', 'exit_count'),
    [
        ('proxy.example:10000-10099:bob:secret', FamilyKind.PORTS, 100),
        ('http://bob:secret@proxy.example:10000-10002', FamilyKind.PORTS, 3),
        ('http://customer-bob:secret@pr.oxylabs.io:7777', FamilyKind.SESSION, None),
        ('http://customer-bob-sessid-mine1:secret@pr.oxylabs.io:7777', FamilyKind.SESSION, None),
        ('http://bob-session-mine1234:secret@proxy.example:8080', FamilyKind.SESSION, None),
        ('http://bob-us-3:secret@p.webshare.io:80', FamilyKind.SINGLE, 1),
        ('proxy.example:8080:bob:secret', FamilyKind.SINGLE, 1),
        ('proxy.example:8080:bob:secret https://modem.example/change?key=token', FamilyKind.ROTATION, None),
        ('proxy.example:8080:bob:secret[https://modem.example/change?key=token]', FamilyKind.ROTATION, None),
    ],
)
def test_pasted_line_tells_kind(families: ProxyFamilies, line: str, kind: FamilyKind, exit_count: int | None):
    """Вид родителя и число выходов видны по вставленной строке."""
    entry = add_parent(families, line)
    assert families.determine_kind(entry) is kind
    assert families.count_free_exits(entry) == exit_count


def test_old_files_give_children(tmp_path: Path):
    """Файлы прошлых версий читаются без изменений: у прокси есть ребёнок без адреса."""
    (tmp_path / 'profiles' / 'abc').mkdir(parents=True)
    (tmp_path / 'profiles' / 'abc' / 'profile.json').write_text(
        json.dumps({'profile_id': 'abc', 'name': 'Old', 'proxy_id': 'p1'}),
    )
    old_proxies = json.dumps([{'proxy_id': 'p1', 'url': 'http://customer-bob:pw@pr.oxylabs.io:7777'}])
    (tmp_path / 'proxies.json').write_text(old_proxies)
    children = make_families(tmp_path).list_children('p1')
    assert [(child.profile_name, child.ip, child.is_alive) for child in children] == [('Old', None, None)]
    assert (tmp_path / 'proxies.json').read_text() == old_proxies


@pytest.mark.parametrize('kind', [FamilyKind.SESSION, FamilyKind.PORTS])
async def test_children_get_own_exits(families: ProxyFamilies, provider: ProviderProxy, kind: FamilyKind):
    """Три профиля одного прокси получают три адреса без правки прокси, и адреса остаются при них."""
    entry = await make_parent(families, provider, kind)
    add_children(families, entry, count=3)
    children = await families.check_children(entry.proxy_id)
    assert [child.ip for child in await families.check_children(entry.proxy_id)] == [child.ip for child in children]
    assert len({child.ip for child in children}) == 3
    assert [child.country_code for child in children] == ['DE'] * 3
    assert all(child.is_alive and not child.error and not child.changed_at for child in children)
    keys = [child.port if kind is FamilyKind.PORTS else child.session_id for child in children]
    assert all(keys)
    assert len(set(keys)) == 3


async def test_check_before_first_start(families: ProxyFamilies, provider: ProviderProxy):
    """Профили ни разу не запускались: проверка даёт каждому свой порт, а не один и тот же на всех."""
    entry = await make_parent(families, provider, FamilyKind.PORTS)
    add_profiles(families, count=3, proxy_id=entry.proxy_id)
    children = await families.check_children(entry.proxy_id)
    assert len({child.port for child in children}) == 3
    assert not any(child.error for child in children)


async def test_child_without_port_is_named(families: ProxyFamilies, provider: ProviderProxy):
    """Профилей больше, чем портов: лишний не проверяется через чужой порт, а говорит, что портов нет."""
    ports = await provider.start_ports(2)
    entry = add_parent(families, f'127.0.0.1:{ports.start}-{ports.stop - 1}:bob:secret')
    add_profiles(families, count=3, proxy_id=entry.proxy_id)
    children = await families.check_children(entry.proxy_id)
    assert [child.ip is None for child in children] == [False, False, True]
    assert children[2].port is None
    assert 'Every port' in children[2].error
    assert len({request.exit_ip for request in provider.requests}) == 2


def test_same_ip_is_found_by_profile(families: ProxyFamilies):
    """Один адрес у двух профилей с одинаковым именем (папку скопировали руками) тоже виден."""
    entry = add_parent(families, OXYLABS_LINE)
    for profile in add_children(families, entry, count=2):
        login = families.sticky.determine_login(profile)
        families.store.update_profile(profile_id=profile.profile_id, changes={'sticky_exit': {
            'login_id': families.sticky.builder.determine_login_id(proxy=login.proxy, key=profile.sticky_key),
            'geo': {'ip': '203.0.113.7', 'country_code': 'DE', 'timezone': 'Europe/Berlin'},
        }})
        families.store.get_profile(profile.profile_id).name = 'Shop'
    errors = [child.error for child in families.list_children(entry.proxy_id)]
    assert not errors[0]
    assert 'has the same IP' in errors[1]


async def test_socks_login_refused(families: ProxyFamilies, provider: ProviderProxy):
    """SOCKS5 не присылает кода отказа, но неверный логин всё равно назван логином."""
    entry = add_parent(families, f'socks5://bob:wrong-pass@127.0.0.1:{provider.port}')
    checked = await families.manager.check_proxy(entry.proxy_id)
    assert checked.check.failure is ExitFailure.BAD_LOGIN


async def test_single_proxy_has_one_ip(families: ProxyFamilies, provider: ProviderProxy):
    """Одиночный прокси: у всех профилей один адрес, и это не ошибка."""
    provider.is_modem = True
    entry = await make_parent(families, provider, FamilyKind.SINGLE)
    add_children(families, entry, count=2)
    await families.check_children(entry.proxy_id)
    assert len(set(list_ips(families, entry))) == 1
    assert not any(child.error for child in families.list_children(entry.proxy_id))


async def test_check_children_a_few_at_once(families: ProxyFamilies, provider: ProviderProxy):
    """Проверка всех детей: предел одновременных соблюдён, мёртвый и сидящий на чужом адресе помечены."""
    entry = await make_parent(families, provider, FamilyKind.SESSION)
    profiles = add_children(families, entry, count=6)
    provider.stock = ['203.0.113.11', '203.0.113.12', '203.0.113.13', '203.0.113.14', '203.0.113.11']
    provider.dead_sessions.add(families.get_child(profiles[5].profile_id).session_id)
    running: list[int] = []
    check_proxy = families.manager.locator.check_proxy
    active = 0

    async def count_check(proxy):
        nonlocal active
        active += 1
        running.append(active)
        await asyncio.sleep(0.01)
        try:
            return await check_proxy(proxy)
        finally:
            active -= 1

    families.manager.locator.check_proxy = count_check
    families.check_semaphore = asyncio.Semaphore(2)
    children = await families.check_children(entry.proxy_id)
    assert max(running) == 2
    assert [child.is_alive for child in children] == [True] * 5 + [False]
    assert sum('has the same IP' in child.error for child in children) == 1
    assert all(child.checked_at for child in children)


async def test_check_of_too_many_children_repeats(families: ProxyFamilies, provider: ProviderProxy):
    """Провайдер отказал лишним одновременным проверкам: их повторяют, а не считают детей мёртвыми."""
    provider.session_limit = 2
    provider.session_idle_s = 0.03
    families.check_limit = 100  # занятый раннер проверяет дольше паузы, пяти попыток ему мало
    entry = await make_parent(families, provider, FamilyKind.SESSION)
    add_children(families, entry, count=5)
    children = await families.check_children(entry.proxy_id)
    assert [child.is_alive for child in children] == [True] * 5


@pytest.mark.parametrize(
    ('lines', 'expected'),
    [
        (['203.0.113.7:8080:bob:secret', '203.0.113.8:8080:bob:secret'], [0, 1, 0, 1, 0]),
        (['203.0.113.7:10000-10001:bob:secret'], [0, 0]),
        (['203.0.113.7:10000-10001:bob:secret', 'customer-bob:secret@pr.oxylabs.io:7777'], [0, 1, 0, 1, 1]),
    ],
)
def test_proxies_shared_among_profiles(families: ProxyFamilies, lines: list[str], expected: list[int]):
    """Прокси раздаются по очереди, диапазон — пока есть порты, и каждый получил свой порт или сессию."""
    entries = [add_parent(families, line) for line in lines]
    profiles = add_profiles(families, count=5)
    proxy_by_profile = families.share(proxy_ids=[entry.proxy_id for entry in entries], profiles=profiles)
    given = [profile.profile_id for profile in profiles[:len(expected)]]
    assert proxy_by_profile == {
        profile_id: entries[index].proxy_id
        for profile_id, index in zip(given, expected, strict=True)
    }
    families.assign(proxy_by_profile=proxy_by_profile, keep_one_ip=True)
    for entry in entries:
        children = families.list_children(entry.proxy_id)
        slots = {child.port or child.session_id for child in children}
        is_own = families.determine_kind(entry) in (FamilyKind.PORTS, FamilyKind.SESSION)
        assert not is_own or len(slots) == len(children)


def test_share_leaves_owners_their_ports(families: ProxyFamilies):
    """У двух профилей порт уже есть: место они не занимают второй раз, остальным хватает свободных."""
    entry = add_parent(families, '203.0.113.7:10000-10003:bob:secret')
    owners = add_children(families, entry, count=2)
    old_ports = [profile.proxy_port for profile in owners]
    newcomers = add_profiles(families, count=3)
    proxy_by_profile = families.share(proxy_ids=[entry.proxy_id], profiles=[*newcomers[:1], *owners, *newcomers[1:]])
    assert set(proxy_by_profile) == {profile.profile_id for profile in [*owners, *newcomers[:2]]}
    families.assign(proxy_by_profile=proxy_by_profile, keep_one_ip=True)
    assert [families.store.get_profile(profile.profile_id).proxy_port for profile in owners] == old_ports
    assert families.count_free_exits(entry) == 0


def test_share_keeps_proxy_of_owner(families: ProxyFamilies):
    """Выбрано два прокси: у кого уже есть один из них, остаётся при своём."""
    first, second = (add_parent(families, line) for line in (OXYLABS_LINE, '203.0.113.8:8080:bob:secret'))
    owner = add_profiles(families, count=1, proxy_id=second.proxy_id)[0]
    newcomer = add_profiles(families, count=1)[0]
    assert families.share(proxy_ids=[first.proxy_id, second.proxy_id], profiles=[owner, newcomer]) == {
        owner.profile_id: second.proxy_id,
        newcomer.profile_id: first.proxy_id,
    }


@pytest.mark.parametrize(
    ('was_on', 'keep_one_ip', 'is_on'),
    [(False, False, False), (False, True, True), (True, False, False)],
)
def test_switch_goes_on_only_when_asked(families: ProxyFamilies, was_on: bool, keep_one_ip: bool, is_on: bool):
    """У профиля после раздачи тот «Keep one IP», который показал вопрос, что бы ни было раньше."""
    entry = add_parent(families, OXYLABS_LINE)
    profile = add_profiles(families, count=1, sticky_session=was_on)[0]
    families.assign(proxy_by_profile={profile.profile_id: entry.proxy_id}, keep_one_ip=keep_one_ip)
    given = families.store.get_profile(profile.profile_id)
    assert (given.proxy_id, given.sticky_session) == (entry.proxy_id, is_on)


def test_port_is_given_without_switch(families: ProxyFamilies):
    """Диапазону портов переключатель не нужен: порт даётся сразу."""
    entry = add_parent(families, '203.0.113.7:10000-10003:bob:secret')
    profile = add_profiles(families, count=1)[0]
    families.assign(proxy_by_profile={profile.profile_id: entry.proxy_id}, keep_one_ip=False)
    given = families.store.get_profile(profile.profile_id)
    assert (given.proxy_port, given.sticky_session) == (10000, False)


def test_too_few_ports_change_nobody(families: ProxyFamilies):
    """Портов меньше, чем профилей: отказ до первой правки, все остались при своих прокси."""
    entry = add_parent(families, '203.0.113.7:10000-10001:bob:secret')
    profiles = add_profiles(families, count=3)
    with pytest.raises(ProxyPortsTakenError, match='Every port'):
        families.assign(
            proxy_by_profile={profile.profile_id: entry.proxy_id for profile in profiles},
            keep_one_ip=True,
        )
    assert not families.list_profiles(entry.proxy_id)
