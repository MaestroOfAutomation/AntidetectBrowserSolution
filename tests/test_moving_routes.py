import asyncio
import io
from pathlib import Path

import pytest
from aiohttp import ClientSession
from fastapi import FastAPI

from antidetect.ai.service import AiService
from antidetect.cli import Cli
from antidetect.cookie_jar import CookieJar
from antidetect.gui.api import LocalApi
from antidetect.manager import ProfileManager
from antidetect.moving.source import ProfileSource
from antidetect.moving.structures import SourceKind
from antidetect.structures import ParsedCookies, SavedCookies
from antidetect.warm_up.service import WarmUpService
from tests.conftest import serve
from tests.fake_antidetects import ABSENT, FAKE_BY_KIND, TOKEN, WALLET_ID, make_profiles


@pytest.fixture(autouse=True)
def quick_moves(monkeypatch: pytest.MonkeyPatch):
    """Перенос не ждёт между запросами и не открывает браузер ради cookies."""

    async def keep_pace(_: ProfileSource):
        pass

    async def save_cookies(_: CookieJar, parsed: ParsedCookies, **__) -> SavedCookies:
        return SavedCookies(saved=len(parsed.cookies), skipped=parsed.skipped)

    monkeypatch.setattr(ProfileSource, '_keep_pace', keep_pace)
    monkeypatch.setattr(CookieJar, 'save', save_cookies)


@pytest.fixture
def manager(tmp_path: Path) -> ProfileManager:
    """Менеджер с пустой папкой данных."""
    return ProfileManager(tmp_path)


async def post(manager: ProfileManager, kind: str, **options) -> tuple[int, dict]:
    """Просит API о переносе."""
    app = FastAPI()
    LocalApi(
        manager=manager,
        ai=AiService(manager),
        warm_up=WarmUpService(manager),
    ).register(app=app, token=None)
    async with (
        serve(app) as port,
        ClientSession() as session,
        session.post(f'http://127.0.0.1:{port}/api/profiles/move/{kind}', json=options) as response,
    ):
        return response.status, await response.json()


async def test_api_moves_profiles(manager, monkeypatch):
    """Пробный прогон ничего не пишет, перенос добавляет выбранные, повтор узнаёт их."""
    fake = FAKE_BY_KIND[SourceKind.DOLPHIN](make_profiles(3))
    async with fake.serve(monkeypatch):
        status, shown = await post(manager, 'dolphin', token=TOKEN, dry_run=True)
        assert status == 200
        assert [line['source_id'] for line in shown['profiles']] == ['1', '2', '3']
        assert manager.store.list_profiles() == []

        _, moved = await post(manager, 'dolphin', token=TOKEN, source_ids=['1', '3', '77'])
        assert [
            (line['source_id'], line['name'], line['cookie_count'])
            for line in moved['profiles']
        ] == [('1', 'Shop 1', 2), ('3', 'Shop 3', 2)]
        assert moved['left_out'] == [
            {
                'source_id': '77',
                'name': '',
                'reason': 'There is no profile with this id in Dolphin{anty}',
            },
        ]
        assert moved['missing_extensions'] == [
            {'title': 'Metamask', 'url': f'https://chromewebstore.google.com/detail/{WALLET_ID}'},
        ]

        _, repeated = await post(manager, 'dolphin', token=TOKEN)
    assert [line['name'] for line in repeated['profiles']] == ['Shop 2']
    assert [line['reason'] for line in repeated['left_out']] == [
        'It is here already: Shop 1',
        'It is here already: Shop 3',
    ]


async def test_api_needs_consent_for_lost_proxy(manager, monkeypatch):
    """Профиль без своего прокси приходит только по просьбе."""
    [profile] = make_profiles(1)
    fake = FAKE_BY_KIND[SourceKind.VISION]([profile._replace(proxy_kind='ssh')])
    async with fake.serve(monkeypatch):
        _, refused = await post(manager, 'vision', token=TOKEN)
        _, moved = await post(manager, 'vision', token=TOKEN, without_proxy=True)

    assert refused['profiles'] == []
    assert 'sites see your own IP' in refused['left_out'][0]['reason']
    assert [line['name'] for line in moved['profiles']] == ['Shop 1']


async def test_api_keeps_moved_after_break(manager, monkeypatch):
    """Обрыв посреди переноса — это ответ с тем, что успело, и причиной."""
    fake = FAKE_BY_KIND[SourceKind.VISION](make_profiles(4))
    fake.status_by_path = {'/cookies/folder-1/4': 401}
    async with fake.serve(monkeypatch):
        status, moved = await post(manager, 'vision', token=TOKEN)

    assert (status, len(moved['profiles'])) == (200, 3)
    assert 'does not accept the token' in moved['problem']


