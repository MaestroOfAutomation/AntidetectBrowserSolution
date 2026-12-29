import asyncio
import contextlib
import re
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from aiohttp import web
from pydantic import SecretStr

from antidetect.manager import ProfileManager
from antidetect.moving.constants import PROGRAM_PLACES_BY_PLATFORM
from antidetect.moving.installed import ProgramFinder
from antidetect.moving.mover import SOURCE_BY_KIND, ProfileMover
from antidetect.moving.source import ProfileSource, SourceError
from antidetect.moving.structures import SourceAccess, SourceExtension, SourceKind
from antidetect.structures import (
    AddedProfile,
    BrowserKind,
    FingerprintPlatform,
    ParsedCookies,
    Profile,
    ProfileList,
    SavedCookies,
)
from tests.conftest import wait_until
from tests.fake_antidetects import (
    ABSENT,
    EXPIRES,
    FAKE_BY_KIND,
    TOKEN,
    WALLET_ID,
    FakeAntidetect,
    make_profiles,
)

ALL_KINDS = pytest.mark.parametrize('kind', list(SourceKind))


@pytest.fixture
def manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProfileManager:
    """Менеджер, который запоминает cookies вместо записи их браузером."""
    manager = ProfileManager(tmp_path)
    manager.cookies_by_name = {}

    async def save_cookies(profile: Profile, parsed: ParsedCookies, **_) -> SavedCookies:
        manager.cookies_by_name[profile.name] = parsed.cookies

        return SavedCookies(saved=len(parsed.cookies), skipped=parsed.skipped)

    monkeypatch.setattr(manager.cookie_jar, 'save', save_cookies)

    return manager


def make_source(fake: FakeAntidetect, token: str = TOKEN) -> ProfileSource:
    """Источник, который не ждёт между запросами."""
    source = SOURCE_BY_KIND[fake.kind](SourceAccess(token=SecretStr(token), port=fake.port))
    source.interval_s = 0.0
    source.retry_pauses_s = (0.01, 0.01, 0.01)

    return source


async def move_all(mover: ProfileMover) -> list[AddedProfile]:
    """Находит профили и переносит все, что можно."""
    plan = await mover.find_profiles()

    return [
        added
        async for added_profiles in mover.move(plan.profiles)
        for added in added_profiles
    ]


@ALL_KINDS
async def test_move_brings_everything(kind: SourceKind, manager, monkeypatch):
    """Имя, папка, метка, заметка, прокси со ссылкой смены IP и cookies доезжают из каждого."""
    fake = FAKE_BY_KIND[kind](make_profiles(3))
    async with fake.serve(monkeypatch):
        source = make_source(fake)
        mover = ProfileMover(manager=manager, source=source)
        added = await move_all(mover)

    assert [(profile.name, profile.warnings) for profile in added] == [
        ('Shop 1', []),
        ('Shop 2', []),
        ('Shop 3', []),
    ]
    assert mover.left_out == []
    [profile] = [found for found in manager.store.list_profiles() if found.name == 'Shop 2']
    entry = manager.store.proxy_by_id[profile.proxy_id]
    proxy = manager.store.parse_proxy(entry)
    assert (proxy.scheme, proxy.host, proxy.port, proxy.username, proxy.password) == (
        'socks5',
        '203.0.113.3',
        1080,
        'bob',
        'p:w',
    )
    assert profile.notes == 'Paid till May'
    assert 'Shops' in profile.tags
    assert profile.moved_from == f'{kind}:2'
    cookies = {cookie.name: cookie for cookie in manager.cookies_by_name['Shop 2']}
    assert cookies.keys() == {'sid', 'visit'}
    assert (cookies['sid'].value, cookies['sid'].domain) == ('user-2', '.shop.example')
    assert (cookies['sid'].expires, cookies['visit'].expires) == (EXPIRES, -1)


