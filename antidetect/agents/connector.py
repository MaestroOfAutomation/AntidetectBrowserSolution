import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

from pydantic import JsonValue

from antidetect.agents.constants import (
    CODEX_TOOL_TIMEOUT_S,
    COPY_SUFFIX,
    PLACE_BY_AGENT,
    PROGRAM_FOLDERS,
    SERVER_NAME,
    SKILL_MARK,
)
from antidetect.agents.structures import AgentKind, AgentPlace, AgentState
from antidetect.constants import PACKAGE_NAME, TOKEN_ENV
from antidetect.gui.api_constants import MCP_PATH
from antidetect.install import Installation, ShortcutError
from antidetect.store import Store
from antidetect.updater import CREATION_FLAGS

Config = dict[str, JsonValue]


class ConnectError(Exception):
    """
    Program that the app cannot connect to itself, nothing of it was changed.
    """


class AgentConnector:
    """
    Settings of Claude Code, Codex and Cursor with the entry of the app.
    """

    def __init__(self, store: Store, port: int | None, token: str | None):
        self.store: Store = store
        self.port: int = port or store.settings.gui_port
        self.token: str | None = token
        self.home_path: Path = Path.home()
        self.skill_path: Path = Path(__file__).with_name('SKILL.md')
        self.program_timeout_s: float = 30.0

    def _generate_command(self, *words: str) -> list[str]:
        """
        Generate a command of this app for its data folder and its port.
        """
        command: list[str] = Installation().determine_command()
        if self.store.data_path != Store.determine_usual_path():
            command += ['--data', str(self.store.data_path)]
        command += words
        if self.port != self.store.settings.gui_port:
            command += ['--port', str(self.port)]

        return command

    def generate_start_command(self) -> str:
        """
        Generate the command that opens the app without its window, as it stands in a terminal.
        """
        try:
            command: list[str] = self._generate_command('gui', '--no-show')

        except ShortcutError:
            command = [PACKAGE_NAME, 'gui', '--no-show']

        return subprocess.list2cmdline(command) if sys.platform == 'win32' else shlex.join(command)

    def generate_entry(self) -> Config:
        """
        Generate what a program needs to start the tools: {'command': …, 'args': ['mcp']}.
        """
        try:
            command: list[str] = self._generate_command('mcp')

        except ShortcutError as error:
            raise ConnectError(str(error)) from error

        entry: Config = {'command': command[0], 'args': command[1:]}
        if self.token:
            entry['env'] = {TOKEN_ENV: self.token}

        return entry

    def _generate_address_entry(self, address: str) -> Config:
        """
        Generate what a program on another computer needs: {'url': 'http://192.0.2.5:8188/mcp'}.
        """
        entry: Config = {'url': f'{address}{MCP_PATH}'}
        if self.token:
            entry['headers'] = {'X-Token': self.token}

        return entry

    def generate_example(self, address: str = '') -> str:
        """
        Generate the settings for any other program, most of them read this form.
        """
        entry: Config = (
            self._generate_address_entry(address)
            if address
            else self.generate_entry()
        )

        return json.dumps(
            {'mcpServers': {SERVER_NAME: entry}},
            ensure_ascii=False,
            indent=2,
        )

    def generate_away_command(self, address: str) -> str:
        """
        Generate the command of Claude Code for an app on another computer.
        """
        words: list[str] = [
            'claude',
            'mcp',
            'add',
            '--scope',
            'user',
            '--transport',
            'http',
            SERVER_NAME,
            f'{address}{MCP_PATH}',
        ]
        if self.token:
            words += ['--header', f'X-Token: {self.token}']

        return shlex.join(words)

    def _find_program(self, kind: AgentKind) -> str | None:
        """
        Return the path of the command of a program.
        """
        folders: list[str] = [
            os.environ.get('PATH', ''),
            *(folder.replace('~', str(self.home_path)) for folder in PROGRAM_FOLDERS),
        ]

        return shutil.which(kind.value, path=os.pathsep.join(folders))

    @staticmethod
    def _read(path: Path) -> tuple[str, Config]:
        """
        Read the settings of a program, a missing file is an empty one.
        """
        if not path.exists():
            return '', {}

        try:
            text: str = path.read_text(encoding='utf-8-sig')
            config: JsonValue = {}
            if path.suffix == '.toml':
                config = tomllib.loads(text)
            elif text.strip():
                config = json.loads(text)

        except ValueError as error:
            raise ConnectError(
                f'{path} has a mistake, nothing was changed. Fix it and try again: {error}',
            ) from error

        except OSError as error:
            raise ConnectError(f'{path} cannot be read: {error.strerror}') from error

        return text, config

    @staticmethod
    def _find_servers(path: Path, config: JsonValue) -> Config:
        """
        Return the servers of the settings of a program.
        """
        key: str = 'mcp_servers' if path.suffix == '.toml' else 'mcpServers'
        servers: JsonValue = None
        if isinstance(config, dict):
            servers = config.get(key, {})
        if not isinstance(servers, dict):
            raise ConnectError(f'{path} has an unknown form, nothing was changed')

        return servers

    @staticmethod
    def _write(path: Path, text: str):
        """
        Write the settings of a program at once, with a copy of the old ones beside them.
        """
        # Trap: a link to '~/dotfiles/mcp.json' would become a file of its own.
        path = path.resolve()
        try:
            mode: int = 0o600
            if path.exists():
                mode = path.stat().st_mode
                shutil.copy2(path, path.with_name(f'{path.name}{COPY_SUFFIX}'))
            Store.write_atomic(path=path, text=text)
            path.chmod(mode)

        except OSError as error:
            raise ConnectError(f'{path} cannot be written: {error.strerror}') from error

    def _change_json(self, path: Path, entry: Config | None):
        """
        Put the entry of the app into settings in JSON or take it out.
        """
        text, config = self._read(path)
        servers: Config = self._find_servers(path=path, config=config)
        if entry:
            servers[SERVER_NAME] = entry
        else:
            servers.pop(SERVER_NAME, None)
        config['mcpServers'] = servers
        indent: re.Match[str] | None = re.search(r'\n([ \t]+)\S', text)
        changed_text: str = json.dumps(
            config,
            ensure_ascii=False,
            indent=indent.group(1) if indent else 2,
        )
        self._write(path=path, text=f'{changed_text}\n')

    @staticmethod
    def _cut_table(text: str) -> str:
        """
        Return settings in TOML without the tables of the app, every comment stays.
        """
        kept_lines: list[str] = []
        is_own: bool = False
        for line in text.splitlines():
            # '[mcp_servers."antidetect".env]  # comment'
            header: re.Match[str] | None = re.match(r'\s*\[+([^\]]+)\]', line)
            if header:
                name: str = re.sub(r'[\s"\']', '', header.group(1))
                is_own = f'{name}.'.startswith(f'mcp_servers.{SERVER_NAME}.')
            if not is_own or line.lstrip().startswith('#'):
                kept_lines.append(line)

        return '\n'.join(kept_lines).strip()

    @staticmethod
    def _generate_table(entry: Config) -> str:
        """
        Generate the tables of the app in TOML.
        """
        lines: list[str] = [
            f'[mcp_servers.{SERVER_NAME}]',
            f'command = {json.dumps(entry["command"], ensure_ascii=False)}',
            f'args = {json.dumps(entry["args"], ensure_ascii=False)}',
            f'tool_timeout_sec = {CODEX_TOOL_TIMEOUT_S}',
        ]
        if 'env' in entry:
            lines += ['', f'[mcp_servers.{SERVER_NAME}.env]']
            lines += [
                f'{name} = {json.dumps(value, ensure_ascii=False)}'
                for name, value in entry['env'].items()
            ]

        return '\n'.join(lines)

    def _change_toml(self, path: Path, entry: Config | None):
        """
        Put the entry of the app into settings in TOML or take it out, the rest stays as it is.
        """
        text, config = self._read(path)
        parts: list[str] = [self._cut_table(text)]
        if entry:
            parts.append(self._generate_table(entry))
        changed_text: str = '\n\n'.join(filter(None, parts))
        servers: Config = self._find_servers(path=path, config=config)
        servers.pop(SERVER_NAME, None)
        try:
            changed: Config = tomllib.loads(changed_text)
            changed_servers: Config = changed.get('mcp_servers', {})
            is_added: bool = changed_servers.pop(SERVER_NAME, None) is not None
            is_rest_same: bool = (
                changed_servers == servers
                and changed | {'mcp_servers': {}} == config | {'mcp_servers': {}}
            )

        except tomllib.TOMLDecodeError:
            is_added = is_rest_same = False
        if not is_rest_same or is_added != bool(entry):
            raise ConnectError(
                f'{path} writes its servers in a form that the app does not change. Change it by '
                'hand',
            )

        self._write(path=path, text=f'{changed_text}\n')

    def _run_claude(self, program: str, words: list[str]):
        """
        Run a command of Claude Code, it also writes its settings while a session of it is open.
        """
        try:
            answer: subprocess.CompletedProcess[str] = subprocess.run(
                [program, 'mcp', *words],
                cwd=self.home_path,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                encoding='utf-8',
                errors='replace',
                timeout=self.program_timeout_s,
                creationflags=CREATION_FLAGS,
                check=False,
            )

        except (OSError, subprocess.TimeoutExpired) as error:
            raise ConnectError(f'{program} did not run: {error}') from error

        if answer.returncode:
            reason: str = (answer.stderr or answer.stdout).strip()
            raise ConnectError(f'"claude mcp {words[0]}" did not work: {reason}')

    def _change_claude(self, path: Path, entry: Config | None):
        """
        Add the app to Claude Code or take it out with its own command, without one in its file.
        """
        program: str | None = self._find_program(AgentKind.CLAUDE)
        # Trap: 'ps' shows the words of a command, a token too, to every program of the computer.
        if not program or self.token:
            self._change_json(path=path, entry=entry)
            return

        _, config = self._read(path)
        if SERVER_NAME in self._find_servers(path=path, config=config):
            self._run_claude(
                program=program,
                words=['remove', '--scope', 'user', SERVER_NAME],
            )
        if entry:
            self._run_claude(
                program=program,
                words=[
                    'add',
                    '--scope',
                    'user',
                    SERVER_NAME,
                    '--',
                    entry['command'],
                    *entry['args'],
                ],
            )

    def _determine_config_path(self, kind: AgentKind) -> Path:
        """
        Return the file with the tools of a program.
        """
        place: AgentPlace = PLACE_BY_AGENT[kind]
        own_folder: str | None = os.environ.get(place.folder_env)
        if own_folder:
            return Path(own_folder) / place.config_file

        if kind is AgentKind.CLAUDE:
            # '~/.claude.json' and '~/.claude/', but '$CLAUDE_CONFIG_DIR/.claude.json'.
            return self.home_path / place.config_file

        return self.home_path / place.folder / place.config_file

    def _determine_skill_path(self, kind: AgentKind) -> Path:
        """
        Return the file with the skill of the app for a program.
        """
        place: AgentPlace = PLACE_BY_AGENT[kind]
        skills_path: Path = self.home_path / place.skills_folder
        own_folder: str | None = os.environ.get(place.folder_env)
        if own_folder and kind is AgentKind.CLAUDE:
            skills_path = Path(own_folder) / 'skills'

        return skills_path / SERVER_NAME / 'SKILL.md'

    def _change(self, kind: AgentKind, entry: Config | None):
        """
        Put the entry of the app into the settings of a program or take it out.
        """
        path: Path = self._determine_config_path(kind)
        if kind is AgentKind.CLAUDE:
            self._change_claude(path=path, entry=entry)
        elif kind is AgentKind.CODEX:
            self._change_toml(path=path, entry=entry)
        else:
            self._change_json(path=path, entry=entry)

    @staticmethod
    def _is_own_skill(path: Path) -> bool:
        """
        Check if a skill is the one of the app and not one that the person has written.
        """
        return SKILL_MARK in path.read_text(encoding='utf-8', errors='replace')

    def _write_skill(self, path: Path):
        """
        Write the skill of the app, but not over one of the person.
        """
        if path.exists() and not self._is_own_skill(path):
            return

        text: str = self.skill_path.read_text(encoding='utf-8').rstrip()
        Store.write_atomic(path=path, text=f'{text}\n\n{SKILL_MARK}\n')

    def _delete_skill(self, path: Path):
        """
        Delete the skill of the app with its empty folder.
        """
        if not path.exists() or not self._is_own_skill(path):
            return

        path.unlink()
        if not any(path.parent.iterdir()):
            path.parent.rmdir()

    def _find_state(self, kind: AgentKind) -> AgentState:
        """
        Find a program on this computer and whether it has the app.
        """
        place: AgentPlace = PLACE_BY_AGENT[kind]
        path: Path = self._determine_config_path(kind)
        state: AgentState = AgentState(
            kind=kind,
            title=place.title,
            is_found=(
                path.exists()
                or (self.home_path / place.folder).is_dir()
                or self._find_program(kind) is not None
            ),
            is_connected=False,
        )
        try:
            _, config = self._read(path)
            servers: Config = self._find_servers(path=path, config=config)
            wanted: Config = self.generate_entry()

        except ConnectError as error:
            return state._replace(problem=str(error))

        entry: JsonValue = servers.get(SERVER_NAME)
        is_connected: bool = isinstance(entry, dict) and all(
            entry.get(key) == value
            for key, value in wanted.items()
        )

        return state._replace(is_connected=is_connected)

    def list_states(self) -> list[AgentState]:
        """
        Return the programs that the app knows and which of them have it.
        """
        return [self._find_state(kind) for kind in AgentKind]

    def connect(self, kind: AgentKind):
        """
        Add the app to a program with its skill.
        """
        state: AgentState = self._find_state(kind)
        if not state.is_found:
            raise ConnectError(f'{state.title} is not on this computer')

        if state.problem:
            raise ConnectError(state.problem)

        if not state.is_connected:
            self._change(kind=kind, entry=self.generate_entry())
        skill_path: Path = self._determine_skill_path(kind)
        try:
            self._write_skill(skill_path)

        except OSError as error:
            raise ConnectError(
                f'{state.title} is connected, but {skill_path} cannot be written: {error.strerror}',
            ) from error

    def disconnect(self, kind: AgentKind):
        """
        Take the app out of a program, with its skill.
        """
        path: Path = self._determine_config_path(kind)
        _, config = self._read(path)
        if SERVER_NAME in self._find_servers(path=path, config=config):
            self._change(kind=kind, entry=None)
        skill_path: Path = self._determine_skill_path(kind)
        try:
            self._delete_skill(skill_path)

        except OSError as error:
            raise ConnectError(f'{skill_path} cannot be deleted: {error.strerror}') from error
