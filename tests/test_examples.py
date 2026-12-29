"""Примеры и docs/agents.md не расходятся с приложением: синтаксис, пути и параметры, без сети."""
import ast
import inspect
import json
import re
import subprocess
from pathlib import Path
from urllib.parse import parse_qsl

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from patchright._impl._driver import compute_driver_executable

from antidetect import AsyncAntidetect
from antidetect.ai.service import AiService
from antidetect.constants import HINT_BY_FOREIGN_ARGUMENT
from antidetect.gui.api import LocalApi
from antidetect.gui.api_structures import ErrorCode, RelayOptions
from antidetect.manager import ProfileManager
from antidetect.server.app import BrowserServer
from antidetect.server.structures import SessionOptions
from antidetect.structures import ProfileFields
from antidetect.warm_up.service import WarmUpService

REPO_PATH = Path(__file__).parents[1]
EXAMPLES_PATH = REPO_PATH / 'examples'
GUIDE_PATH = REPO_PATH / 'docs' / 'agents.md'
SERVED_GUIDE_PATH = REPO_PATH / 'antidetect' / 'gui' / 'agents.md'
# '…, f'http://{HOST}/api/profiles/{PROFILE}/reset?new_fingerprint=true'' -> метод, путь, параметры.
CALL_PATTERN = r'\b(GET|POST|PUT|PATCH|DELETE)\b[^\w/]*(?:f\W+)?(?:https?://)?[\w.:${}]*(/api/[\w/${}.-]*)(?:\?([\w=&]*))?'
SERVER_PATTERN = r':9222(?:/cdp)?\?(\w[^\s\'"`]*)'
RELAY_PATTERN = r'/cdp(/[\w${}.-]+)?\?([\w=&]+)'
FIRST_EXAMPLES = [
    'python/connect_playwright.py',
    'node/connect_playwright.mjs',
    'node/connect_puppeteer.mjs',
    'python/ai_task.py',
]


def list_examples(*suffixes: str) -> list[str]:
    """Имена файлов примеров: 'python/connect_playwright.py'."""
    return sorted(
        path.relative_to(EXAMPLES_PATH).as_posix()
        for path in EXAMPLES_PATH.glob('*/*')
        if path.suffix in suffixes
    )


def read_text(name: str) -> str:
    """Текст примера, в bash с подставленными адресами: '$API/profiles' -> 'http://…/api/profiles'."""
    text = (EXAMPLES_PATH / name).read_text(encoding='utf-8')
    for variable, address in re.findall(r'^(\w+)=(http\S+)$', text, flags=re.MULTILINE):
        text = text.replace(f'${variable}', address)

    return text


def blank_names(path: str) -> str:
    """Убирает имена из пути: '/api/profiles/{PROFILE}/start' -> '/api/profiles/*/start'."""
    return re.sub(r'\$?\{\w+\}|shop-\d|demo-\w+', '*', path)


@pytest.fixture
def parameters_by_call(tmp_path) -> dict[tuple[str, str], set[str]]:
    """Контракт приложения: параметры адреса по методу и пути."""
    app = FastAPI()
    manager = ProfileManager(tmp_path)
    LocalApi(manager=manager, ai=AiService(manager), warm_up=WarmUpService(manager)).register(app=app, token=None)
    contract = TestClient(app, base_url='http://127.0.0.1:8188').get('/api/openapi.json').json()
    server = BrowserServer(manager=manager, token=None, limit=1, idle_timeout_s=1.0, time_limit_s=None)

    return {
        (method.upper(), blank_names(path)): {
            parameter['name']
            for parameter in operation.get('parameters', [])
            if parameter['in'] == 'query'
        }
        for path, operations in {**contract['paths'], **server.generate_app().openapi()['paths']}.items()
        for method, operation in operations.items()
    }


@pytest.mark.parametrize('name', list_examples('.py'))
def test_python_example_compiles(name: str):
    """Пример на Python без ошибок синтаксиса."""
    compile(source=read_text(name), filename=name, mode='exec')


@pytest.mark.parametrize('name', list_examples('.mjs'))
def test_node_example_compiles(name: str):
    """Пример на JavaScript без ошибок синтаксиса."""
    node, _ = compute_driver_executable()

    subprocess.run([node, '--check', EXAMPLES_PATH / name], check=True, timeout=30)


@pytest.mark.parametrize('name', [*list_examples('.py', '.mjs', '.sh'), '../docs/agents.md'])
def test_example_calls_known_paths(name: str, parameters_by_call: dict[tuple[str, str], set[str]]):
    """Методы, пути и параметры из примера есть в контракте приложения."""
    for method, path, query in re.findall(CALL_PATTERN, read_text(name)):
        call = (method, blank_names(path))
        assert call in parameters_by_call
        assert {key for key, _ in parse_qsl(query)} <= parameters_by_call[call]


@pytest.mark.parametrize('name', [*list_examples('.py', '.mjs', '.sh'), '../docs/agents.md'])
def test_example_connects_with_known_parameters(name: str):
    """Реле берёт все параметры адреса, у одноразового профиля это ещё и поля профиля."""
    for profile, query in re.findall(RELAY_PATTERN, read_text(name)):
        known = set(RelayOptions.model_fields)
        if not profile:
            known |= set(ProfileFields.model_fields)
        assert {key for key, _ in parse_qsl(query)} <= known