@pytest.mark.parametrize(('kind', 'lost'), [
    (SourceKind.DOLPHIN, set()),
    (SourceKind.ADSPOWER, {'tag', 'language', 'platform'}),
    (SourceKind.OCTO, set()),
    (SourceKind.GOLOGIN, set()),
    (SourceKind.MULTILOGIN, {'tag', 'link'}),
    (SourceKind.MORELOGIN, {'language'}),
    (SourceKind.VISION, {'language', 'page'}),
    (SourceKind.UNDETECTABLE, {'language', 'page'}),
])
async def test_move_brings_what_api_has(
    kind: SourceKind,
    lost: set[str],
    manager,
    monkeypatch,
    abs_state: Callable[[bool], None],
):
    """Метки, страницы, язык и система переносятся отовсюду, где API их отдаёт."""
    abs_state(has_abs=True)
    manager.store.update_settings({'default_browser': BrowserKind.ABS})
    monkeypatch.setattr('antidetect.moving.mover.sys.platform', 'linux')
    fake = FAKE_BY_KIND[kind](make_profiles(1))
    async with fake.serve(monkeypatch):
        source = make_source(fake)
        await move_all(ProfileMover(manager=manager, source=source))

    [profile] = manager.store.list_profiles()
    entry = manager.store.proxy_by_id[profile.proxy_id]
    found = {
        'tag': 'ads' in profile.tags,
        'language': profile.language == 'de-DE',
        'platform': profile.fingerprint_platform is FingerprintPlatform.WINDOWS,
        'page': any('shop.example' in page for page in profile.start_urls),
        'link': entry.rotate_url == 'https://seller.example/change?key=1',
    }
    assert {name for name, is_there in found.items() if not is_there} == lost


@pytest.mark.parametrize(('kind', 'count'), [
    (SourceKind.DOLPHIN, 205),
    (SourceKind.ADSPOWER, 200),
    (SourceKind.OCTO, 101),
    (SourceKind.GOLOGIN, 61),
    (SourceKind.MULTILOGIN, 101),
    (SourceKind.MORELOGIN, 200),
    (SourceKind.VISION, 101),
    (SourceKind.UNDETECTABLE, 40),
])
async def test_list_has_all_pages(kind: SourceKind, count: int, manager, monkeypatch):
    """Список собирается со всех страниц, и последняя полная страница его не обрывает."""
    fake = FAKE_BY_KIND[kind](make_profiles(count))
    async with fake.serve(monkeypatch):
        source = make_source(fake)
        plan = await ProfileMover(manager=manager, source=source).find_profiles()

    assert [listed.name for listed in plan.profiles] == [
        f'Shop {number}'
        for number in range(1, count + 1)
    ]


@ALL_KINDS
async def test_empty_account(kind: SourceKind, manager, monkeypatch):
    """Пустой аккаунт — это ноль профилей, а не ошибка."""
    fake = FAKE_BY_KIND[kind]([])
    async with fake.serve(monkeypatch):
        source = make_source(fake)
        plan = await ProfileMover(manager=manager, source=source).find_profiles()

    assert plan == ProfileList(profiles=[], left_out=[], unknown_columns=[])


@pytest.mark.parametrize('kind', [kind for kind in SourceKind if kind is not SourceKind.UNDETECTABLE])
async def test_wrong_token(kind: SourceKind, manager, monkeypatch, capfd):
    """Неверный токен назван словами, и сам он не попадает ни в ошибку, ни в журнал."""
    fake = FAKE_BY_KIND[kind](make_profiles(1))
    async with fake.serve(monkeypatch):
        source = make_source(fake, token='wrong-secret')
        with pytest.raises(SourceError, match='does not accept the token') as caught:
            await ProfileMover(manager=manager, source=source).find_profiles()

    shown = str(caught.value) + ''.join(capfd.readouterr())
    assert 'wrong-secret' not in shown
    assert TOKEN not in shown


@pytest.mark.parametrize('kind', [kind for kind in SourceKind if kind is not SourceKind.GOLOGIN])
async def test_busy_browser_is_asked_again(kind: SourceKind, manager, monkeypatch):
    """Просьба подождать не обрывает список: запрос повторяется после паузы."""
    fake = FAKE_BY_KIND[kind](make_profiles(2))
    fake.busy_count = 2
    async with fake.serve(monkeypatch):
        source = make_source(fake)
        plan = await ProfileMover(manager=manager, source=source).find_profiles()

    assert len(plan.profiles) == 2
    assert fake.paths[0] == fake.paths[1] == fake.paths[2]


