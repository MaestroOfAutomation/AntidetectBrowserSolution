import base64
from collections.abc import AsyncIterator
from pathlib import Path
from urllib.parse import quote

import pytest
from aiohttp import web

from antidetect.proxy import ProxyFormatError
from antidetect.store import Store
from antidetect.structures import Profile
from antidetect.subscription import SubscriptionError, Subscriptions
from antidetect.trash import Trash
from tests.test_links import PRIVATE_KEY, PUBLIC_KEY, USER, WIREGUARD_FILE, make_vmess

BERLIN = 'trojan://a@203.0.113.7:443?security=tls&sni=a.example#Berlin'
PARIS = 'trojan://a@203.0.113.8:443?security=tls&sni=a.example#Paris'
MOVED_PARIS = 'trojan://b@203.0.113.9:443?security=tls&sni=a.example#Paris'
ROME = 'trojan://a@203.0.113.10:443?security=tls&sni=a.example#Rome'
NOTE = 'vless://00000000-0000-0000-0000-000000000000@0.0.0.0:1?type=tcp#Subscription%20expired'


class Provider:
    """Поставщик серверов на этом компьютере: что он отдаёт и под каким именем к нему пришли."""

    def __init__(self):
        self.text: str = ''
        self.status: int = 200
        self.agents: list[str] = []
        self.url: str = ''

    async def answer(self, request: web.Request) -> web.Response:
        """Отдаёт список серверов."""
        self.agents.append(request.headers['User-Agent'])

        return web.Response(status=self.status, text=self.text)


@pytest.fixture
async def provider() -> AsyncIterator[Provider]:
    """Поставщик с адресом подписки."""
    site = Provider()
    app = web.Application()
    app.add_routes([web.get('/s/k3y', site.answer)])
    runner = web.AppRunner(app)
    await runner.setup()
    listening = web.TCPSite(runner, '127.0.0.1', 0)
    await listening.start()
    site.url = f'http://127.0.0.1:{runner.addresses[0][1]}/s/k3y'
    yield site
    await runner.cleanup()


@pytest.fixture
def subscriptions(store: Store) -> Subscriptions:
    """Подписки пустого хранилища."""
    return Subscriptions(store)


def list_names(store: Store) -> list[str]:
    """Имена сохранённых серверов."""
    return [entry.label for entry in store.list_proxies()]


@pytest.mark.parametrize('is_packed', [True, False])
async def test_subscription_gives_servers(
    provider: Provider,
    subscriptions: Subscriptions,
    store: Store,
    is_packed: bool,
):
    """Список строками и он же в base64: серверы с именами и метками, лишние строки посчитаны."""
    text = '\n'.join([BERLIN, PARIS, 'tuic://a:b@203.0.113.7:443#New'])
    provider.text = base64.b64encode(text.encode()).decode() if is_packed else text
    change = await subscriptions.load(url=provider.url, tags=['vpn'])
    assert (len(change.added_ids), change.skipped_count) == (2, 1)
    assert list_names(store) == ['Berlin', 'Paris']
    assert {tuple(entry.tags) for entry in store.list_proxies()} == {('vpn',)}
    assert subscriptions.list_urls() == [provider.url]
    # Провайдер не узнаёт из запроса, какой программой пользуется человек.
    assert 'antidetect' not in provider.agents[0].lower()


@pytest.mark.parametrize('broken_link', [
    pytest.param(f'vless://{USER}@203.0.113.9:443?security=tls&pcs=,', id='vless'),
    pytest.param(f'vless://{USER}@203.0.113.9:443?type=ws&ed={"9" * 5000}', id='vless-ws'),
    pytest.param(f'vless://{USER}@203.0.113.9:443?type=xhttp&extra={"[" * 100_000}', id='vless-xhttp'),
    pytest.param(make_vmess(aid='9' * 5000), id='vmess'),
    pytest.param(make_vmess(id='\ud83d'), id='vmess-id'),
    pytest.param('vmess://' + base64.b64encode(b'{"a":' * 50_000).decode(), id='vmess-json'),
    pytest.param('trojan://a@203.0.113.9:443?vcn=,', id='trojan'),
    pytest.param('ss://bm8=@203.0.113.9:443', id='ss'),
    pytest.param(f'hysteria2://a@203.0.113.9:{"9" * 5000}', id='hysteria2'),
    pytest.param(
        f'wireguard://{quote(PRIVATE_KEY, safe="")}@203.0.113.9:51820?publickey={quote(PUBLIC_KEY, safe="")}'
        f'&address=10.0.0.2/32&jc={"9" * 5000}',
        id='wireguard',
    ),
])
async def test_broken_link_takes_no_others(
    provider: Provider,
    subscriptions: Subscriptions,
    store: Store,
    broken_link: str,
):
    """Одна испорченная ссылка пропущена с понятной причиной, остальные серверы подписки добавлены."""
    provider.text = '\n'.join([BERLIN, broken_link, PARIS])
    change = await subscriptions.load(url=provider.url, tags=[])
    assert (list_names(store), change.skipped_count) == (['Berlin', 'Paris'], 1)
    with pytest.raises(ProxyFormatError, match='link'):
        store.parser.parse(broken_link)


async def test_server_waits_for_deleted_profile(provider: Provider, subscriptions: Subscriptions, store: Store):
    """Сервер пропал из подписки, а его профиль в корзине: сервер остаётся, профиль вернётся с ним."""
    provider.text = '\n'.join([BERLIN, PARIS])
    berlin, _ = (await subscriptions.load(url=provider.url, tags=[])).added_ids
    profile = store.save_profile(Profile(name='a', proxy_id=berlin))
    Trash(store).put(profile)
    provider.text = ROME
    change = await subscriptions.load(url=provider.url, tags=[])
    assert (change.left_ids, change.removed_count) == ([berlin], 1)
    assert list_names(store) == ['Berlin', 'Rome']


