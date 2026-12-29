"""Подключение к Claude Code, Codex, Cursor, OpenCode и Gemini CLI: чужие настройки целы, битый файл не тронут, всё обратимо."""
import json
import shlex
import sys
import tomllib
import zipfile
from collections.abc import Callable
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from antidetect import __version__
from antidetect.agents.app_client import AppClient
from antidetect.agents.commented_json import CommentedJson
from antidetect.agents.connector import AgentConnector, ConnectError
from antidetect.agents.constants import COPY_SUFFIX
from antidetect.agents.doctor import AgentDoctor
from antidetect.agents.structures import AgentKind, InstallKind
from antidetect.ai.client import AiTaskError
from antidetect.cli import Cli
from antidetect.install import Installation, ShortcutError
from antidetect.store import Store
from antidetect.structures import HealthState

COMMAND = '/opt/anti "x"/antidetect'
FILE_BY_KIND = {
    AgentKind.CLAUDE: '.claude.json',
    AgentKind.CODEX: '.codex/config.toml',
    AgentKind.CURSOR: '.cursor/mcp.json',
    AgentKind.OPENCODE: '.config/opencode/opencode.json',
    AgentKind.GEMINI: '.gemini/settings.json',
}
SKILL_BY_KIND = {
    AgentKind.CLAUDE: '.claude/skills/antidetect/SKILL.md',
    AgentKind.CODEX: '.agents/skills/antidetect/SKILL.md',
    AgentKind.CURSOR: '.cursor/skills/antidetect/SKILL.md',
    AgentKind.OPENCODE: '.config/opencode/skills/antidetect/SKILL.md',
    AgentKind.GEMINI: '.gemini/skills/antidetect/SKILL.md',
}
FOREIGN_JSON = '{\n\t"theme": "тёмная",\n\t"mcpServers": {\n\t\t"docs": {"url": "https://docs.example/mcp"}\n\t}\n}\n'
FOREIGN_TOML = """\
# мои настройки
model = "gpt"

[mcp_servers.docs] # справка
url = "https://docs.example/mcp"

[projects."/home/ann/shop"]
trust_level = "trusted"
"""
FOREIGN_OPENCODE = """\
{
    // мои настройки
    "theme": "тёмная", /* ночь */
    "mcp": {
        "docs": {"type": "remote", "url": "https://docs.example/mcp"}, // справка
    },
}
"""
Make = Callable[..., AgentConnector]


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Чужая домашняя папка: настоящие настройки этого компьютера тест не видит, программ на нём нет."""
    home = tmp_path / 'home'
    for name in ('.claude', '.codex', '.cursor', '.config/opencode', '.gemini'):
        (home / name).mkdir(parents=True)
    monkeypatch.setattr(Path, 'home', lambda: home)
    monkeypatch.setattr('antidetect.agents.connector.PROGRAM_FOLDERS', ('~/bin',))
    monkeypatch.setenv('PATH', str(home / 'bin'))
    monkeypatch.setattr(Installation, 'determine_command', lambda _: [COMMAND])
    monkeypatch.setattr(Store, 'determine_usual_path', staticmethod(lambda: home / 'app-data'))
    for name in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'XDG_CONFIG_HOME', 'ANTIDETECT_HOME', 'ANTIDETECT_TOKEN'):
        monkeypatch.delenv(name, raising=False)

    return home


@pytest.fixture
def make_connector(home: Path) -> Make:
    """Подключение для приложения с обычной папкой данных."""

    def make(port: int | None = None, token: str | None = None, data_path: Path | None = None) -> AgentConnector:
        return AgentConnector(store=Store(data_path or Store.determine_usual_path()), port=port, token=token)

    return make


def write_foreign(path: Path) -> str:
    """Настройки программы, в которых уже есть чужое."""
    text = {'config': FOREIGN_TOML, 'opencode': FOREIGN_OPENCODE}.get(path.stem, FOREIGN_JSON)
    path.write_text(text, encoding='utf-8')

    return text


def read_servers(path: Path) -> dict[str, dict]:
    """Серверы MCP из настроек программы."""
    text = path.read_text(encoding='utf-8')

    if path.stem == 'opencode':
        return CommentedJson(text).read()['mcp']

    return tomllib.loads(text)['mcp_servers'] if path.suffix == '.toml' else json.loads(text)['mcpServers']


def read_command(entry: dict) -> list[str]:
    """Команда записи: у OpenCode она одним списком, у остальных программа и доводы отдельно."""
    return entry['command'] if isinstance(entry['command'], list) else [entry['command'], *entry['args']]


@pytest.mark.parametrize('kind', AgentKind)
@pytest.mark.parametrize('is_empty', [True, False])
def test_connect_and_back(make_connector: Make, home: Path, kind: AgentKind, is_empty: bool):
    """Подключение добавляет один свой ключ и умение, отключение убирает их. Чужое на месте, старый файл лежит рядом."""
    path = home / FILE_BY_KIND[kind]
    text = '' if is_empty else write_foreign(path)
    connector = make_connector()
    assert not any(state.is_connected for state in connector.list_states())
    connector.connect(kind)
    servers = read_servers(path)
    key = connector.book.find_access(kind).key
    assert read_command(servers['antidetect']) == [COMMAND, 'mcp', '--agent', key]
    assert [state.kind for state in connector.list_states() if state.is_connected] == [kind]
    skill_path = home / SKILL_BY_KIND[kind]
    assert skill_path.read_text(encoding='utf-8').startswith('---\nname: antidetect\n')
    if not is_empty:
        assert path.with_name(f'{path.name}{COPY_SUFFIX}').read_text(encoding='utf-8') == text
    connector.disconnect(kind)
    assert not any(state.is_connected for state in connector.list_states())
    assert not skill_path.parent.exists()
    assert not path.with_name(f'{path.name}{COPY_SUFFIX}').exists()
    assert connector.book.find_program(key) is None
    if is_empty:
        assert 'antidetect' not in path.read_text(encoding='utf-8')
    elif kind in {AgentKind.CODEX, AgentKind.OPENCODE}:
        assert path.read_text(encoding='utf-8') == text
    else:
        assert json.loads(path.read_text(encoding='utf-8')) == json.loads(text)
        assert 'тёмная' in path.read_text(encoding='utf-8')


@pytest.mark.parametrize('kind', AgentKind)
def test_second_connect_changes_nothing(make_connector: Make, home: Path, kind: AgentKind):
    """Повторное нажатие не переписывает файл, а новый порт или токен заменяет прежнюю запись, не добавляя вторую."""
    path = home / FILE_BY_KIND[kind]
    write_foreign(path)
    make_connector().connect(kind)
    written_at = path.stat().st_mtime_ns
    make_connector().connect(kind)
    assert path.stat().st_mtime_ns == written_at
    text = path.read_text(encoding='utf-8')
    moved = make_connector(port=9000, token='s3cret')
    assert not any(state.is_connected for state in moved.list_states())
    moved.connect(kind)
    servers = read_servers(path)
    assert set(servers) == {'docs', 'antidetect'}
    key = moved.book.find_access(kind).key
    entry = servers['antidetect']
    assert read_command(entry)[1:] == ['mcp', '--agent', key, '--port', '9000']
    assert entry.get('env', entry.get('environment')) == {'ANTIDETECT_TOKEN': 's3cret'}
    copy_text = path.with_name(f'{path.name}{COPY_SUFFIX}').read_text(encoding='utf-8')
    assert copy_text in (FOREIGN_JSON, FOREIGN_TOML, FOREIGN_OPENCODE)
    assert key in text
    moved.disconnect(kind)
    assert list(read_servers(path)) == ['docs']


@pytest.mark.parametrize(('kind', 'text', 'words'), [
    (AgentKind.CLAUDE, '{"mcpServers": {', 'has a mistake'),
    (AgentKind.CURSOR, '{"mcpServers": {}} // мои серверы', 'has a mistake'),
    (AgentKind.CURSOR, '[]', 'unknown form'),
    (AgentKind.CURSOR, '{"mcpServers": []}', 'unknown form'),
    (AgentKind.OPENCODE, '{"mcp": {', 'has a mistake'),
    (AgentKind.OPENCODE, '{"mcp": []}', 'unknown form'),
    (AgentKind.CODEX, 'model = ', 'has a mistake'),
    (AgentKind.CODEX, 'mcp_servers = {docs = {url = "https://docs.example"}}\n', 'form that the app does not change'),
    (AgentKind.CODEX, 'mcp_servers.antidetect.command = "old"\n', 'form that the app does not change'),
])
def test_unclear_file_is_left_alone(make_connector: Make, home: Path, kind: AgentKind, text: str, words: str):
    """Файл с ошибкой или в незнакомом виде остаётся байт в байт, причина названа вместе с путём."""
    path = home / FILE_BY_KIND[kind]
    path.write_text(text, encoding='utf-8')
    with pytest.raises(ConnectError, match=words) as caught:
        make_connector().connect(kind)
    assert str(path) in str(caught.value)
    assert path.read_text(encoding='utf-8') == text
    assert [other.name for other in path.parent.iterdir() if other.name.startswith(path.name)] == [path.name]
    assert not (home / SKILL_BY_KIND[kind]).exists()


def test_old_table_of_codex_is_replaced(make_connector: Make, home: Path):
    """Прежние таблицы приложения уходят целиком, комментарии и соседние таблицы остаются."""
    path = home / FILE_BY_KIND[AgentKind.CODEX]
    path.write_text(
        '[mcp_servers."antidetect"]\ncommand = "old"\n\n[mcp_servers.antidetect.env]\nA = "1"\n# про другое\n'
        '[mcp_servers.antidetect2]\ncommand = "other"\n',
        encoding='utf-8',
    )
    make_connector().connect(AgentKind.CODEX)
    servers = read_servers(path)
    assert servers['antidetect2'] == {'command': 'other'}
    assert servers['antidetect'] == {
        'command': COMMAND,
        'args': ['mcp', '--agent', make_connector().book.find_access(AgentKind.CODEX).key],
        'tool_timeout_sec': 180,
    }
    assert '# про другое' in path.read_text(encoding='utf-8')


def test_entry_of_opencode(make_connector: Make, home: Path):
    """Форма, которую читают и первая, и вторая версия OpenCode. Без timeout первая ждёт ответа пять секунд."""
    make_connector().connect(AgentKind.OPENCODE)
    key = make_connector().book.find_access(AgentKind.OPENCODE).key
    assert json.loads((home / FILE_BY_KIND[AgentKind.OPENCODE]).read_text(encoding='utf-8')) == {'mcp': {'antidetect': {
        'type': 'local', 'command': [COMMAND, 'mcp', '--agent', key], 'timeout': 180_000,
    }}}


@pytest.mark.parametrize(('names', 'changed'), [
    ([], 'opencode.json'),
    (['opencode.jsonc'], 'opencode.jsonc'),
    (['opencode.json', 'opencode.jsonc'], 'opencode.json'),
])
def test_file_of_opencode(
    make_connector: Make, home: Path, monkeypatch: pytest.MonkeyPatch, names: list[str], changed: str,
):
    """OpenCode складывает оба файла: запись одна, второй файл не тронут. Папку человек мог перенести."""
    folder = home / 'settings' / 'opencode'
    folder.mkdir(parents=True)
    monkeypatch.setenv('XDG_CONFIG_HOME', str(folder.parent))
    for name in names:
        write_foreign(folder / name)
    connector = make_connector()
    connector.connect(AgentKind.OPENCODE)
    assert [path.name for path in folder.glob('opencode.json*') if '"antidetect"' in path.read_text(encoding='utf-8')] == [changed]
    assert (folder / 'skills' / 'antidetect' / 'SKILL.md').exists()
    connector.disconnect(AgentKind.OPENCODE)
    assert all((folder / name).read_text(encoding='utf-8') == FOREIGN_OPENCODE for name in names)


@pytest.mark.parametrize('text', [
    '', '{}', '{ }\n', '{"mcp": {}}', '{"mcp":{"docs":{"url":"https://docs.example//mcp"}}}',
    '{\n  "a": "\\" // не комментарий", // комментарий\n  "mcp": { // тут\n    /* {"antidetect": 1} */\n  }\n}\n',
    '{"a": [1, 2,], "mcp": {"servers": {"docs": {"type": "local"},},},}',
])
def test_text_around_entry_stays(text: str):
    """Строка с //, запятая в конце, запись в комментарии: добавить, заменить и убрать, чужое байт в байт."""
    before = CommentedJson(text).read()
    added = CommentedJson(text).change(section='mcp', name='antidetect', value={'command': ['a'], 'b': {'c': 1}})
    assert CommentedJson(added).read() == before | {
        'mcp': before.get('mcp', {}) | {'antidetect': {'command': ['a'], 'b': {'c': 1}}},
    }
    changed = CommentedJson(added).change(section='mcp', name='antidetect', value={'command': ['b']})
    assert CommentedJson(changed).read()['mcp']['antidetect'] == {'command': ['b']}
    removed = CommentedJson(changed).change(section='mcp', name='antidetect', value=None)
    assert CommentedJson(removed).read() == {'mcp': {}} | before
    if '"mcp"' in text:
        assert ''.join(removed.split()) == ''.join(text.split())