async def test_gologin_is_never_asked_again(manager, monkeypatch):
    """GoLogin гасит токен навсегда после 429, поэтому второго запроса нет, и причина названа."""
    fake = FAKE_BY_KIND[SourceKind.GOLOGIN](make_profiles(2))
    fake.busy_count = 1
    async with fake.serve(monkeypatch):
        source = make_source(fake)
        with pytest.raises(SourceError, match='switched this token off'):
            await ProfileMover(manager=manager, source=source).find_profiles()

    assert len(fake.paths) == 1


async def test_long_pause_ends_move(manager, monkeypatch):
    """Просьба прийти через час не держит окно: сказано, когда попробовать снова."""
    fake = FAKE_BY_KIND[SourceKind.OCTO](make_profiles(1))
    monkeypatch.setattr(fake, 'answer_busy', lambda: web.Response(status=429, headers={'Retry-After': '3600'}))
    fake.busy_count = 1
    async with fake.serve(monkeypatch):
        source = make_source(fake)
        with pytest.raises(SourceError, match='Try again in 61 min'):
            await ProfileMover(manager=manager, source=source).find_profiles()


async def test_token_goes_to_no_other_address(manager, monkeypatch):
    """Переадресация на чужой адрес не уносит с собой токен."""
    fake = FAKE_BY_KIND[SourceKind.VISION](make_profiles(1))
    stranger = FAKE_BY_KIND[SourceKind.VISION](make_profiles(1))
    async with stranger.serve(monkeypatch), fake.serve(monkeypatch):
        source = make_source(fake)

        async def list_folders(_: web.Request) -> web.Response:
            raise web.HTTPFound(f'{stranger.url}/folders')

        monkeypatch.setattr(fake, 'answer', lambda request, handler: list_folders(request))
        with pytest.raises(SourceError, match='HTTP 302'):
            await ProfileMover(manager=manager, source=source).find_profiles()

    assert stranger.paths == []


@pytest.mark.parametrize(('kind', 'text'), [
    (SourceKind.ADSPOWER, 'AdsPower does not answer on port'),
    (SourceKind.UNDETECTABLE, 'Undetectable does not answer on port'),
    (SourceKind.DOLPHIN, 'No connection to Dolphin{anty}'),
])
async def test_closed_browser(kind: SourceKind, text: str, manager, monkeypatch):
    """Закрытая программа и пропавший интернет — разные советы."""
    fake = FAKE_BY_KIND[kind](make_profiles(1))
    async with fake.serve(monkeypatch):
        pass
    source = make_source(fake)
    with pytest.raises(SourceError, match=re.escape(text)):
        await ProfileMover(manager=manager, source=source).find_profiles()


@pytest.mark.parametrize(('content', 'text'), [
    (b'<html>Just a moment...</html>', 'something that this version does not know'),
    (b'{"result": []}', 'without the field data of /folders'),
    (b'{"data": [{"name": "no id"}]}', 'without the field id of VisionFolder'),
])
async def test_unknown_answer(content: bytes, text: str, manager, monkeypatch):
    """Изменившийся API назван словами, а не падением."""
    fake = FAKE_BY_KIND[SourceKind.VISION](make_profiles(1))
    async with fake.serve(monkeypatch):
        source = make_source(fake)

        async def answer(*_) -> web.Response:
            return web.Response(body=content, content_type='application/json')

        monkeypatch.setattr(fake, 'answer', answer)
        with pytest.raises(SourceError, match=text):
            await ProfileMover(manager=manager, source=source).find_profiles()


async def test_missing_and_strange_fields(manager, monkeypatch):
    """Пропавшие поля, null и другой тип у необязательных не мешают перенести остальное."""
    fake = FAKE_BY_KIND[SourceKind.DOLPHIN](make_profiles(1))
    strange = {'id': 1, 'name': None, 'tags': None, 'proxy': None, 'notes': 'Old text', 'locale': ''}
    monkeypatch.setattr(fake, 'make_item', lambda *_, **__: strange)
    async with fake.serve(monkeypatch):
        source = make_source(fake)
        added = await move_all(ProfileMover(manager=manager, source=source))

    [profile] = manager.store.list_profiles()
    assert (added[0].name, profile.notes, profile.proxy_id) == ('Profile 1', 'Old text', None)


