import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import ClassVar, NamedTuple

import pytest
from aiohttp import web

from antidetect.moving.constants import SOURCE_INFO_BY_KIND
from antidetect.moving.structures import SourceKind

TOKEN = 'token-of-a-person'
WALLET_ID = 'nkbihfbeogaeaoehlefnkodbefgpgknn'
EXPIRES = 1_900_000_000
ABSENT = object()


class FakeProfile(NamedTuple):
    """Профиль, каким он был у человека: каждый антидетект отдаёт его в своём виде."""
    number: int
    name: str
    folder: str = 'Shops'
    tag: str = 'ads'
    notes: str = 'Paid till May'
    host: str = '203.0.113.5'
    proxy_kind: str = 'socks5'
    has_proxy: bool = True
    rotate_url: str = 'https://seller.example/change?key=1'
    page: str = 'https://shop.example/login'
    system: str = 'windows'
    cookie_value: str = 'logged-in'


def make_profiles(count: int) -> list[FakeProfile]:
    """Профили с разными именами, прокси и cookies."""
    return [
        FakeProfile(
            number=number,
            name=f'Shop {number}',
            host=f'203.0.113.{number % 250 + 1}',
            cookie_value=f'user-{number}',
        )
        for number in range(1, count + 1)
    ]


class FakeAntidetect:
    """Сервер одного антидетекта, который отвечает так, как описано в его документации."""
    kind: ClassVar[SourceKind]
    header: ClassVar[str] = 'Authorization'
    header_start: ClassVar[str] = 'Bearer '
    needs_token: ClassVar[bool] = True

    def __init__(self, profiles: list[FakeProfile]):
        self.profiles: list[FakeProfile] = profiles
        self.paths: list[str] = []
        self.busy_count: int = 0
        self.status_by_path: dict[str, int] = {}
        self.value_by_field: dict[str, object] = {}
        self.port: int = 0

    @property
    def url(self) -> str:
        """Адрес облака: программа на том же порту отвечает под именем 127.0.0.1."""
        return f'http://localhost:{self.port}'

    def get_profile(self, number: str) -> FakeProfile:
        """Профиль по номеру из адреса или тела запроса."""
        return next(profile for profile in self.profiles if str(profile.number) == number)

    @staticmethod
    def make_cookies(profile: FakeProfile) -> list[dict]:
        """Cookies, как их пишет расширение браузера: живая, до закрытия и старая."""
        shared = {'domain': '.shop.example', 'path': '/', 'secure': True, 'httpOnly': True}

        return [
            {**shared, 'name': 'sid', 'value': profile.cookie_value, 'expirationDate': EXPIRES},
            {**shared, 'name': 'visit', 'value': '1', 'session': True},
            {**shared, 'name': 'old', 'value': '1', 'expirationDate': 1_000_000_000},
        ]

    def answer_busy(self) -> web.Response:
        """Просьба подождать."""
        return web.json_response({'message': 'Too Many Requests'}, status=429)

    def answer_refusal(self) -> web.Response:
        """Отказ неверному токену."""
        return web.json_response({'message': f'Bad token {TOKEN}'}, status=401)

    def routes(self) -> list[web.RouteDef]:
        """Адреса, которые знает этот антидетект."""
        raise NotImplementedError

    def patch(self, monkeypatch: pytest.MonkeyPatch):
        """Ведёт запросы к облаку на этот сервер, программе на компьютере хватает порта."""

    def change_fields(self, answer: object) -> object:
        """Ответ новой версии API: поля пропали или получили другой вид."""
        if isinstance(answer, list):
            return [self.change_fields(item) for item in answer]

        if not isinstance(answer, dict):
            return answer

        changed = {
            key: self.value_by_field.get(key, value)
            for key, value in answer.items()
        }

        return {
            key: value if key in self.value_by_field else self.change_fields(value)
            for key, value in changed.items()
            if value is not ABSENT
        }

    async def answer(self, request: web.Request, handler) -> web.StreamResponse:
        """Проверяет токен и нагрузку, как это делают настоящие."""
        self.paths.append(f'{request.method} {request.path_qs}')
        expected = f'{self.header_start}{TOKEN}'
        if self.needs_token and request.headers.get(self.header) != expected:
            return self.answer_refusal()

        if self.busy_count:
            self.busy_count -= 1
            return self.answer_busy()

        for part, status in self.status_by_path.items():
            if part in request.path_qs:
                return web.json_response({'message': 'Not today'}, status=status)

        return await handler(request)

    @asynccontextmanager
    async def serve(self, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
        """Держит сервер открытым на время проверки."""

        @web.middleware
        async def guard(request: web.Request, handler) -> web.StreamResponse:
            response = await self.answer(request, handler)
            if not self.value_by_field:
                return response

            return web.json_response(
                self.change_fields(json.loads(response.body)),
                status=response.status,
            )

        app = web.Application(middlewares=[guard])
        app.add_routes(self.routes())
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, '127.0.0.1', self.port)
        await site.start()
        self.port = runner.addresses[0][1]
        self.patch(monkeypatch)
        try:
            yield

        finally:
            await runner.cleanup()