@pytest.mark.parametrize(('text', 'left'), [
    ('{"mcp": {"docs": 1, "antidetect": 2}}', '{"mcp": {"docs": 1 }}'),
    ('{"mcp": {"antidetect": 2, "docs": 1}}', '{"mcp": { "docs": 1}}'),
    ('{"mcp": {"docs": 1, // один\n  "antidetect": 2 // два\n}}', '{"mcp": {"docs": 1 // один\n   // два\n}}'),
])
def test_entry_leaves_with_one_comma(text: str, left: str):
    """Запись стояла последней, первой или рядом с комментарием: файл без комментариев остаётся строгим JSON."""
    assert CommentedJson(text).change(section='mcp', name='antidetect', value=None) == left


def test_own_skill_of_person_stays(make_connector: Make, home: Path):
    """Умение с тем же именем, которое человек написал сам, не переписывается и не удаляется."""
    skill_path = home / SKILL_BY_KIND[AgentKind.CURSOR]
    skill_path.parent.mkdir(parents=True)
    skill_path.write_text('моё', encoding='utf-8')
    connector = make_connector()
    connector.connect(AgentKind.CURSOR)
    connector.disconnect(AgentKind.CURSOR)
    assert skill_path.read_text(encoding='utf-8') == 'моё'
    assert [path.name for path in skill_path.parent.iterdir()] == ['SKILL.md']