@ALL_KINDS
async def test_break_keeps_moved(kind: SourceKind, manager, monkeypatch):
    """После обрыва перенесённое остаётся, а повтор добавляет только недостающие."""
    fake = FAKE_BY_KIND[kind](make_profiles(5))
    async with fake.serve(monkeypatch):
        mover = ProfileMover(manager=manager, source=make_source(fake))
        mover.importer.parallel_count = 1
        plan = await mover.find_profiles()
        moving = mover.move(plan.profiles)
        await anext(moving)
        await anext(moving)
        fake.status_by_path = {'': 502}
        with pytest.raises(SourceError):
            await anext(moving)
        fake.status_by_path = {}
        plan = await mover.find_profiles()
        assert [left_out.reason for left_out in plan.left_out] == [
            'It is here already: Shop 1',
            'It is here already: Shop 2',
        ]
        async for _ in mover.move(plan.profiles):
            pass

    assert sorted(profile.name for profile in manager.store.list_profiles()) == [
        f'Shop {number}'
        for number in range(1, 6)
    ]


async def test_renamed_profile_is_still_known(manager, monkeypatch):
    """Повторный перенос узнаёт профиль по номеру, даже если его переименовали здесь."""
    fake = FAKE_BY_KIND[SourceKind.VISION](make_profiles(1))
    async with fake.serve(monkeypatch):
        source = make_source(fake)
        await move_all(ProfileMover(manager=manager, source=source))
        [profile] = manager.store.list_profiles()
        manager.store.update_profile(profile_id=profile.profile_id, changes={'name': 'Mine'})
        clone = manager.store.clone_profile(profile.profile_id)
        plan = await ProfileMover(manager=manager, source=source).find_profiles()

    assert clone.moved_from == ''
    assert (plan.profiles, plan.left_out[0].reason) == ([], 'It is here already: Mine')


async def test_taken_name_gets_number(manager, monkeypatch):
    """Чужой профиль с тем же именем не мешает: новый получает номер."""
    manager.store.save_profile(Profile(name='Shop 1'))
    fake = FAKE_BY_KIND[SourceKind.VISION](make_profiles(1))
    async with fake.serve(monkeypatch):
        source = make_source(fake)
        added = await move_all(ProfileMover(manager=manager, source=source))

    assert added[0].name == 'Shop 1 2'


@pytest.mark.parametrize(('kind', 'proxy_kind', 'reason'), [
    (SourceKind.DOLPHIN, 'ssh', 'Its SSH proxy does not work here'),
    (SourceKind.DOLPHIN, 'socks4', 'Its SOCKS4 proxy does not work here'),
    (SourceKind.MORELOGIN, 'ssh', 'Its SSH proxy does not work here'),
    (SourceKind.GOLOGIN, 'geolocation', 'GoLogin rents its proxy to you'),
    (SourceKind.GOLOGIN, 'possh', 'Its SSH proxy does not work here'),
    (SourceKind.OCTO, 'vpn', 'Octo Browser rents its proxy to you'),
])
async def test_lost_proxy_is_told_before(
    kind: SourceKind,
    proxy_kind: str,
    reason: str,
    manager,
    monkeypatch,
):
    """Прокси, который здесь не заработает, назван до переноса: без него виден свой IP."""
    [profile] = make_profiles(1)
    fake = FAKE_BY_KIND[kind]([profile._replace(proxy_kind=proxy_kind)])
    async with fake.serve(monkeypatch):
        source = make_source(fake)
        mover = ProfileMover(manager=manager, source=source)
        plan = await mover.find_profiles()
        chosen = mover.choose(plan=plan, source_ids=None, takes_without_proxy=True)
        [[added]] = [group async for group in mover.move(chosen.profiles)]

    [listed] = plan.profiles
    assert (listed.needs_proxy, listed.fields.proxy) == (True, None)
    assert reason in listed.warnings[0]
    assert 'sites see your own IP' in listed.warnings[1]
    # Человек взял его и таким: первый запуск всё равно спросит.
    assert manager.own_ip.has_lost_proxy(manager.store.get_profile(added.profile_id))