class FakeDolphin(FakeAntidetect):
    """https://docs.dolphin-anty-cdn.com/openapi.yaml, версия 1.0.7."""
    kind = SourceKind.DOLPHIN
    page_size = 100

    def patch(self, monkeypatch: pytest.MonkeyPatch):
        """Три адреса облака."""
        module = 'antidetect.moving.dolphin'
        monkeypatch.setattr(f'{module}.DOLPHIN_URL', self.url)
        monkeypatch.setattr(f'{module}.DOLPHIN_PAGES_URL', f'{self.url}/api/v2/homepages')
        monkeypatch.setattr(f'{module}.DOLPHIN_COOKIES_URL', f'{self.url}/api/v1/cookies/export')

    @staticmethod
    def make_item(profile: FakeProfile, is_whole: bool) -> dict:
        """Профиль списка или целиком: в списке вместо ссылки прокси стоит true."""
        proxy = {
            'id': profile.number,
            'name': None,
            'type': profile.proxy_kind,
            'host': profile.host,
            'port': 1080,
            'login': 'bob',
            'password': 'p:w',
            'changeIpUrl': profile.rotate_url if is_whole else True,
        }
        item = {
            'id': profile.number,
            'teamId': 5,
            'name': profile.name,
            'tags': [profile.tag],
            'platform': profile.system,
            'browserType': 'anty',
            'mainWebsite': None,
            'proxy': proxy if profile.has_proxy else None,
            'folder': 71,
            'homepages': [{'id': profile.number, 'name': 'Login', 'order': 0}],
            'locale': {'mode': 'manual', 'value': 'de_DE'},
            'notes': {'content': f'<p>{profile.notes}</p>', 'color': 'blue', 'icon': None},
            'requirePassword': None,
            'cloudSyncDisabled': 0,
            'somethingNew': {'a': 1},
        }
        if is_whole:
            store_url = f'https://chromewebstore.google.com/detail/metamask/{WALLET_ID}'
            item['extensions'] = [{'url': store_url, 'type': 'url', 'hash': None}]

        return item

    async def list_profiles(self, request: web.Request) -> web.Response:
        """Страница списка, следующая прячется в курсоре."""
        assert request.query['with_proxy_credentials'] == 'true'
        start = int(request.query.get('cursor', '0'))
        end = start + self.page_size
        next_url = f'{self.url}/browser_profiles/list-cursor?limit=100&cursor={end}'

        return web.json_response({
            'data': [self.make_item(profile, is_whole=False) for profile in self.profiles[start:end]],
            'next_page_url': next_url if end < len(self.profiles) else None,
            'total': len(self.profiles),
        })

    async def get_whole(self, request: web.Request) -> web.Response:
        """Профиль целиком."""
        profile = self.get_profile(request.match_info['number'])

        return web.json_response({'data': self.make_item(profile, is_whole=True)})

    async def list_folders(self, _: web.Request) -> web.Response:
        """Папки."""
        folder = {'id': 71, 'name': self.profiles[0].folder, 'browserProfilesData': [{'id': 1}]}

        return web.json_response({'data': [folder]})

    async def list_pages(self, request: web.Request) -> web.Response:
        """Стартовые страницы, по 100."""
        start = (int(request.query['page']) - 1) * 100
        pages = [
            {'id': profile.number, 'name': 'Login', 'url': profile.page}
            for profile in self.profiles[start:start + 100]
        ]
        has_more = len(self.profiles) > start + 100

        return web.json_response({
            'data': pages,
            'next_page_url': f'{self.url}/api/v2/homepages?page=2' if has_more else None,
        })

    async def export_cookies(self, request: web.Request) -> web.Response:
        """Cookies с датами в миллисекундах."""
        body = await request.json()
        cookies = self.make_cookies(self.get_profile(str(body['browserProfileId'])))
        for cookie in cookies:
            cookie['expirationDate'] = cookie.get('expirationDate', -11_644_473_600) * 1000
            cookie['sameSite'] = 'lax'

        return web.json_response({'success': True, 'cookies': cookies})

    def routes(self) -> list[web.RouteDef]:
        """Адреса трёх серверов Dolphin."""
        return [
            web.get('/browser_profiles/list-cursor', self.list_profiles),
            web.get('/browser_profiles/{number}', self.get_whole),
            web.get('/folders', self.list_folders),
            web.get('/api/v2/homepages', self.list_pages),
            web.post('/api/v1/cookies/export', self.export_cookies),
        ]