def test_cut_emoji_in_settings(make_connector: Make, home: Path):
    """Claude Code обрезал запрос посреди эмодзи: подключение с токеном проходит, лишних файлов рядом нет."""
    path = home / FILE_BY_KIND[AgentKind.CLAUDE]
    path.write_text('{"history": [{"display": "ok \\ud83d"}], "theme": "тёмная"}', encoding='utf-8')
    before = json.loads(path.read_text(encoding='utf-8'))
    connector = make_connector(token='s3cret')
    connector.connect(AgentKind.CLAUDE)
    after = json.loads(path.read_text(encoding='utf-8'))
    assert after.pop('mcpServers')['antidetect']['command'] == COMMAND
    assert after == before
    assert sorted(other.name for other in home.glob('.claude.json*')) == ['.claude.json', f'.claude.json{COPY_SUFFIX}']


def test_change_in_between_is_kept(make_connector: Make, home: Path, monkeypatch: pytest.MonkeyPatch):
    """Программа дописала свои настройки, пока приложение меняло прежние: её запись не теряется, человеку сказано закрыть её."""
    path = home / FILE_BY_KIND[AgentKind.CURSOR]
    write_foreign(path)
    generate_json = AgentConnector._generate_json

    def generate_late(**arguments) -> str:
        path.write_text('{"history": ["new"]}', encoding='utf-8')

        return generate_json(**arguments)

    monkeypatch.setattr(AgentConnector, '_generate_json', staticmethod(generate_late))
    with pytest.raises(ConnectError, match='close the program and try again'):
        make_connector().connect(AgentKind.CURSOR)
    assert json.loads(path.read_text(encoding='utf-8')) == {'history': ['new']}