@pytest.mark.parametrize('value', [
    pytest.param(ABSENT, id='absent'),
    pytest.param('203.0.113.5:1080:bob:p:w', id='text'),
    pytest.param({'server': '203.0.113.5', 'scheme': 'socks5'}, id='other names'),
    pytest.param(['203.0.113.5'], id='list'),
])
@pytest.mark.parametrize(('kind', 'field_name'), [
    (SourceKind.DOLPHIN, 'proxy'),
    (SourceKind.ADSPOWER, 'user_proxy_config'),
    (SourceKind.OCTO, 'proxy'),
    (SourceKind.GOLOGIN, 'proxyType'),
    (SourceKind.MULTILOGIN, 'proxy'),
    (SourceKind.MULTILOGIN, 'proxy_masking'),
    (SourceKind.MULTILOGIN, 'flags'),
    (SourceKind.MULTILOGIN, 'parameters'),
    (SourceKind.MORELOGIN, 'proxy'),
    (SourceKind.VISION, 'proxy_id'),
    (SourceKind.UNDETECTABLE, 'proxy'),
])
async def test_changed_proxy_is_told_before(
    kind: SourceKind,
    field_name: str,
    value: object,
    manager,
    monkeypatch,
):
    """API стал отдавать прокси иначе: профиль не отмечен, а не «без прокси»."""
    fake = FAKE_BY_KIND[kind](make_profiles(2))
    fake.value_by_field = {field_name: value}
    async with fake.serve(monkeypatch):
        mover = ProfileMover(manager=manager, source=make_source(fake))
        plan = await mover.find_profiles()

    for listed in plan.profiles:
        assert listed.fields.proxy or listed.needs_proxy


@pytest.mark.parametrize('value', [
    pytest.param(ABSENT, id='absent'),
    pytest.param(None, id='null'),
    pytest.param('203.0.113.5:1080:bob:p:w', id='text'),
    pytest.param({'server': '203.0.113.5', 'scheme': 'socks5'}, id='other names'),
])
@ALL_KINDS
async def test_whole_profile_keeps_proxy(kind: SourceKind, value: object, manager, monkeypatch):
    """В списке прокси был, а в подробном ответе его нет: профиль не приходит со своим IP."""
    fake = FAKE_BY_KIND[kind](make_profiles(2))
    async with fake.serve(monkeypatch):
        mover = ProfileMover(manager=manager, source=make_source(fake))
        plan = await mover.find_profiles()
        fake.value_by_field = {'proxy': value}
        async for _ in mover.move(plan.profiles):
            pass

    saved = manager.store.list_profiles()
    assert all(profile.proxy_id for profile in saved)
    assert len(saved) + len(mover.left_out) == 2


@ALL_KINDS
async def test_taken_without_proxy_is_remembered(kind: SourceKind, manager, monkeypatch):
    """Человек взял профиль без его прокси, а подробный ответ о прокси молчит: первый запуск всё равно спросит."""
    [profile] = make_profiles(1)
    fake = FAKE_BY_KIND[kind]([profile])
    async with fake.serve(monkeypatch):
        mover = ProfileMover(manager=manager, source=make_source(fake))
        [listed] = (await mover.find_profiles()).profiles
        fake.value_by_field = {'proxy': None}
        lost = listed._replace(needs_proxy=True, fields=listed.fields.model_copy(update={'proxy': None}))
        async for _ in mover.move([lost]):
            pass

    for saved in manager.store.list_profiles():
        assert saved.proxy_id or manager.own_ip.has_lost_proxy(saved)