class FakeAdsPower(FakeAntidetect):
    """https://localapi-doc-en.adspower.com/docs/Query-Profile-V2, всё с HTTP 200."""
    kind = SourceKind.ADSPOWER

    def answer_busy(self) -> web.Response:
        """Просьба подождать словами."""
        return web.json_response({'code': -1, 'msg': 'Too many request per second, please check'})

    def answer_refusal(self) -> web.Response:
        """Отказ неверному ключу."""
        return web.json_response({'code': -1, 'msg': 'Api_Key error', 'data': {}})

    @staticmethod
    def make_item(profile: FakeProfile) -> dict:
        """Профиль: чётные держат прокси у себя, нечётные знают только номер сохранённого."""
        is_saved = profile.has_proxy and profile.number % 2 == 1
        own = {
            'proxy_soft': 'other',
            'proxy_type': profile.proxy_kind,
            'proxy_host': profile.host,
            'proxy_port': '1080',
            'proxy_user': 'bob',
            'proxy_password': 'p:w',
            'proxy_url': profile.rotate_url,
        }
        none = {'proxy_soft': 'no_proxy'}

        return {
            'name': profile.name,
            'profile_id': str(profile.number),
            'profile_no': str(profile.number),
            'group_id': '10',
            'group_name': profile.folder,
            'remark': profile.notes,
            'platform': 'shop.example',
            'username': 'bob',
            'password': 'secret',
            'fbcc_proxy_acc_id': str(900 + profile.number) if is_saved else '0',
            'user_proxy_config': own if profile.has_proxy and not is_saved else none,
        }

    async def list_profiles(self, request: web.Request) -> web.Response:
        """Страница списка без общего числа."""
        body = await request.json()
        start = (body['page'] - 1) * body['limit']
        items = [
            self.make_item(profile)
            for profile in self.profiles[start:start + body['limit']]
        ]

        return web.json_response({'code': 0, 'msg': 'Success', 'data': {'list': items}})

    async def list_proxies(self, request: web.Request) -> web.Response:
        """Сохранённые прокси по номерам."""
        body = await request.json()
        items = [
            {
                'proxy_id': proxy_id,
                'type': self.get_profile(str(int(proxy_id) - 900)).proxy_kind,
                'host': self.get_profile(str(int(proxy_id) - 900)).host,
                'port': '1080',
                'user': 'bob',
                'password': 'p:w',
                'proxy_url': self.get_profile(str(int(proxy_id) - 900)).rotate_url,
            }
            for proxy_id in body['proxy_id']
        ]

        return web.json_response({'code': 0, 'msg': 'Success', 'data': {'list': items}})

    async def get_cookies(self, request: web.Request) -> web.Response:
        """Cookies строкой внутри JSON."""
        cookies = self.make_cookies(self.get_profile(request.query['profile_id']))
        for cookie in cookies:
            cookie['expires'] = cookie.pop('expirationDate', 0)
            cookie['sameSite'] = 'unspecified'

        return web.json_response({
            'code': 0,
            'msg': 'success',
            'data': {'profile_id': request.query['profile_id'], 'cookies': json.dumps(cookies)},
        })

    def routes(self) -> list[web.RouteDef]:
        """Адреса программы."""
        return [
            web.post('/api/v2/browser-profile/list', self.list_profiles),
            web.post('/api/v2/proxy-list/list', self.list_proxies),
            web.get('/api/v2/browser-profile/cookies', self.get_cookies),
        ]