@pytest.mark.parametrize(('version', 'code', 'text'), [
    (__version__, '', 'answers on http://127.0.0.1:8188'),
    ('4.0.0', '', '4.0.0 is open'),
    (__version__, 'wrong_token', 'Wrong token'),
])
async def test_doctor_asks_app(make_connector: Make, monkeypatch: pytest.MonkeyPatch, version: str, code: str, text: str):
    """Приложение отвечает той же версией, осталось открытым от прежней или просит токен: совет для каждого случая свой."""
    refusal = AiTaskError('Wrong token', code=code) if code else None
    monkeypatch.setattr(AppClient, 'call', AsyncMock(return_value={'version': version}, side_effect=refusal))
    facts = {fact.name: fact for fact in await AgentDoctor(make_connector()).examine()}
    assert text in facts['app'].text
    assert (facts['app'].state is HealthState.OK) is (version == __version__ and not code)


async def test_doctor_sees_old_key(make_connector: Make):
    """Доступ сняли или приложение переехало, а запись в программе прежняя: проверка просит подключить снова."""
    connector = make_connector()
    connector.connect(AgentKind.CURSOR)
    connector.connect(AgentKind.CODEX)
    connector.book.take_key('cursor')
    facts = {fact.name: fact for fact in await AgentDoctor(connector).examine()}
    assert facts['Cursor'].text == 'its key or its command is an old one: antidetect connect cursor'
    assert [facts[name].state for name in ('Cursor', 'Codex')] == [HealthState.FAILED, HealthState.OK]