async def test_dolphin_names_proxy_by_number(manager, monkeypatch):
    """Прокси есть только номером: это прокси, которого нам не дали, а не его отсутствие."""
    fake = FAKE_BY_KIND[SourceKind.DOLPHIN](make_profiles(1))
    item = fake.make_item(fake.profiles[0], is_whole=True)
    monkeypatch.setattr(fake, 'make_item', lambda *_, **__: item | {'proxy': None, 'proxyId': 123})
    async with fake.serve(monkeypatch):
        mover = ProfileMover(manager=manager, source=make_source(fake))
        [listed] = (await mover.find_profiles()).profiles

    assert (listed.needs_proxy, mover.missing_fields) == (True, {'proxyId of DolphinProfile'})


async def test_gologin_port_comes_later(manager, monkeypatch):
    """В списке GoLogin нет порта, он в подробном ответе: профиль отмечен и приходит с прокси."""
    fake = FAKE_BY_KIND[SourceKind.GOLOGIN](make_profiles(1))
    async with fake.serve(monkeypatch):
        mover = ProfileMover(manager=manager, source=make_source(fake))
        fake.value_by_field = {'port': ABSENT}
        plan = await mover.find_profiles()
        fake.value_by_field = {}
        assert not plan.profiles[0].needs_proxy
        async for _ in mover.move(plan.profiles):
            pass

    [profile] = manager.store.list_profiles()
    assert manager.store.get_proxy(profile.proxy_id).url.endswith(':1080')


@pytest.mark.parametrize('answer', [[], ['x'], 'text', 5, {'data': ['x']}, {'data': {'list': 5}}, {'data': 'x'}])
@ALL_KINDS
async def test_strange_answer_is_told(kind: SourceKind, answer: object, manager, monkeypatch):
    """Ответ любого вида кончается словами или пустым списком: окно не ждёт его вечно."""
    fake = FAKE_BY_KIND[kind](make_profiles(1))
    async with fake.serve(monkeypatch):

        async def reply(*_) -> web.Response:
            return web.json_response(answer)

        monkeypatch.setattr(fake, 'answer', reply)
        mover = ProfileMover(manager=manager, source=make_source(fake))
        with contextlib.suppress(SourceError):
            assert (await asyncio.wait_for(mover.find_profiles(), timeout=5)).profiles == []


async def test_huge_pause_is_told(manager, monkeypatch):
    """Просьба ждать вечность — это слова «попробуйте позже», а не падение."""
    fake = FAKE_BY_KIND[SourceKind.VISION](make_profiles(1))
    async with fake.serve(monkeypatch):

        async def reply(*_) -> web.Response:
            return web.json_response({}, status=429, headers={'Retry-After': '9' * 400})

        monkeypatch.setattr(fake, 'answer', reply)
        with pytest.raises(SourceError, match='Try again in'):
            await ProfileMover(manager=manager, source=make_source(fake)).find_profiles()


async def test_two_moves_at_once(manager, monkeypatch):
    """Один перенос идёт дважды сразу: у обоих нет обрыва, каждый профиль приходит один раз."""
    fake = FAKE_BY_KIND[SourceKind.VISION](make_profiles(7))
    async with fake.serve(monkeypatch):
        movers = [ProfileMover(manager=manager, source=make_source(fake)) for _ in range(2)]
        added = await asyncio.gather(*map(move_all, movers))

    names = sorted(profile.name for profile in manager.store.list_profiles())
    assert names == [f'Shop {number}' for number in range(1, 8)]
    assert sum(map(len, added)) == 7
    assert all('here already' in left_out.reason for mover in movers for left_out in mover.left_out)


async def test_unknown_proxy_names_field(manager, monkeypatch):
    """Причина называет поле, но не то, что в нём пришло: это можно прислать нам."""
    fake = FAKE_BY_KIND[SourceKind.OCTO](make_profiles(1))
    fake.value_by_field = {'proxy': 'socks5://bob:p:w@203.0.113.5:1080'}
    async with fake.serve(monkeypatch):
        mover = ProfileMover(manager=manager, source=make_source(fake))
        [listed] = (await mover.find_profiles()).profiles

    assert mover.missing_fields == {'proxy of OctoProfile'}
    assert listed.warnings == [
        'Its proxy cannot be read: Octo Browser has changed the field proxy',
        'Without a proxy sites see your own IP',
    ]