class FakeOcto(FakeAntidetect):
    """https://docs.octobrowser.net/api/, cookies только из открытого браузера."""
    kind = SourceKind.OCTO
    header = 'X-Octo-Api-Token'
    header_start = ''

    def __init__(self, profiles: list[FakeProfile]):
        super().__init__(profiles)
        self.active: list[str] = []
        self.stopped: list[str] = []

    def patch(self, monkeypatch: pytest.MonkeyPatch):
        """Облако, программа на компьютере берёт порт из формы."""
        monkeypatch.setattr('antidetect.moving.octo.OCTO_URL', f'{self.url}/automation')

    def make_item(self, profile: FakeProfile) -> dict:
        """Поля, которые отдаёт список."""
        proxy = {
            'uuid': 'aa',
            'type': profile.proxy_kind,
            'host': profile.host,
            'port': 1080,
            'login': 'bob',
            'password': 'p:w',
            'change_ip_url': profile.rotate_url,
            'external_id': None,
        }

        return {
            'uuid': str(profile.number),
            'title': profile.name,
            'description': profile.notes,
            'proxy': proxy if profile.has_proxy else None,
            'start_pages': [profile.page],
            'tags': [profile.tag],
            'folder': 'b49b03b068c745ff88cfa3d3f1619e3c',
            'has_user_password': False,
        }

    async def list_profiles(self, request: web.Request) -> web.Response:
        """Страница списка: без fields пришли бы одни uuid."""
        assert 'title' in request.query['fields']
        page_len = int(request.query['page_len'])
        start = int(request.query['page']) * page_len
        items = [self.make_item(profile) for profile in self.profiles[start:start + page_len]]

        return web.json_response({
            'success': True,
            'msg': '',
            'data': items,
            'total_count': len(self.profiles),
            'page': int(request.query['page']),
            'code': None,
        })

    async def get_whole(self, request: web.Request) -> web.Response:
        """Профиль целиком, с системой и расширениями."""
        profile = self.get_profile(request.match_info['number'])
        fingerprint = {
            'os': 'win' if profile.system == 'windows' else profile.system,
            'languages': {'type': 'manual', 'data': ['[de-DE] German (Germany)']},
        }
        item = self.make_item(profile) | {
            'fingerprint': fingerprint,
            'extensions': ['54d6ff5042c545b990349a7a7e653e81@2.0.12'],
        }

        return web.json_response({'success': True, 'msg': '', 'data': item})

    async def list_folders(self, _: web.Request) -> web.Response:
        """Папки."""
        folder = {'uuid': 'b49b03b068c745ff88cfa3d3f1619e3c', 'name': self.profiles[0].folder}

        return web.json_response({'success': True, 'msg': '', 'data': [folder]})

    async def list_extensions(self, _: web.Request) -> web.Response:
        """Расширения команды."""
        extension = {
            'uuid': '54d6ff5042c545b990349a7a7e653e81@2.0.12',
            'name': 'Google Translate',
            'version': '2.0.12',
        }

        return web.json_response({'success': True, 'msg': '', 'data': [extension]})

    async def list_active(self, _: web.Request) -> web.Response:
        """Открытые сейчас профили."""
        return web.json_response([{'uuid': number, 'state': 'STARTED'} for number in self.active])

    async def start(self, request: web.Request) -> web.Response:
        """Открывает браузер без окна."""
        body = await request.json()
        assert body['headless']
        assert body['debug_port']
        self.active.append(body['uuid'])

        return web.json_response({
            'uuid': body['uuid'],
            'state': 'STARTED',
            'ws_endpoint': f'ws://127.0.0.1:{self.port}/devtools/{body["uuid"]}',
            'connection_data': {'ip': '203.0.113.5'},
        })

    async def stop(self, request: web.Request) -> web.Response:
        """Закрывает браузер."""
        body = await request.json()
        self.active.remove(body['uuid'])
        self.stopped.append(body['uuid'])

        return web.json_response({'msg': 'Profile stopped'})

    async def debug(self, request: web.Request) -> web.WebSocketResponse:
        """Протокол devtools открытого браузера, сначала приходит чужое событие."""
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        async for message in socket:
            command = message.json()
            cookies = [
                {
                    'name': cookie['name'],
                    'value': cookie['value'],
                    'domain': cookie['domain'],
                    'path': '/',
                    'expires': cookie.get('expirationDate', -1),
                    'httpOnly': True,
                    'secure': cookie['secure'],
                    'session': 'expirationDate' not in cookie,
                    'sameSite': 'Lax',
                }
                for cookie in self.make_cookies(self.get_profile(request.match_info['number']))
            ]
            await socket.send_json({'method': 'Target.targetCreated', 'params': {}})
            await socket.send_json({'id': command['id'], 'result': {'cookies': cookies}})

        return socket

    async def answer(self, request: web.Request, handler) -> web.StreamResponse:
        """Программа на компьютере и её браузеры токена не спрашивают."""
        if request.path.startswith('/automation'):
            return await super().answer(request, handler)

        self.paths.append(f'{request.method} {request.path_qs}')

        return await handler(request)

    def routes(self) -> list[web.RouteDef]:
        """Адреса облака и программы."""
        return [
            web.get('/automation/profiles', self.list_profiles),
            web.get('/automation/profiles/{number}', self.get_whole),
            web.get('/automation/folders', self.list_folders),
            web.get('/automation/teams/extensions', self.list_extensions),
            web.get('/api/profiles/active', self.list_active),
            web.post('/api/profiles/start', self.start),
            web.post('/api/profiles/stop', self.stop),
            web.get('/devtools/{number}', self.debug),
        ]