async def test_update_keeps_profiles_on_their_servers(provider: Provider, subscriptions: Subscriptions, store: Store):
    """Сервер с тем же именем переезжает вместе с профилем, занятый и пропавший остаётся, лишний уходит."""
    provider.text = '\n'.join([BERLIN, PARIS, ROME])
    await subscriptions.load(url=provider.url, tags=[])
    berlin, paris, rome = [entry.proxy_id for entry in store.list_proxies()]
    [own] = store.add_pasted(pasted=store.parser.parse_lines('203.0.113.99:80')[0], tags=[])
    for name, proxy_id in (('a', berlin), ('b', paris)):
        store.save_profile(Profile(name=name, proxy_id=proxy_id))
    provider.text = MOVED_PARIS
    change = await subscriptions.load(url=provider.url, tags=[])
    assert (change.added_ids, change.changed_ids, change.removed_count, change.left_ids) == ([], [paris], 1, [berlin])
    assert store.parse_proxy(store.get_proxy(paris)).host == '203.0.113.9'
    assert set(store.proxy_by_id) == {berlin, paris, own.proxy_id}
    assert rome not in store.proxy_by_id


async def test_same_servers_change_nothing(provider: Provider, subscriptions: Subscriptions, store: Store):
    """Повторная загрузка того же списка не трогает имя и метки, которые дал человек."""
    provider.text = BERLIN
    [proxy_id] = (await subscriptions.load(url=provider.url, tags=[])).added_ids
    store.update_proxy(proxy_id=proxy_id, changes={'label': 'Мой', 'tags': ['дом']})
    change = await subscriptions.load(url=provider.url, tags=['vpn'])
    assert not (change.added_ids)
    assert not (change.changed_ids)
    assert not (change.removed_count)
    assert not (change.left_ids)
    entry = store.get_proxy(proxy_id)
    assert (entry.label, entry.tags) == ('Мой', ['дом'])


@pytest.mark.parametrize(
    ('text', 'status', 'reason'),
    [
        ('no', 404, 'answered 404: the address of the subscription is wrong or has ended'),
        ('<html>Sign in</html>', 200, 'has no list of servers that the app can read'),
        ('proxies:\n  - name: a\n    type: ss\n', 200, 'has no list of servers that the app can read'),
        ('{"outbounds": []}', 200, 'has no list of servers that the app can read'),
        ('tuic://a:b@203.0.113.7:443', 200, 'has no list of servers that the app can read'),
        (NOTE, 200, 'has no servers in this subscription: Subscription expired'),
        ('', 200, 'has no servers in this subscription'),
    ],
)
async def test_bad_answer_keeps_servers(
    provider: Provider,
    subscriptions: Subscriptions,
    store: Store,
    text: str,
    status: int,
    reason: str,
):
    """Поставщик прислал не список: причина словами, адрес подписки не виден, серверы целы."""
    provider.text = BERLIN
    await subscriptions.load(url=provider.url, tags=[])
    provider.text, provider.status = text, status
    with pytest.raises(SubscriptionError, match=reason) as caught:
        await subscriptions.load(url=provider.url, tags=[])
    assert 'k3y' not in str(caught.value)
    assert list_names(store) == ['Berlin']


async def test_silent_provider_has_reason(subscriptions: Subscriptions):
    """Поставщик не отвечает: в ошибке его имя без секретного пути."""
    with pytest.raises(SubscriptionError, match='127.0.0.1:1 does not answer') as caught:
        await subscriptions.load(url='http://127.0.0.1:1/s/k3y', tags=[])
    assert 'k3y' not in str(caught.value)


def test_subscription_survives_restart(tmp_path: Path):
    """Адрес подписки переживает перезапуск, иначе обновлять было бы нечего."""
    store = Store(tmp_path)
    url = 'https://sub.example/s/k3y'
    store.take_subscription(url=url, servers=store.parser.parse_lines(BERLIN)[0], tags=[])
    reloaded = Store(tmp_path)
    reloaded.load()
    assert Subscriptions(reloaded).list_urls() == [url]


@pytest.mark.parametrize(
    ('line', 'is_subscription'),
    [
        ('https://sub.example/s/4f2c1b', True),
        ('https://sub.example:2096/sub/4f2c1b', True),
        ('https://sub.example/?token=4f2c1b', True),
        ('https://203.0.113.7:443', False),
        ('https://203.0.113.7:443/', False),
        ('https://bob:pw@203.0.113.7:443', False),
        ('203.0.113.7:80:bob:pw https://provider.example/change?key=1', False),
    ],
)
def test_subscription_is_told_from_proxy(store: Store, line: str, is_subscription: bool):
    """Адрес с путём это подписка, https-прокси и ссылка смены IP остаются собой."""
    urls, other_text = store.parser.split_subscriptions(f'{line}\n203.0.113.9:80')
    assert urls == ([line] if is_subscription else [])
    assert len(store.parser.parse_lines(other_text)[0]) == 2 - is_subscription


def test_copied_command_is_not_subscription(store: Store):
    """Адрес страницы из команды curl это не подписка, файл WireGuard рядом с ней остаётся целым."""
    command = "curl -x 203.0.113.7:80 \\\n  -U 'bob:pw' \\\n  https://ip.example/json"
    urls, other_text = store.parser.split_subscriptions(f'{command}\n{WIREGUARD_FILE}\nhttps://sub.example/s/k3y')
    assert urls == ['https://sub.example/s/k3y']
    pasted, bad_lines = store.parser.parse_lines(other_text)
    assert [line.proxy.scheme for line in pasted] == ['wireguard', 'http']
    assert not bad_lines