async def test_profile_without_proxy(manager, monkeypatch):
    """Профиль, который и там жил без прокси, переносится без предупреждений."""
    [profile] = make_profiles(1)
    for kind in SourceKind:
        fake = FAKE_BY_KIND[kind]([profile._replace(has_proxy=False)])
        async with fake.serve(monkeypatch):
            source = make_source(fake)
            plan = await ProfileMover(manager=manager, source=source).find_profiles()

        assert [(listed.needs_proxy, listed.warnings) for listed in plan.profiles] == [(False, [])]


async def test_phone_becomes_computer(manager, monkeypatch):
    """Профиль телефона переносится как компьютер, и об этом сказано."""
    [profile] = make_profiles(1)
    fake = FAKE_BY_KIND[SourceKind.VISION]([profile._replace(system='android')])
    async with fake.serve(monkeypatch):
        source = make_source(fake)
        [added] = await move_all(ProfileMover(manager=manager, source=source))

    assert added.warnings == ['It was a phone, here it is a computer']


async def test_refused_cookies(manager, monkeypatch):
    """Отказ в cookies одного профиля не трогает остальные, сам он приходит без cookies."""
    fake = FAKE_BY_KIND[SourceKind.VISION](make_profiles(3))
    fake.status_by_path = {'/cookies/folder-1/2': 404}
    async with fake.serve(monkeypatch):
        source = make_source(fake)
        added = await move_all(ProfileMover(manager=manager, source=source))

    assert [profile.warnings for profile in added] == [
        [],
        ['Without cookies. Vision gives an error: Not today'],
        [],
    ]


async def test_failed_cookies_can_come_later(manager, monkeypatch):
    """Сбой у того браузера оставляет профиль там: повторный перенос заберёт его с cookies."""
    fake = FAKE_BY_KIND[SourceKind.VISION](make_profiles(2))
    fake.status_by_path = {'/cookies/folder-1/2': 500}
    async with fake.serve(monkeypatch):
        source = make_source(fake)
        mover = ProfileMover(manager=manager, source=source)
        added = await move_all(mover)
        assert [profile.name for profile in added] == ['Shop 1']
        assert [left_out.name for left_out in mover.left_out] == ['Shop 2']
        fake.status_by_path = {}
        assert [profile.name for profile in await move_all(mover)] == ['Shop 2']


async def test_free_plan_of_dolphin(manager, monkeypatch):
    """Без платного тарифа Dolphin не отдаёт cookies никому: это сказано до переноса."""
    fake = FAKE_BY_KIND[SourceKind.DOLPHIN](make_profiles(4))
    fake.status_by_path = {'/cookies/export': 402}
    async with fake.serve(monkeypatch):
        source = make_source(fake)
        mover = ProfileMover(manager=manager, source=source)
        with pytest.raises(SourceError, match='cookies only on a paid plan'):
            await move_all(mover)

        assert manager.store.list_profiles() == []
        mover.takes_cookies = False
        assert len(await move_all(mover)) == 4


async def test_old_list_of_dolphin(manager, monkeypatch):
    """Аккаунт без нового списка получает совет, а не «HTTP 404»."""
    fake = FAKE_BY_KIND[SourceKind.DOLPHIN](make_profiles(1))

    async def list_profiles(_: web.Request) -> web.Response:
        text = 'Cursor pagination is not enabled for your account. Contact support'

        return web.json_response({'message': text}, status=404)

    monkeypatch.setattr(fake, 'list_profiles', list_profiles)
    async with fake.serve(monkeypatch):
        source = make_source(fake)
        with pytest.raises(SourceError, match='Ask its support'):
            await ProfileMover(manager=manager, source=source).find_profiles()


async def test_octo_closes_what_it_opened(manager, monkeypatch):
    """Octo открывает браузер ради cookies и закрывает его, открытый человеком не трогает."""
    fake = FAKE_BY_KIND[SourceKind.OCTO](make_profiles(2))
    fake.active = ['2']
    async with fake.serve(monkeypatch):
        source = make_source(fake)
        mover = ProfileMover(manager=manager, source=source)
        added = await move_all(mover)

    assert [profile.name for profile in added] == ['Shop 1']
    assert [left_out.reason for left_out in mover.left_out] == [
        'It is open in Octo Browser: close it there',
    ]
    assert (fake.active, fake.stopped) == (['2'], ['1'])