class FakeGoLogin(FakeAntidetect):
    """https://docs-download.gologin.com/openapi.json."""
    kind = SourceKind.GOLOGIN

    def patch(self, monkeypatch: pytest.MonkeyPatch):
        """Адрес облака."""
        monkeypatch.setattr('antidetect.moving.gologin.GOLOGIN_URL', self.url)

    @staticmethod
    def make_item(profile: FakeProfile, is_whole: bool) -> dict:
        """Профиль списка без логина прокси или целиком."""
        proxy = {
            'id': '6201422450e3b9cd602f24e1',
            'mode': profile.proxy_kind,
            'host': profile.host,
            'port': 1080,
            'username': 'bob',
            'password': 'p:w',
            'changeIpUrl': profile.rotate_url,
        }
        system = {'windows': 'win', 'macos': 'mac', 'linux': 'lin'}.get(profile.system, profile.system)
        item = {
            'id': str(profile.number),
            'name': profile.name,
            'notes': profile.notes,
            'os': system,
            'navigator': {'language': 'de-DE,de;q=0.9', 'platform': 'Win32'},
            'autoLang': False,
            'proxyEnabled': profile.has_proxy,
            'chromeExtensions': [WALLET_ID],
        }
        if is_whole:
            return item | {
                'startUrl': profile.page,
                'proxy': proxy if profile.has_proxy else {'mode': 'none'},
            }

        return item | {
            'role': 'owner',
            'proxyType': profile.proxy_kind if profile.has_proxy else 'none',
            'host': profile.host,
            'port': 1080,
            'folders': ['64f1c0a2b7d3e80012345678'],
            'tags': [profile.tag],
        }

    async def list_profiles(self, request: web.Request) -> web.Response:
        """Страница списка, по 30."""
        start = (int(request.query['page']) - 1) * 30

        return web.json_response({
            'profiles': [
                self.make_item(profile, is_whole=False)
                for profile in self.profiles[start:start + 30]
            ],
            'allProfilesCount': len(self.profiles),
        })

    async def get_whole(self, request: web.Request) -> web.Response:
        """Профиль целиком."""
        profile = self.get_profile(request.match_info['number'])

        return web.json_response(self.make_item(profile, is_whole=True))

    async def list_folders(self, _: web.Request) -> web.Response:
        """Папки."""
        return web.json_response([
            {'id': '64f1c0a2b7d3e80012345678', 'name': self.profiles[0].folder},
        ])

    async def get_cookies(self, request: web.Request) -> web.Response:
        """Cookies."""
        return web.json_response(self.make_cookies(self.get_profile(request.match_info['number'])))

    def routes(self) -> list[web.RouteDef]:
        """Адреса облака."""
        return [
            web.get('/browser/v2', self.list_profiles),
            web.get('/browser/{number}', self.get_whole),
            web.get('/browser/{number}/cookies', self.get_cookies),
            web.get('/folders', self.list_folders),
        ]