def test_old_skill_is_renewed(make_connector: Make, home: Path):
    """Приложение обновилось: умение в подключённых программах становится новым, у остальных не появляется."""
    connector = make_connector()
    connector.connect(AgentKind.CURSOR)
    skill_path = home / SKILL_BY_KIND[AgentKind.CURSOR]
    text = skill_path.read_text(encoding='utf-8')
    skill_path.write_text(f'{text}старое', encoding='utf-8')
    connector.refresh_skills()
    assert skill_path.read_text(encoding='utf-8') == text
    assert not (home / SKILL_BY_KIND[AgentKind.CODEX]).exists()


def test_programs_that_add_app_themselves(make_connector: Make, home: Path):
    """VS Code спрашивает человека сам: «подключён» только после первого обращения, отключение действует сразу."""
    (home / '.vscode').mkdir()
    connector = make_connector()
    states = {state.kind: state for state in connector.list_shown_states()}
    assert states[InstallKind.VSCODE].is_found
    assert AgentKind.GEMINI in states
    key = connector.generate_links(InstallKind.VSCODE).command[-1]
    assert not {state.kind: state for state in connector.list_shown_states()}[InstallKind.VSCODE].is_connected
    assert connector.book.find_program(key) == InstallKind.VSCODE
    assert {state.kind: state for state in connector.list_shown_states()}[InstallKind.VSCODE].is_connected
    connector.disconnect(InstallKind.VSCODE)
    assert connector.book.find_program(key) is None
    assert connector.generate_links(InstallKind.VSCODE).command[-1] != key