async def test_octo_app_is_closed(manager, monkeypatch):
    """Без открытой программы Octo перенос с cookies не начинается, без них работает."""
    fake = FAKE_BY_KIND[SourceKind.OCTO](make_profiles(1))
    async with fake.serve(monkeypatch):
        source = SOURCE_BY_KIND[SourceKind.OCTO](SourceAccess(token=SecretStr(TOKEN), port=1))
        source.interval_s = 0.0
        mover = ProfileMover(manager=manager, source=source)
        with pytest.raises(SourceError, match='does not answer on port 1 of this computer'):
            await mover.find_profiles()

        mover.takes_cookies = False
        assert len(await move_all(mover)) == 1


async def test_stop_ends_pause(manager, monkeypatch):
    """«Stop» не ждёт конца паузы, которую попросил тот браузер."""
    fake = FAKE_BY_KIND[SourceKind.VISION](make_profiles(1))
    async with fake.serve(monkeypatch):
        source = make_source(fake)
        mover = ProfileMover(manager=manager, source=source)
        plan = await mover.find_profiles()
        source.retry_pauses_s = (60.0,)
        fake.busy_count = 5

        async def move():
            async for _ in mover.move(plan.profiles):
                pass

        moving = asyncio.create_task(move())
        await wait_until(lambda: source.wait_s > 50, 'Перенос не ждёт')
        source.stop()
        await asyncio.wait_for(moving, timeout=5)

    assert manager.store.list_profiles() == []


async def test_extensions_are_found_here(manager, monkeypatch):
    """Расширение, которое есть в приложении, достаётся профилю, остальные названы."""
    folder = manager.store.picked_extensions_path / 'translate'
    folder.mkdir(parents=True)
    (folder / 'manifest.json').write_text(
        '{"manifest_version": 3, "name": "Google Translate", "version": "2.0"}',
        encoding='utf-8',
    )
    octo = FAKE_BY_KIND[SourceKind.OCTO](make_profiles(1))
    async with octo.serve(monkeypatch):
        source = make_source(octo)
        mover = ProfileMover(manager=manager, source=source)
        await move_all(mover)
    [profile] = manager.store.list_profiles()
    assert (profile.extension_names, mover.missing_extensions) == (['translate'], {})

    dolphin = FAKE_BY_KIND[SourceKind.DOLPHIN](make_profiles(1))
    async with dolphin.serve(monkeypatch):
        source = make_source(dolphin)
        mover = ProfileMover(manager=manager, source=source)
        await move_all(mover)
    moved = next(profile for profile in manager.store.list_profiles() if profile.name == 'Shop 1 2')
    assert mover.missing_extensions == {
        SourceExtension(extension_id=WALLET_ID, title='Metamask'): [moved.profile_id],
    }


@pytest.mark.parametrize(('names', 'expected'), [
    (['Octo Browser.app', 'Gologin.app', 'Dolphin.app'], {SourceKind.OCTO, SourceKind.GOLOGIN}),
    (['Dolphin Anty.app', 'AdsPower Global.app'], {SourceKind.DOLPHIN, SourceKind.ADSPOWER}),
    (['Vision.app', 'Vision Pro Simulator.app'], {SourceKind.VISION}),
    (['Multilogin X.app', 'MoreLogin.app'], {SourceKind.MULTILOGIN, SourceKind.MORELOGIN}),
    (['Safari.app'], set()),
])
def test_programs_are_found_by_names(
    names: list[str],
    expected: set[SourceKind],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Антидетект виден по имени программы, файловый менеджер Dolphin им не считается."""
    for name in names:
        (tmp_path / name).mkdir()
    monkeypatch.setitem(PROGRAM_PLACES_BY_PLATFORM, sys.platform, ((str(tmp_path), '*.app'),))
    assert ProgramFinder().find() == expected