class FakeMultilogin(FakeAntidetect):
    """https://documenter.getpostman.com/view/28533318/2s946h9Cv9."""
    kind = SourceKind.MULTILOGIN

    def patch(self, monkeypatch: pytest.MonkeyPatch):
        """Облако и программа на компьютере."""
        monkeypatch.setattr('antidetect.moving.multilogin.MULTILOGIN_URL', self.url)
        monkeypatch.setattr('antidetect.moving.multilogin.MULTILOGIN_APP_URL', f'{self.url}/app')

    @staticmethod
    def wrap(content: dict) -> web.Response:
        """Ответ с их обёрткой."""
        status = {'error_code': '', 'http_code': 200, 'message': ''}

        return web.json_response({'status': status, 'data': content})

    def answer_refusal(self) -> web.Response:
        """Отказ неверному токену."""
        status = {'error_code': 'UNAUTHORIZED', 'http_code': 401, 'message': 'Wrong token'}

        return web.json_response({'status': status}, status=401)

    async def list_folders(self, _: web.Request) -> web.Response:
        """Папки."""
        folder = {'folder_id': 'f-1', 'name': self.profiles[0].folder if self.profiles else ''}

        return self.wrap({'folders': [folder]})

    async def search(self, request: web.Request) -> web.Response:
        """Страница поиска, настроек в ней нет."""
        body = await request.json()
        page = self.profiles[body['offset']:body['offset'] + body['limit']]
        items = [
            {
                'id': str(profile.number),
                'name': profile.name,
                'notes': profile.notes,
                'os_type': profile.system,
                'browser_type': 'mimic',
                'folder_id': 'f-1',
                'password_protected': False,
                'is_local': False,
            }
            for profile in page
        ]

        return self.wrap({'profiles': items, 'total_count': len(self.profiles)})

    async def get_metas(self, request: web.Request) -> web.Response:
        """Настройки профилей по их номерам."""
        body = await request.json()
        items = []
        for number in body['ids']:
            profile = self.get_profile(number)
            proxy = {
                'type': profile.proxy_kind,
                'host': profile.host,
                'port': 1080,
                'username': 'bob',
                'password': 'p:w',
                'save_traffic': False,
            }
            parameters = {
                'flags': {
                    'proxy_masking': 'custom' if profile.has_proxy else 'disabled',
                    'localization_masking': 'custom',
                },
                'fingerprint': {'localization': {'locale': 'de-DE', 'languages': 'de-DE'}},
                'custom_start_urls': [profile.page],
            }
            if profile.has_proxy:
                parameters['proxy'] = proxy
            items.append({'id': number, 'name': profile.name, 'parameters': parameters})

        return self.wrap({'profiles': items})

    async def get_version(self, _: web.Request) -> web.Response:
        """Версия программы."""
        return self.wrap({'env': 'prod', 'version': '1.11.1'})

    async def export_cookies(self, request: web.Request) -> web.Response:
        """Cookies строкой внутри JSON."""
        body = await request.json()
        assert body['folder_id'] == 'f-1'
        cookies = self.make_cookies(self.get_profile(body['profile_id']))

        return self.wrap({'cookies': json.dumps(cookies), 'profile_id': body['profile_id']})

    def routes(self) -> list[web.RouteDef]:
        """Адреса облака и программы."""
        return [
            web.get('/workspace/folders', self.list_folders),
            web.post('/profile/search', self.search),
            web.post('/profile/metas', self.get_metas),
            web.get('/app/api/v1/version', self.get_version),
            web.post('/app/api/v1/cookie_export', self.export_cookies),
        ]