def test_rare_programs_are_hidden(make_connector: Make, home: Path):
    """Ничего не установлено: окно предлагает известные программы со ссылками, редкие не показывает."""
    for name in ('.claude', '.codex', '.cursor', '.config/opencode', '.gemini'):
        (home / name).rmdir()
    states = make_connector().list_shown_states()
    assert {state.title for state in states} == {'Claude Code', 'Codex', 'Cursor', 'OpenCode', 'Claude Desktop'}
    assert all(state.download_url.startswith('https://') for state in states)


@pytest.mark.skipif(sys.platform == 'win32', reason='Windows needs rights for a link and has no file modes')
def test_link_and_rights_of_file_stay(make_connector: Make, home: Path, tmp_path: Path):
    """Настройки лежат в своей папке человека, а в домашней ссылка: пишем в сам файл, права прежние."""
    real_path = tmp_path / 'dotfiles.json'
    write_foreign(real_path)
    real_path.chmod(0o640)
    path = home / FILE_BY_KIND[AgentKind.CURSOR]
    path.symlink_to(real_path)
    make_connector().connect(AgentKind.CURSOR)
    assert path.is_symlink()
    assert 'antidetect' in read_servers(real_path)
    assert real_path.stat().st_mode & 0o777 == 0o640


@pytest.mark.skipif(sys.platform == 'win32', reason='the program is a shell script')
@pytest.mark.parametrize(('token', 'is_called'), [(None, True), ('s3cret', False)])
def test_claude_writes_its_file_itself(make_connector: Make, home: Path, token: str | None, is_called: bool):
    """Claude Code правит свои настройки сам. Токен в его команду не идёт: доводы видны другим программам."""
    log_path = home / 'calls'
    program = home / 'bin' / 'claude'
    program.parent.mkdir()
    program.write_text(f'#!/bin/sh\necho "$@" >> {shlex.quote(str(log_path))}\n', encoding='utf-8')
    program.chmod(0o755)
    path = home / FILE_BY_KIND[AgentKind.CLAUDE]
    path.write_text('{"mcpServers": {"antidetect": {"command": "old"}}}', encoding='utf-8')
    make_connector(token=token).connect(AgentKind.CLAUDE)
    calls = log_path.read_text(encoding='utf-8').splitlines() if log_path.exists() else []
    key = make_connector().book.find_access(AgentKind.CLAUDE).key
    assert calls == [
        'mcp remove --scope user antidetect',
        f'mcp add --scope user antidetect -- {COMMAND} mcp --agent {key}',
    ] * is_called
    program.write_text('#!/bin/sh\necho "not logged in" >&2\nexit 1\n', encoding='utf-8')
    if is_called:
        with pytest.raises(ConnectError, match='not logged in'):
            make_connector().connect(AgentKind.CLAUDE)


def test_program_that_is_missing(make_connector: Make, home: Path):
    """Программы нет на компьютере: её папку приложение не заводит."""
    (home / '.cursor').rmdir()
    connector = make_connector()
    assert [state.is_found for state in connector.list_states()] == [True, True, False, True, True]
    with pytest.raises(ConnectError, match='Cursor is not on this computer'):
        connector.connect(AgentKind.CURSOR)
    connector.disconnect(AgentKind.CURSOR)
    assert not (home / '.cursor').exists()


def test_own_folders_of_programs(make_connector: Make, home: Path, monkeypatch: pytest.MonkeyPatch):
    """Человек перенёс настройки Claude Code и Codex: приложение пишет туда же."""
    for name in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME'):
        (home / name).mkdir()
        monkeypatch.setenv(name, str(home / name))
    connector = make_connector()
    connector.connect(AgentKind.CLAUDE)
    connector.connect(AgentKind.CODEX)
    assert 'antidetect' in read_servers(home / 'CLAUDE_CONFIG_DIR' / '.claude.json')
    assert (home / 'CLAUDE_CONFIG_DIR' / 'skills' / 'antidetect' / 'SKILL.md').exists()
    assert 'antidetect' in read_servers(home / 'CODEX_HOME' / 'config.toml')
    assert not (home / '.claude.json').exists()