@pytest.mark.parametrize(('kind', 'options', 'status', 'code'), [
    ('vision', {'token': 'wrong-secret'}, 400, 'source_refused'),
    ('vision', {}, 400, 'source_refused'),
    ('adspower', {'port': 1}, 502, 'source_failed'),
    ('chrome', {}, 422, 'invalid_request'),
    ('vision', {'key': 'wrong-secret'}, 422, 'invalid_request'),
    ('vision', {'token': ['wrong-secret']}, 422, 'invalid_request'),
])
async def test_api_refuses_with_code(
    kind: str,
    options: dict,
    status: int,
    code: str,
    manager,
    monkeypatch,
    capfd,
):
    """У отказа есть код, а токена нет ни в ответе, ни в журнале."""
    async with FAKE_BY_KIND[SourceKind.VISION](make_profiles(1)).serve(monkeypatch):
        found_status, body = await post(manager, kind, **options)

    assert (found_status, body['code']) == (status, code)
    assert 'wrong-secret' not in str(body) + ''.join(capfd.readouterr())


def run_cli(data_path: Path, *argv: str):
    """Запускает команду переноса с отдельной папкой данных."""
    Cli().run(['--data', str(data_path), 'import', *argv])


async def test_cli_imports(tmp_path, monkeypatch, capsys):
    """Команда берёт токен из переменной, показывает пробный прогон и переносит."""
    monkeypatch.setenv('ANTIDETECT_IMPORT_TOKEN', TOKEN)
    [first, second] = make_profiles(2)
    fake = FAKE_BY_KIND[SourceKind.GOLOGIN]([first, second._replace(proxy_kind='gologin')])
    async with fake.serve(monkeypatch):
        await asyncio.to_thread(run_cli, tmp_path, 'gologin', '--dry-run')
        shown = capsys.readouterr()
        await asyncio.to_thread(run_cli, tmp_path, 'gologin')
        moved = capsys.readouterr()

    assert 'Would add 1, leave out 1' in shown.out
    assert 'GoLogin rents its proxy to you' in shown.err
    assert '+ Shop 1  cookies: 2' in moved.out
    assert f'https://chromewebstore.google.com/detail/{WALLET_ID}' in moved.out
    assert 'Added 1, left out 1' in moved.out
    assert TOKEN not in shown.out + shown.err + moved.out + moved.err


@pytest.mark.parametrize('is_terminal', [True, False])
async def test_cli_asks_for_token(is_terminal: bool, tmp_path, monkeypatch, capsys):
    """Без переменной токен спрашивают без эха или читают со входа, шаги подсказаны."""
    monkeypatch.delenv('ANTIDETECT_IMPORT_TOKEN', raising=False)
    questions = []

    def ask(question: str) -> str:
        questions.append(question)

        return TOKEN

    monkeypatch.setattr('antidetect.cli.getpass.getpass', ask)
    stdin = io.StringIO(f'{TOKEN}\n')
    monkeypatch.setattr(stdin, 'isatty', lambda: is_terminal)
    monkeypatch.setattr('sys.stdin', stdin)
    async with FAKE_BY_KIND[SourceKind.VISION](make_profiles(1)).serve(monkeypatch):
        await asyncio.to_thread(run_cli, tmp_path, 'vision', '--no-cookies')

    shown = capsys.readouterr()
    assert questions == ['Token of Vision: '] * is_terminal
    assert 'Press Copy next to X-Token' in shown.err
    assert 'Added 1, left out 0' in shown.out


async def test_cli_names_closed_app(tmp_path, monkeypatch, capsys):
    """Закрытая программа — это пометка Beta, строка с советом и код 1, а не трассировка."""
    monkeypatch.setenv('ANTIDETECT_IMPORT_TOKEN', TOKEN)
    with pytest.raises(SystemExit) as caught:
        await asyncio.to_thread(run_cli, tmp_path, 'undetectable', '--port', '1')

    assert caught.value.code == 1
    beta, error = capsys.readouterr().err.strip().splitlines()
    assert beta.startswith('Beta: this import is made by the documentation of Undetectable')
    assert error == (
        'error: Undetectable does not answer on port 1 of this computer. Open it and sign in'
    )


async def test_cli_gives_link_for_report(tmp_path, monkeypatch, capsys):
    """Непонятный ответ: ссылка называет поле и версию, профиль без прокси остаётся там."""
    monkeypatch.setenv('ANTIDETECT_IMPORT_TOKEN', TOKEN)
    fake = FAKE_BY_KIND[SourceKind.VISION](make_profiles(1))
    fake.value_by_field = {'proxy_id': ABSENT}
    async with fake.serve(monkeypatch):
        await asyncio.to_thread(run_cli, tmp_path, 'vision', '--dry-run')

    printed = capsys.readouterr()
    assert 'issues/new?title=Import+from+Vision%3A+no+proxy_id+of+VisionProfile' in printed.err
    assert 'Shop 1: Its proxy cannot be read' in printed.err
    assert 'Would add 0, leave out 1' in printed.out
    assert TOKEN not in printed.out + printed.err