class FakeMoreLogin(FakeAntidetect):
    """https://guide.morelogin.com/api-reference/browser/local-api, отказы с HTTP 200."""
    kind = SourceKind.MORELOGIN
    header_start = ''

    @staticmethod
    def wrap(content: object) -> web.Response:
        """Ответ с их обёрткой."""
        return web.json_response({'code': 0, 'msg': None, 'data': content, 'requestId': 'r'})

    def answer_busy(self) -> web.Response:
        """Просьба подождать кодом 35000."""
        return web.json_response({'code': 35000, 'msg': 'API requests are too frequent.'})

    def answer_refusal(self) -> web.Response:
        """Отказ неверному токену."""
        return web.json_response({'code': 99002, 'msg': 'Permission denied', 'data': None})

    @staticmethod
    def make_item(profile: FakeProfile) -> dict:
        """Профиль списка."""
        proxy = {
            'id': '7',
            'proxyType': {'http': 0, 'https': 1, 'socks5': 2, 'ssh': 3}[profile.proxy_kind],
            'proxyProvider': 2,
            'proxyIp': profile.host,
            'proxyPort': 1080,
            'username': 'bob',
            'password': 'p:w',
            'refreshUrl': profile.rotate_url,
        }

        return {
            'id': str(profile.number),
            'envName': profile.name,
            'groupId': '3',
            'groupName': profile.folder,
            'tagInfos': [{'id': '4', 'tagName': profile.tag}],
            'envRemark': profile.notes,
            'proxyId': '7' if profile.has_proxy else '0',
            'proxy': proxy if profile.has_proxy else None,
        }

    async def list_profiles(self, request: web.Request) -> web.Response:
        """Страница списка."""
        body = await request.json()
        start = (body['pageNo'] - 1) * body['pageSize']
        page = self.profiles[start:start + body['pageSize']]

        return self.wrap({
            'total': str(len(self.profiles)),
            'current': str(body['pageNo']),
            'pages': '1',
            'dataList': [self.make_item(profile) for profile in page],
        })

    async def get_whole(self, request: web.Request) -> web.Response:
        """Профиль целиком: прокси в нём только номером."""
        body = await request.json()
        profile = self.get_profile(body['envId'])
        numbers = {'windows': 1, 'macos': 2, 'android': 3, 'ios': 4, 'linux': 5}
        item = self.make_item(profile) | {
            'operatorSystemId': numbers[profile.system],
            'afterStartupConfig': {'afterStartup': 2, 'autoOpenUrls': [profile.page]},
            'cookies': json.dumps(self.make_cookies(profile)),
            'advancedSetting': {},
        }
        del item['proxy']

        return self.wrap(item)

    def routes(self) -> list[web.RouteDef]:
        """Адреса программы."""
        return [
            web.post('/api/env/page', self.list_profiles),
            web.post('/api/env/detail', self.get_whole),
        ]


class FakeVision(FakeAntidetect):
    """https://docs.browser.vision/api-reference."""
    kind = SourceKind.VISION
    header = 'X-Token'
    header_start = ''

    def patch(self, monkeypatch: pytest.MonkeyPatch):
        """Адрес облака."""
        monkeypatch.setattr('antidetect.moving.vision.VISION_URL', self.url)

    async def list_folders(self, _: web.Request) -> web.Response:
        """Две папки, вторая пустая."""
        folder = self.profiles[0].folder if self.profiles else ''

        return web.json_response({'data': [
            {'id': 'folder-1', 'folder_name': folder, 'deleted_at': None},
            {'id': 'folder-2', 'folder_name': 'Empty', 'deleted_at': None},
        ]})

    async def list_profiles(self, request: web.Request) -> web.Response:
        """Страница папки, прокси только номером."""
        is_empty = request.match_info['folder'] == 'folder-2'
        profiles = [] if is_empty else self.profiles
        start = int(request.query['pn']) * int(request.query['ps'])
        items = [
            {
                'id': str(profile.number),
                'folder_id': 'folder-1',
                'proxy_id': f'proxy-{profile.number}' if profile.has_proxy else None,
                'profile_name': profile.name,
                'profile_notes': profile.notes,
                'profile_tags': [profile.tag],
                'browser': 'chrome',
                'platform': profile.system,
                'proxy': None,
            }
            for profile in profiles[start:start + int(request.query['ps'])]
        ]

        return web.json_response({'data': {'total': len(profiles), 'items': items}})

    async def list_proxies(self, _: web.Request) -> web.Response:
        """Прокси папки."""
        return web.json_response({'data': [
            {
                'id': f'proxy-{profile.number}',
                'proxy_name': 'Proxy',
                'proxy_type': profile.proxy_kind.upper(),
                'proxy_ip': profile.host,
                'proxy_port': 1080,
                'proxy_username': 'bob',
                'proxy_password': 'p:w',
                'update_url': profile.rotate_url,
                'geo_info': None,
            }
            for profile in self.profiles
        ]})

    async def get_cookies(self, request: web.Request) -> web.Response:
        """Cookies без флагов."""
        cookies = self.make_cookies(self.get_profile(request.match_info['number']))

        return web.json_response({'data': [
            {
                'name': cookie['name'],
                'value': cookie['value'],
                'path': '/',
                'domain': cookie['domain'],
                'expires': cookie.get('expirationDate', 0),
            }
            for cookie in cookies
        ]})

    def routes(self) -> list[web.RouteDef]:
        """Адреса облака."""
        return [
            web.get('/folders', self.list_folders),
            web.get('/folders/{folder}/profiles', self.list_profiles),
            web.get('/folders/{folder}/proxies', self.list_proxies),
            web.get('/cookies/{folder}/{number}', self.get_cookies),
        ]


