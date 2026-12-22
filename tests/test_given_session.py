import json
from pathlib import Path

import pytest

from antidetect.exit_renewal import ExitRenewal
from antidetect.geo import GeoLocator, GeoLookupError
from antidetect.manager import ProfileManager
from antidetect.proxy import ProxyParser
from antidetect.proxy_family import ProxyFamilies
from antidetect.sticky import StickyLoginBuilder, StickySessionError
from antidetect.store import Store
from antidetect.structures import ExitOutcome, Profile, StickyState
from tests.provider_proxy import ProviderProxy
from tests.test_sticky import test_known_login_gets_session as known_logins

KEY = 'a' * 32
GIVEN_LINE = 'http://bob-country-us-session-mine1234-ttl-30:secret@proxy.example:8080'


def build(url: str, key: str = KEY):
    """Логин профиля, который меняет вставленный id на свой."""
    return StickyLoginBuilder().build(proxy=ProxyParser().parse(url), template=None, key=key, replaces_session=True)


def add_profile(store: Store, name: str, url: str = GIVEN_LINE, **fields) -> Profile:
    """Сохранённый профиль на прокси."""
    entry = store.add_proxies([ProxyParser().parse(url)], tags=[])[0]

    return store.save_profile(Profile(name=name, proxy_id=entry.proxy_id, **fields))


@pytest.fixture
def manager(tmp_path: Path) -> ProfileManager:
    """Менеджер с пустой папкой данных."""
    return ProfileManager(tmp_path)


@pytest.fixture(autouse=True)
def session_mark(provider: ProviderProxy):
    """Провайдер держит адрес и за своим id, и за вставленным."""
    provider.session_pattern = r'-(?:s|session)-([a-z0-9]+)'


@pytest.mark.parametrize(
    ('url', 'login'),
    [
        ('http://bob-session-mine1234:pw@proxy.example:80', ('bob-session-', '', 8, 'pw')),
        ('http://bob-country-us-sid-abcd1234-ttl-30:pw@proxy.example:80', ('bob-country-us-sid-', '-ttl-30', 8, 'pw')),
        ('http://bob-sessid-71261427:pw@proxy.example:80', ('bob-sessid-', '', 8, 'pw')),
        ('http://bob;session=ab12cd;country=us:pw@proxy.example:80', ('bob;session=', ';country=us', 6, 'pw')),
    ],
)
def test_given_id_is_replaced_in_place(url: str, login: tuple[str, str, int, str]):
    """Незнакомый провайдер: меняется только id той же длины, цифры остаются цифрами, остальное на месте."""
    start, end, length, password = login
    sticky = build(url)
    session_id = sticky.session_id
    assert (sticky.state, len(session_id)) == (StickyState.ACTIVE, length)
    assert (sticky.proxy.username, sticky.proxy.password) == (f'{start}{session_id}{end}', password)
    assert session_id not in url
    assert session_id.isdigit() or not url.rsplit('sessid-', maxsplit=1)[-1][:8].isdigit()


@pytest.mark.parametrize(
    'url',
    [
        'http://stateful-session-mine1234:pw@proxy.soax.com:1337',
        'http://c-us-ci-new_york-s-job1:pw@proxy.soax.com:1337',
        'http://customer-bob-sessid_similar_ip-mine1234:pw@pr.oxylabs.io:7777',
        'http://customer-bob-sessid_oneip-mine1234:pw@pr.oxylabs.io:7777',
        'http://user-bob-session_iplock-mine1234:pw@gate.decodo.com:7000',
        'http://brd-customer-c1-zone-z1-ip-203.0.113.5:pw@brd.superproxy.io:33335',
        'http://bob-us-3:pw@p.webshare.io:80',
        'http://bob-session-manager:pw@proxy.example:80',
        'http://bob_s_mine1234:pw@proxy.example:80',
        'http://bob-session-mine1234:pw-session-mine5678@proxy.example:80',
        'http://bob:pw@proxy.example:80',
    ],
)
def test_pinned_login_stays(url: str):
    """Закреплённый адрес, номер прокси, два id или слово вместо id: логин не меняется, даже когда профиль просит свой."""
    sticky = build(url)
    assert sticky.state is not StickyState.ACTIVE
    assert sticky.proxy == ProxyParser().parse(url)


@pytest.mark.parametrize('url', [case[0] for case in known_logins.pytestmark[0].args[1]])
def test_id_of_known_provider_is_found(url: str):
    """Логин с сессией из кабинета любого провайдера таблицы: другой профиль получает тот же логин со своим id."""
    builder = StickyLoginBuilder()
    first = builder.build(proxy=ProxyParser().parse(url), template=None, key=KEY)
    given = builder.find_given_session(first.proxy)
    if first.provider in ('Webshare', 'Kookeey'):
        assert given is None  # номер без слова: не отличить от номера прокси
        return

    assert given.session_id == first.session_id
    second = build(first.proxy.url, key='b' * 32)
    texts = [f'{login.proxy.username}:{login.proxy.password}' for login in (first, second)]
    assert len(second.session_id) == len(first.session_id)
    assert texts[0].replace(first.session_id, second.session_id) == texts[1]


