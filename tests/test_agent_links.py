"""Подключение по ссылке и файлом: Cursor, VS Code, Claude Desktop, запись для реестра MCP и умение агента."""
import base64
import io
import json
import re
import zipfile
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from antidetect import __version__
from antidetect.agents.constants import SERVER_NAME, SKILL_MARK, TOOL_CARDS
from antidetect.agents.links import InstallLinks
from antidetect.ai.api_structures import StepKind

REPO_PATH = Path(__file__).parents[1]
SKILL_PATH = REPO_PATH / 'antidetect' / 'agents' / 'skill'
ENTRY = {'command': '/opt/Мои программы/antidetect', 'args': ['mcp', '--port', '8291']}
SECRET_ENTRY = ENTRY | {'env': {'ANTIDETECT_TOKEN': 's3cret'}}


def read_bundle(entry: dict) -> tuple[dict, zipfile.ZipFile]:
    """Описание расширения и его файлы."""
    bundle = zipfile.ZipFile(io.BytesIO(InstallLinks(entry).generate_bundle()))

    return json.loads(bundle.read('manifest.json')), bundle


def test_link_for_cursor():
    """Cursor берёт из ссылки имя и команду в base64."""
    query = parse_qs(urlsplit(InstallLinks(ENTRY).generate_cursor_link()).query)
    assert query['name'] == [SERVER_NAME]
    assert json.loads(base64.b64decode(query['config'][0])) == ENTRY


def test_link_for_vscode():
    """VS Code берёт из ссылки JSON с именем и командой."""
    link = InstallLinks(ENTRY).generate_vscode_link()
    assert json.loads(unquote(link.removeprefix('vscode:mcp/install?'))) == {'name': SERVER_NAME, 'type': 'stdio', **ENTRY}


def test_token_is_asked_for():
    """Токена нет ни в ссылке, ни в файле: программа спрашивает его сама, а Cursor спросить не умеет и ссылки не получает."""
    links = InstallLinks(SECRET_ENTRY)
    settings = json.loads(unquote(links.generate_vscode_link().removeprefix('vscode:mcp/install?')))
    manifest, _ = read_bundle(SECRET_ENTRY)
    assert links.generate_cursor_link() is None
    assert settings['env']['ANTIDETECT_TOKEN'] == f'${{input:{settings["inputs"][0]["id"]}}}'
    assert settings['inputs'][0]['password']
    assert manifest['server']['mcp_config']['env'] == {'ANTIDETECT_TOKEN': '${user_config.token}'}
    assert manifest['user_config']['token']['sensitive']
    assert 's3cret' not in json.dumps([settings, manifest])


def test_extension_for_claude_desktop():
    """В расширении есть всё, что оно называет, и его программу можно запустить."""
    manifest, bundle = read_bundle(ENTRY)
    server = manifest['server']
    assert {manifest['icon'], server['entry_point']} <= set(bundle.namelist())
    assert bundle.getinfo(server['entry_point']).external_attr >> 16 & 0o111
    assert server['mcp_config'] == {'command': ENTRY['command'], 'args': ENTRY['args']}
    assert manifest['version'] == __version__


def test_server_file_has_version():
    """server.json для реестра MCP называет ту версию приложения, которую выпускают."""
    entry = json.loads((REPO_PATH / 'server.json').read_text(encoding='utf-8'))
    assert {entry['version'], entry['packages'][0]['version']} == {__version__}
    assert len(entry['description']) <= 100
    # Реестр берёт пакет PyPI, только если это имя стоит в его readme.
    readme = (REPO_PATH / 'readme.md').read_text(encoding='utf-8')
    assert f'mcp-name: {entry["name"]} ' in readme


def test_skill_follows_standard():
    """Имя, длина описания и ссылки по стандарту Agent Skills, метка своего умения на месте."""
    text = (SKILL_PATH / 'SKILL.md').read_text(encoding='utf-8')
    _, header, body = text.split('---\n', maxsplit=2)
    assert f'name: {SERVER_NAME}\n' in header
    assert len(re.search(r'^description: (.*)$', header, flags=re.MULTILINE)[1]) <= 1024
    assert SKILL_MARK in header
    assert len(body.splitlines()) < 100
    links = set(re.findall(r'\]\((references/\S+)\)', body))
    assert links == {f'references/{path.name}' for path in (SKILL_PATH / 'references').iterdir()}


@pytest.mark.parametrize('path', sorted(SKILL_PATH.rglob('*.md')), ids=lambda path: path.stem)
def test_skill_names_real_things(path: Path):
    """Умение называет только те инструменты и шаги, которые есть."""
    text = path.read_text(encoding='utf-8')
    named_tools = set(re.findall(r'`([a-z]+_(?:profiles?|steps|page|text|screenshot|task|up))`', text))
    assert named_tools <= {card.name for card in TOOL_CARDS} | {'read_text'}
    if path.stem == 'pages':
        rows = re.findall(r'^\| (`.*?`) \|', text, flags=re.MULTILINE)
        named_steps = set(re.findall(r'`(\w+)`', ' '.join(rows))) - {'do'}
        assert named_steps == {kind.value for kind in StepKind}