class FakeUndetectable(FakeAntidetect):
    """https://docs.undetectable.io/undetectable-local-api.openapi.json, версия 1.5."""
    kind = SourceKind.UNDETECTABLE
    needs_token = False

    @staticmethod
    def wrap(content: object) -> web.Response:
        """Ответ с их обёрткой."""
        return web.json_response({'code': 0, 'status': 'success', 'data': content})

    async def list_profiles(self, _: web.Request) -> web.Response:
        """Все профили сразу, ключи — их номера."""
        return self.wrap({
            str(profile.number): {'name': profile.name, 'status': 'Available', 'debug_port': ''}
            for profile in self.profiles
        })

    async def get_whole(self, request: web.Request) -> web.Response:
        """Профиль целиком: у чётных прокси строкой, у нечётных номер сохранённого."""
        profile = self.get_profile(request.match_info['number'])
        proxy = f'{profile.proxy_kind}://{profile.host}:1080:bob:p:w'
        if profile.number % 2:
            proxy = str(900 + profile.number)

        return self.wrap({
            'name': profile.name,
            'proxy': proxy if profile.has_proxy else 'none',
            'folder': profile.folder,
            'tags': [profile.tag],
            'notes': profile.notes,
            'os': {'windows': 'Windows 10', 'macos': 'MacOS 14'}.get(profile.system, profile.system),
            'language': 'en-US,en;q=0.9',
        })

    async def list_proxies(self, _: web.Request) -> web.Response:
        """Сохранённые прокси."""
        return self.wrap({
            str(900 + profile.number): {
                'host': profile.host,
                'login': 'bob',
                'password': 'p:w',
                'port': 1080,
                'type': profile.proxy_kind,
                'ipchangelink': profile.rotate_url,
            }
            for profile in self.profiles
        })

    async def get_cookies(self, request: web.Request) -> web.Response:
        """Cookies с их написанием samesite."""
        cookies = self.make_cookies(self.get_profile(request.match_info['number']))
        for cookie in cookies:
            cookie['samesite'] = 'Unspecefied'

        return self.wrap({'cookies': cookies})

    def routes(self) -> list[web.RouteDef]:
        """Адреса программы."""
        return [
            web.get('/list', self.list_profiles),
            web.get('/profile/getinfo/{number}', self.get_whole),
            web.get('/proxies/list', self.list_proxies),
            web.get('/profile/cookies/{number}', self.get_cookies),
        ]


FAKE_BY_KIND: dict[SourceKind, type[FakeAntidetect]] = {
    fake.kind: fake
    for fake in (
        FakeDolphin,
        FakeAdsPower,
        FakeOcto,
        FakeGoLogin,
        FakeMultilogin,
        FakeMoreLogin,
        FakeVision,
        FakeUndetectable,
    )
}
assert FAKE_BY_KIND.keys() == SOURCE_INFO_BY_KIND.keys()