@pytest.mark.parametrize('name', [*list_examples('.py', '.mjs', '.json', '.yaml'), '../docs/code.md'])
def test_example_knows_server_parameters(name: str):
    """Адреса сервера браузеров называют только его параметры и поля профиля."""
    known = {'token', *SessionOptions.model_fields, *ProfileFields.model_fields}
    for query in re.findall(SERVER_PATTERN, read_text(name)):
        assert {key for key, _ in parse_qsl(query, keep_blank_values=True)} <= known


def test_example_of_mcp_is_json():
    """Настройка для Playwright MCP читается как JSON."""
    servers = json.loads(read_text('server/playwright_mcp.json'))['mcpServers']

    assert ':9222?os=windows' in servers['playwright']['args'][-1]


def test_move_table_names_known_arguments():
    """Таблицы переезда в docs/code.md называют только существующие аргументы библиотеки."""
    text = (REPO_PATH / 'docs' / 'code.md').read_text(encoding='utf-8')
    _, section = text.split('\n## Move from Camoufox', maxsplit=1)
    rows = re.findall(r'^\| `[^|]+ \| ([^|]+)', section, flags=re.MULTILINE)
    names = {name for row in rows for name in re.findall(r'`(\w+)=', row)}

    assert names
    assert names <= set(inspect.signature(AsyncAntidetect).parameters)


def test_foreign_arguments_have_hints():
    """На каждый аргумент Camoufox и Playwright из docs/code.md ошибка отвечает делом и называет наши аргументы верно."""
    text = (REPO_PATH / 'docs' / 'code.md').read_text(encoding='utf-8')
    _, section = text.split('\n## Move from Camoufox', maxsplit=1)
    cells = re.findall(r'^\| ((?:`\w+(?:=[^`]*)?`(?:, )?)+) \|', section, flags=re.MULTILINE)
    cells += re.findall(r'^Leave out ([^:]+) and stealth', section, flags=re.MULTILINE)
    names = {name for cell in cells for name in re.findall(r'(?:`|, )([a-z]\w+)', cell)}
    known_names = set(inspect.signature(AsyncAntidetect).parameters)

    assert {'geoip', 'locale', 'user_data_dir', 'user_agent', 'timezone_id'} <= names
    assert names <= known_names | set(HINT_BY_FOREIGN_ARGUMENT)
    assert not known_names & set(HINT_BY_FOREIGN_ARGUMENT)
    assert set(re.findall(r'(\w+)=', ' '.join(HINT_BY_FOREIGN_ARGUMENT.values()))) <= known_names


def test_readme_lists_every_example():
    """В таблице examples/README.md есть каждый файл, и лишних в ней нет."""
    text = (EXAMPLES_PATH / 'README.md').read_text(encoding='utf-8')

    assert sorted(re.findall(r'\]\((\w+/\w+\.(?:py|mjs|sh))\)', text)) == list_examples('.py', '.mjs', '.sh')
    assert sorted(re.findall(r'`(?:python|node|bash) examples/(\S+)`', text)) == list_examples('.py', '.mjs', '.sh')


@pytest.mark.parametrize('name', FIRST_EXAMPLES)
def test_guide_repeats_first_examples(name: str):
    """Код подключения в docs/agents.md слово в слово из примера, без строки про установку."""
    _, code = read_text(name).split('\n', maxsplit=1)

    assert code in GUIDE_PATH.read_text(encoding='utf-8')


@pytest.mark.parametrize('name', ['agents.md', 'code.md'])
def test_guide_python_compiles(name: str):
    """Куски Python в руководствах без ошибок синтаксиса, await вне функции там для вставки в main()."""
    text = (REPO_PATH / 'docs' / name).read_text(encoding='utf-8')
    blocks = re.findall(r'```python\n(.*?)```', text, flags=re.DOTALL)

    assert blocks
    for block in blocks:
        compile(source=block, filename=name, mode='exec', flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)


def test_served_guide_is_same():
    """Приложение отдаёт /llms.txt из пакета: копия равна docs/agents.md."""
    assert SERVED_GUIDE_PATH.read_text(encoding='utf-8') == GUIDE_PATH.read_text(encoding='utf-8')


def test_guide_names_known_errors():
    """Все коды ошибок из таблицы docs/agents.md есть в приложении."""
    _, section = GUIDE_PATH.read_text(encoding='utf-8').split('\n## Errors\n')
    codes = re.findall(r'`([a-z]+_[a-z_]+)`', ''.join(re.findall(r'^\| (`.*?) \|', section, flags=re.MULTILINE)))

    assert codes
    assert set(codes) <= set(ErrorCode)


def test_guide_has_absolute_links():
    """Приложение отдаёт страницу как /llms.txt: относительные ссылки там никуда не ведут."""
    links = re.findall(r'\]\((.+?)\)', GUIDE_PATH.read_text(encoding='utf-8'))

    assert links
    assert [link for link in links if not link.startswith(('#', 'https://'))] == []