def test_window_gives_address_to_first_only(manager: ProfileManager):
    """Окно раздаёт адрес с id трём профилям: первый выходит с ним как есть, остальные и клон первого — со своим id."""
    store = manager.store
    sticky = manager.sticky
    entry = store.add_proxies([ProxyParser().parse(GIVEN_LINE)], tags=[])[0]
    profiles = [store.save_profile(Profile(name=f'Shop {index}')) for index in range(3)]
    ProxyFamilies(manager).assign(
        proxy_by_profile={profile.profile_id: entry.proxy_id for profile in profiles},
        keep_one_ip=True,
    )
    ProxyFamilies(manager).clone_profile(profiles[0].profile_id)
    logins = [sticky.determine_login(profile) for profile in store.list_profiles()]
    assert sorted(login.state for login in logins) == [StickyState.ACTIVE] * 3 + [StickyState.OWN]
    assert logins[0].proxy == store.parse_proxy(entry)
    assert len({login.proxy for login in logins}) == 4


@pytest.mark.parametrize('sticky_session', [True, False])
@pytest.mark.parametrize('count', [1, 3])
def test_old_profiles_keep_given_login(tmp_path: Path, sticky_session: bool, count: int):
    """Профили 3.0.1 на адресе с id выходят с тем же логином после обновления, сколько бы их ни было."""
    for number in range(count):
        folder = tmp_path / 'profiles' / f'p{number}'
        folder.mkdir(parents=True)
        (folder / 'profile.json').write_text(json.dumps({
            'profile_id': f'p{number}',
            'name': f'Shop {number}',
            'proxy_id': 'x1',
            'sticky_session': sticky_session,
        }))
    (tmp_path / 'proxies.json').write_text(json.dumps([{'proxy_id': 'x1', 'url': GIVEN_LINE}]))
    manager = ProfileManager(tmp_path)
    for profile in manager.store.list_profiles():
        claimed = manager.sticky.claim_session(profile)
        login = manager.sticky.determine_login(claimed)
        assert login.proxy == ProxyParser().parse(GIVEN_LINE)
        assert login.state is (StickyState.OWN if sticky_session else StickyState.OFF)
        assert manager.sticky.keeps_ip(claimed)


def test_script_keeps_given_login(manager: ProfileManager):
    """Скрипт дал адрес с id двум профилям и сделал копию: все выходят с ним, сброс честно говорит, что нового IP не будет."""
    profiles = [add_profile(manager.store, name, sticky_session=True) for name in ('One', 'Two')]
    profiles.append(manager.writer.clone_profile(profiles[0]))
    logins = {manager.sticky.determine_login(profile).proxy for profile in profiles}
    assert logins == {ProxyParser().parse(GIVEN_LINE)}
    forecast = ExitRenewal(manager.sticky).forecast([profile.profile_id for profile in profiles])
    assert {change.outcome for change in forecast.changes} == {ExitOutcome.OWN}


async def test_new_ip_replaces_only_own_id(manager: ProfileManager, provider: ProviderProxy):
    """«New IP» в окне меняет вставленный id одному профилю, через API тот же профиль получает отказ."""
    url = f'http://bob-session-mine1234:secret@127.0.0.1:{provider.port}'
    first, second = (add_profile(manager.store, name, url=url, sticky_session=True) for name in ('One', 'Two'))
    with pytest.raises(StickySessionError):
        await manager.renew_exit(first.profile_id)
    status = await manager.renew_exit(first.profile_id, keep_one_ip=True)
    assert status.state is StickyState.ACTIVE
    assert manager.sticky.determine_login(manager.store.get_profile('One')).session_id != 'mine1234'
    assert manager.sticky.determine_login(second).proxy.username == 'bob-session-mine1234'


async def test_refused_form_goes_back_to_pasted(manager: ProfileManager, provider: ProviderProxy):
    """Провайдер не принял логин с id: профиль выходит с вставленным, а неверный логин ушёл один раз."""
    provider.username_pattern = '^bob$'
    url = f'http://bob:secret@127.0.0.1:{provider.port}'
    profile = add_profile(manager.store, 'One', url=url, sticky_session=True)
    manager.store.update_proxy(proxy_id=profile.proxy_id, changes={'sticky_template': '{user}-s-{session}'})
    trial = await manager.sticky.try_session(profile)
    saved = manager.store.get_profile('One')
    assert (trial.is_refused, trial.check.is_ok, saved.sticky_session) == (True, True, False)
    assert manager.sticky.describe(saved).state is StickyState.OFF
    assert len(provider.refused_logins) == 1