def test_other_data_folder_is_named(make_connector: Make, tmp_path: Path):
    """Приложение с другой папкой данных: агент запускает то же самое, а не пустое по умолчанию."""
    entry = make_connector(data_path=tmp_path / 'Мои профили').generate_entry()
    assert entry['args'] == ['--data', str(tmp_path / 'Мои профили'), 'mcp']


def test_settings_of_another_program(make_connector: Make):
    """Для остальных программ есть готовый кусок настроек: процесс на этом компьютере или адрес на другом."""
    connector = make_connector(token='s3cret')
    entry = json.loads(connector.generate_example())['mcpServers']['antidetect']
    assert entry == {'command': COMMAND, 'args': ['mcp'], 'env': {'ANTIDETECT_TOKEN': 's3cret'}}
    entry = json.loads(connector.generate_example('http://192.0.2.5:8188'))['mcpServers']['antidetect']
    assert entry == {'type': 'http', 'url': 'http://192.0.2.5:8188/mcp', 'headers': {'X-Token': 's3cret'}}


def test_throwaway_install_is_refused(make_connector: Make, home: Path, monkeypatch: pytest.MonkeyPatch):
    """Приложение из uvx завтра исчезнет: в настройки программы такой путь не попадает."""

    def refuse(_):
        raise ShortcutError('install the app')

    monkeypatch.setattr(Installation, 'determine_command', refuse)
    with pytest.raises(ConnectError, match='install the app'):
        make_connector().connect(AgentKind.CURSOR)
    assert not (home / FILE_BY_KIND[AgentKind.CURSOR]).exists()


def run_cli(capsys: pytest.CaptureFixture, *argv: str) -> tuple[int, str, str]:
    """Команда приложения: код выхода и оба вывода."""
    code = 0
    try:
        Cli().run([*argv])

    except SystemExit as error:
        code = error.code
    output, errors = capsys.readouterr()

    return code, output, errors


def test_commands_for_agents(home: Path, tmp_path: Path, capsys: pytest.CaptureFixture):
    """Без имён подключаются все найденные программы. Одна не вышла — остальные подключены, код выхода не ноль."""
    (home / '.codex' / 'config.toml').write_text('a = 1\nmodel = \n', encoding='utf-8')
    data = ('--data', str(tmp_path / 'data'))
    code, output, errors = run_cli(capsys, *data, 'connect')
    assert code == 1
    assert [line.partition(' can')[0] for line in output.splitlines()] == ['Claude Code', 'Cursor', 'OpenCode', 'Gemini CLI']
    assert 'config.toml has a mistake in line 2' in errors
    code, output, _ = run_cli(capsys, *data, 'disconnect', 'cursor')
    assert (code, output) == (0, 'Cursor has no access any more\n')
    code, output, _ = run_cli(capsys, *data, 'connect', '--show')
    settings, cursor_link, vscode_link = output.split('\n\n')
    assert json.loads(settings)['mcpServers']['antidetect']['command'] == COMMAND
    assert cursor_link.startswith('Cursor: cursor://')
    assert vscode_link.startswith('VS Code: vscode:mcp/install?')
    bundle_path = tmp_path / 'antidetect.mcpb'
    assert run_cli(capsys, *data, 'connect', '--mcpb', str(bundle_path))[0] == 0
    assert zipfile.is_zipfile(bundle_path)
    code, output, _ = run_cli(capsys, *data, 'doctor', '--port', '1')
    state_by_name = {line[9:23].strip(): line[:9].strip() for line in output.splitlines()}
    assert code == 1
    assert [state_by_name[name] for name in ('app', 'Codex', 'Cursor')] == ['failed', 'failed', 'ok']
    assert 'no answer on http://127.0.0.1:1. Start it: ' in output
    assert 'not connected: antidetect connect cursor' in output
    code, _, errors = run_cli(capsys, *data, 'connect', 'emacs')
    assert code == 2
    assert 'claude, codex, cursor' in errors