async def test_wrong_password_keeps_switch(manager: ProfileManager, provider: ProviderProxy):
    """Не работает и сам вставленный логин: виноват не id, переключатель остаётся, отказов не больше двух."""
    provider.password_pattern = '^other$'
    url = f'http://bob:secret@127.0.0.1:{provider.port}'
    profile = add_profile(manager.store, 'One', url=url, sticky_session=True)
    manager.store.update_proxy(proxy_id=profile.proxy_id, changes={'sticky_template': '{user}-s-{session}'})
    trial = await manager.sticky.try_session(profile)
    assert (trial.is_refused, trial.check.is_ok) == (False, False)
    assert manager.store.get_profile('One').sticky_session
    assert len(provider.refused_logins) == 2


async def test_dead_session_gets_another_id(manager: ProfileManager, provider: ProviderProxy):
    """Умер выход одной сессии: берётся другой id, а форма логина не считается отвергнутой."""
    url = f'http://bob:secret@127.0.0.1:{provider.port}'
    profile = add_profile(manager.store, 'One', url=url, sticky_session=True)
    manager.store.update_proxy(proxy_id=profile.proxy_id, changes={'sticky_template': '{user}-s-{session}'})
    provider.dead_sessions.add(manager.sticky.determine_login(profile).session_id)
    trial = await manager.sticky.try_session(profile)
    saved = manager.store.get_profile('One')
    assert (trial.is_refused, saved.sticky_session) == (False, True)
    assert saved.sticky_key != profile.sticky_key
    assert manager.sticky.describe(saved).current_exit


@pytest.mark.parametrize('refusal', [(402, {}), (429, {})])
async def test_busy_provider_is_no_refusal(manager: ProfileManager, provider: ProviderProxy, refusal: tuple[int, dict]):
    """Кончился трафик или слишком много соединений: переключатель и ключ остаются."""
    provider.refusal = refusal
    url = f'http://bob:secret@127.0.0.1:{provider.port}'
    profile = add_profile(manager.store, 'One', url=url, sticky_session=True)
    manager.store.update_proxy(proxy_id=profile.proxy_id, changes={'sticky_template': '{user}-s-{session}'})
    trial = await manager.sticky.try_session(profile)
    saved = manager.store.get_profile('One')
    assert (trial.is_refused, trial.changes) == (False, {})
    assert (saved.sticky_session, saved.sticky_key) == (True, profile.sticky_key)


async def test_proxy_changed_during_trial(manager: ProfileManager, provider: ProviderProxy, monkeypatch: pytest.MonkeyPatch):
    """Пока шла проба, профилю дали другой прокси: ответ пробы его не трогает."""
    provider.username_pattern = '^bob$'
    url = f'http://bob:secret@127.0.0.1:{provider.port}'
    profile = add_profile(manager.store, 'One', url=url, sticky_session=True)
    manager.store.update_proxy(proxy_id=profile.proxy_id, changes={'sticky_template': '{user}-s-{session}'})
    other = manager.store.add_proxies([ProxyParser().parse('http://customer-eve:pw@pr.oxylabs.io:7777')], tags=[])[0]
    watch_proxy = manager.locator.watch_proxy

    async def move_and_watch(proxy):
        """Проверка, во время которой профиль уходит на другой прокси."""
        manager.store.update_profile(profile_id=profile.profile_id, changes={'proxy_id': other.proxy_id})

        return await watch_proxy(proxy)

    monkeypatch.setattr(manager.locator, 'watch_proxy', move_and_watch)
    trial = await manager.sticky.try_session(profile)
    saved = manager.store.get_profile('One')
    assert not trial.is_refused
    assert (saved.proxy_id, saved.sticky_session) == (other.proxy_id, True)


@pytest.mark.parametrize(('username', 'ip_changes'), [('bob', True), ('bob-session-mine1234', False)])
async def test_check_sees_changing_ip(provider: ProviderProxy, username: str, ip_changes: bool):
    """Два соединения подряд с разными адресами: проверка прокси говорит, что IP меняется."""
    proxy = ProxyParser().parse(f'http://{username}:secret@127.0.0.1:{provider.port}')
    check = await GeoLocator().watch_proxy(proxy)
    assert (check.is_ok, check.ip_changes) == (True, ip_changes)


@pytest.mark.parametrize('next_ip', ['2001:db8::1', None])
async def test_other_ip_version_proves_nothing(
    provider: ProviderProxy,
    monkeypatch: pytest.MonkeyPatch,
    next_ip: str | None,
):
    """Второй ответ пришёл по IPv6 или не пришёл: проверка удачна, а про смену адреса ничего не известно."""
    locator = GeoLocator()

    async def get_exit_ip(proxy) -> str:
        """Второй сервис."""
        if not next_ip:
            raise GeoLookupError('timeout')

        return next_ip

    monkeypatch.setattr(locator, 'get_exit_ip', get_exit_ip)
    check = await locator.watch_proxy(ProxyParser().parse(f'http://bob:secret@127.0.0.1:{provider.port}'))
    assert (check.is_ok, check.ip_changes) == (True, None)
