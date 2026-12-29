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

from antidetect.agents.agent_book import AgentAccess, AgentBook
from antidetect.agents.commented_json import CommentedJson
from antidetect.agents.constants import (
    CODEX_TOOL_TIMEOUT_S,
    COPY_SUFFIX,
    INSTALL_PLACES,
    OPENCODE_TOOL_TIMEOUT_MS,
    PLACE_BY_AGENT,
    PROGRAM_FOLDERS,
    RARE_PROGRAMS,
    SERVER_NAME,
    SKILL_MARK,
)
from antidetect.agents.links import InstallLinks
from antidetect.agents.structures import (
    AgentKind,
    AgentPlace,
    AgentState,
    InstallKind,
    InstallPlace,
)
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


class BrokenSettingsError(ConnectError):
    """
    Settings of a program that nobody can read, with their file.
    """

    def __init__(self, path: Path, reason: str, line: int | None):
        place: str = f' in line {line}' if line else ''
        super().__init__(f'{path} has a mistake{place}, nothing was changed: {reason}')
        self.path: Path = path
        self.line: int | None = line


class AgentConnector:
    """
    Settings of Claude Code, Codex, Cursor, OpenCode and Gemini CLI with the entry of the app.
    """

    def __init__(self, store: Store, port: int | None, token: str | None):
        self.store: Store = store
        self.port: int = port or store.settings.gui_port
        self.token: str | None = token
        self.book: AgentBook = AgentBook(store)
        self.home_path: Path = Path.home()
        self.skill_path: Path = Path(__file__).with_name('skill')
        self.program_timeout_s: float = 30.0

    def _generate_command(
        self,
        program: list[str],
        words: list[str],
    ) -> list[str]:
        """
        Generate a command of this app for its data folder and its port.
        """
        command: list[str] = [*program]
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
            program: list[str] = Installation().determine_command()

        except ShortcutError:
            program = [PACKAGE_NAME]
        command: list[str] = self._generate_command(
            program=program,
            words=['gui', '--no-show'],
        )

        return subprocess.list2cmdline(command) if sys.platform == 'win32' else shlex.join(command)

    def generate_entry(self, agent_key: str = '') -> Config:
        """
        Generate what a program needs to start the tools: {'command': …, 'args': ['mcp']}.
        """
        words: list[str] = ['mcp']
        if agent_key:
            words += ['--agent', agent_key]
        try:
            program: list[str] = Installation().determine_command()

        except ShortcutError as error:
            raise ConnectError(str(error)) from error

        command: list[str] = self._generate_command(
            program=program,
            words=words,
        )
        entry: Config = {'command': command[0], 'args': command[1:]}
        if self.token:
            entry['env'] = {TOKEN_ENV: self.token}

        return entry

    def _generate_agent_entry(self, kind: AgentKind, agent_key: str) -> Config:
        """
        Generate the entry of the app in the form of a program.
        """
        entry: Config = self.generate_entry(agent_key)
        if kind is not AgentKind.OPENCODE:
            return entry

        # OpenCode 2 writes its own entries into {'mcp': {'servers': {}}} and reads both places.
        opencode_entry: Config = {
            'type': 'local',
            'command': [entry['command'], *entry['args']],
            'timeout': OPENCODE_TOOL_TIMEOUT_MS,
        }
        if 'env' in entry:
            opencode_entry['environment'] = entry['env']

        return opencode_entry

    def _generate_address_entry(self, address: str) -> Config:
        """
        Generate what a program on another computer needs: 'http://192.0.2.5:8188/mcp' as 'url'.
        """
        # Trap: Claude Code refuses an entry with 'url' and without 'type'.
        entry: Config = {'type': 'http', 'url': f'{address}{MCP_PATH}'}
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
            elif path.stem == 'opencode':
                config = CommentedJson(text).read()
            elif text.strip():
                config = json.loads(text)

        except ValueError as error:
            # 'Expecting value: line 3 column 5 (char 40)', 'Invalid value (at line 1, column 9)'
            place: re.Match[str] | None = re.search(r'line (\d+)', str(error))
            raise BrokenSettingsError(
                path=path,
                reason=str(error),
                line=int(place.group(1)) if place else None,
            ) from error

        except OSError as error:
            raise ConnectError(f'{path} cannot be read: {error.strerror}') from error

        return text, config

    @staticmethod
    def _find_servers(
        kind: AgentKind,
        path: Path,
        config: JsonValue,
    ) -> Config:
        """
        Return the servers of the settings of a program.
        """
        servers: JsonValue = None
        if isinstance(config, dict):
            servers = config.setdefault(PLACE_BY_AGENT[kind].servers_key, {})
        if not isinstance(servers, dict):
            raise ConnectError(f'{path} has an unknown form, nothing was changed')

        return servers

    def _write(self, path: Path, text: str, old_text: str):
        """
        Write the settings of a program at once, with a copy of the old ones beside them.
        """
        # Trap: a link to '~/dotfiles/mcp.json' would become a file of its own.
        path = path.resolve()
        try:
            mode: int = 0o600
            if path.exists():
                mode = path.stat().st_mode
                copy_path: Path = path.with_name(f'{path.name}{COPY_SUFFIX}')
                if not copy_path.exists():
                    shutil.copy2(path, copy_path)
            # Claude Code writes its history into '~/.claude.json' while it is open.
            if self._read(path)[0] != old_text:
                raise ConnectError(f'{path} has just changed: close the program and try again')

            Store.write_atomic(path=path, text=text)
            path.chmod(mode)

        except OSError as error:
            raise ConnectError(f'{path} cannot be written: {error.strerror}') from error

    @staticmethod
    def _delete_copy(path: Path):
        """
        Delete the copy of the settings before the first change.
        """
        path = path.resolve()
        path.with_name(f'{path.name}{COPY_SUFFIX}').unlink(missing_ok=True)

    @staticmethod
    def _generate_json(config: Config, indent: str | int) -> str:
        """
        Generate settings in JSON as readable as they were.
        """
        text: str = json.dumps(config, ensure_ascii=False, indent=indent)
        try:
            text.encode()

        except UnicodeEncodeError:
            # Claude Code cuts a prompt in the middle of an emoji: '"display": "ok \\ud83d"'.
            return json.dumps(config, indent=indent)

        return text

    def _change_json(
        self,
        kind: AgentKind,
        path: Path,
        entry: Config | None,
    ):
        """
        Put the entry of the app into settings in JSON or take it out.
        """
        text, config = self._read(path)
        servers: Config = self._find_servers(
            kind=kind,
            path=path,
            config=config,
        )
        if entry:
            servers[SERVER_NAME] = entry
        else:
            servers.pop(SERVER_NAME, None)
        indent: re.Match[str] | None = re.search(r'\n([ \t]+)\S', text)
        changed_text: str = self._generate_json(
            config=config,
            indent=indent.group(1) if indent else 2,
        )
        self._write(
            path=path,
            text=f'{changed_text}\n',
            old_text=text,
        )

    def _change_commented(self, path: Path, entry: Config | None):
        """
        Put the entry of the app into settings with comments or take it out.
        """
        text, config = self._read(path)
        servers: Config = self._find_servers(
            kind=AgentKind.OPENCODE,
            path=path,
            config=config,
        )
        changed_text: str = CommentedJson(text).change(
            section=PLACE_BY_AGENT[AgentKind.OPENCODE].servers_key,
            name=SERVER_NAME,
            value=entry,
        )
        servers.pop(SERVER_NAME, None)
        if entry:
            servers[SERVER_NAME] = entry
        if CommentedJson(changed_text).read() != config:
            raise ConnectError(f'{path} has an unknown form, nothing was changed')

        self._write(
            path=path,
            text=changed_text,
            old_text=text,
        )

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
        servers: Config = self._find_servers(
            kind=AgentKind.CODEX,
            path=path,
            config=config,
        )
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

        self._write(
            path=path,
            text=f'{changed_text}\n',
            old_text=text,
        )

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
            self._change_json(kind=AgentKind.CLAUDE, path=path, entry=entry)
            return

        _, config = self._read(path)
        servers: Config = self._find_servers(
            kind=AgentKind.CLAUDE,
            path=path,
            config=config,
        )
        if SERVER_NAME in servers:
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

    def _determine_opencode_folder(self) -> Path:
        """
        Return the folder with the settings of OpenCode, on Windows it is the same one.
        """
        config_folder: str | None = os.environ.get('XDG_CONFIG_HOME')
        if config_folder:
            return Path(config_folder) / 'opencode'

        return self.home_path / PLACE_BY_AGENT[AgentKind.OPENCODE].folder

    def _determine_opencode_path(self) -> Path:
        """
        Return 'opencode.json' or 'opencode.jsonc', OpenCode puts both together.
        """
        path: Path = (
            self._determine_opencode_folder()
            / PLACE_BY_AGENT[AgentKind.OPENCODE].config_file
        )
        commented_path: Path = path.with_suffix('.jsonc')
        if not commented_path.exists():
            return path

        if not path.exists():
            return commented_path

        text: str = commented_path.read_text(encoding='utf-8', errors='replace')

        return commented_path if f'"{SERVER_NAME}"' in text else path

    def _determine_config_path(self, kind: AgentKind) -> Path:
        """
        Return the file with the tools of a program.
        """
        if kind is AgentKind.OPENCODE:
            return self._determine_opencode_path()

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
        Return the folder with the skill of the app for a program.
        """
        place: AgentPlace = PLACE_BY_AGENT[kind]
        skills_path: Path = self.home_path / place.skills_folder
        own_folder: str | None = os.environ.get(place.folder_env)
        if own_folder and kind is AgentKind.CLAUDE:
            skills_path = Path(own_folder) / 'skills'
        if kind is AgentKind.OPENCODE:
            skills_path = self._determine_opencode_folder() / 'skills'

        return skills_path / SERVER_NAME

    def _change(self, kind: AgentKind, entry: Config | None):
        """
        Put the entry of the app into the settings of a program or take it out.
        """
        path: Path = self._determine_config_path(kind)
        if kind is AgentKind.CLAUDE:
            self._change_claude(path=path, entry=entry)
        elif kind is AgentKind.CODEX:
            self._change_toml(path=path, entry=entry)
        elif kind is AgentKind.OPENCODE:
            self._change_commented(path=path, entry=entry)
        else:
            self._change_json(kind=kind, path=path, entry=entry)

    @staticmethod
    def _is_own_skill(path: Path) -> bool:
        """
        Check if a skill is the one of the app and not one that the person has written.
        """
        text: str = (path / 'SKILL.md').read_text(encoding='utf-8', errors='replace')

        return SKILL_MARK in text

    def _list_skill_files(self) -> list[Path]:
        """
        Return the files of the skill: 'SKILL.md', 'references/pages.md'.
        """
        return [
            path.relative_to(self.skill_path)
            for path in sorted(self.skill_path.rglob('*.md'))
        ]

    def _write_skill(self, path: Path):
        """
        Write the skill of the app, but not over one of the person.
        """
        if (path / 'SKILL.md').exists() and not self._is_own_skill(path):
            return

        for file_path in self._list_skill_files():
            text: str = (self.skill_path / file_path).read_text(encoding='utf-8')
            old_path: Path = path / file_path
            if not old_path.exists() or old_path.read_text(encoding='utf-8') != text:
                Store.write_atomic(path=old_path, text=text)

    def _delete_skill(self, path: Path):
        """
        Delete the skill of the app, files of the person beside it stay with their folder.
        """
        if not (path / 'SKILL.md').exists() or not self._is_own_skill(path):
            return

        for file_path in self._list_skill_files():
            (path / file_path).unlink(missing_ok=True)
        for folder in (path / 'references', path):
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()

    def _find_state(self, kind: AgentKind) -> AgentState:
        """
        Find a program on this computer and whether it has the app.
        """
        place: AgentPlace = PLACE_BY_AGENT[kind]
        path: Path = self._determine_config_path(kind)
        state: AgentState = AgentState(
            kind=kind,
            title=place.title,
            download_url=place.download_url,
            is_found=(
                path.exists()
                or (self.home_path / place.folder).is_dir()
                or self._find_program(kind) is not None
            ),
            is_connected=False,
        )
        access: AgentAccess | None = self.book.find_access(kind.value)
        try:
            _, config = self._read(path)
            servers: Config = self._find_servers(
                kind=kind,
                path=path,
                config=config,
            )
            wanted: Config = self._generate_agent_entry(
                kind=kind,
                agent_key=access.key if access else '',
            )

        except BrokenSettingsError as error:
            return state._replace(
                problem=str(error),
                broken_path=error.path,
                broken_line=error.line,
            )

        except ConnectError as error:
            return state._replace(problem=str(error))

        entry: JsonValue = servers.get(SERVER_NAME)
        is_connected: bool = (
            access is not None
            and isinstance(entry, dict)
            and all(entry.get(key) == value for key, value in wanted.items())
        )

        return state._replace(
            is_connected=is_connected,
            is_outdated=entry is not None and not is_connected,
        )

    def list_states(self) -> list[AgentState]:
        """
        Return the programs that the app knows and which of them have it.
        """
        return [self._find_state(kind) for kind in AgentKind]

    def _find_install_state(self, place: InstallPlace) -> AgentState:
        """
        Find a program that adds the app itself, it is connected once its tools have come.
        """
        access: AgentAccess | None = self.book.find_access(place.kind.value)

        return AgentState(
            kind=place.kind,
            title=place.title,
            download_url=place.download_url,
            is_found=any(
                (self.home_path / folder).is_dir()
                for folder in place.folders
            ),
            is_connected=access is not None and access.is_used,
        )

    def list_shown_states(self) -> list[AgentState]:
        """
        Return the programs for the window, found ones first and rare ones only when found.
        """
        states: list[AgentState] = [
            *map(self._find_install_state, INSTALL_PLACES),
            *self.list_states(),
        ]

        return sorted(
            (
                state
                for state in states
                if state.is_found or state.kind not in RARE_PROGRAMS
            ),
            key=lambda state: not state.is_found,
        )

    def generate_links(self, kind: AgentKind | InstallKind) -> InstallLinks:
        """
        Generate the links that give a program the app with a key of its own.
        """
        return InstallLinks(self.generate_entry(self.book.give_key(kind.value)))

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
            agent_key: str = self.book.give_key(kind.value)
            entry: Config = self._generate_agent_entry(
                kind=kind,
                agent_key=agent_key,
            )
            self._change(kind=kind, entry=entry)
        skill_path: Path = self._determine_skill_path(kind)
        try:
            self._write_skill(skill_path)

        except OSError as error:
            raise ConnectError(
                f'{state.title} is connected, but {skill_path} cannot be written: {error.strerror}',
            ) from error

    def refresh_skills(self):
        """
        Write the skill of this version of the app into the programs that have an older one.
        """
        for kind in AgentKind:
            skill_path: Path = self._determine_skill_path(kind)
            if (skill_path / 'SKILL.md').exists():
                self._write_skill(skill_path)

    def disconnect(self, kind: AgentKind | InstallKind):
        """
        Refuse a program from now on and take the app out of its settings, with its skill.
        """
        # Trap: Claude Code goes on with the server that it has started until it is closed.
        self.book.take_key(kind.value)
        if isinstance(kind, InstallKind):
            return

        path: Path = self._determine_config_path(kind)
        _, config = self._read(path)
        servers: Config = self._find_servers(
            kind=kind,
            path=path,
            config=config,
        )
        if SERVER_NAME in servers:
            self._change(kind=kind, entry=None)
        self._delete_copy(path)
        skill_path: Path = self._determine_skill_path(kind)
        try:
            self._delete_skill(skill_path)

        except OSError as error:
            raise ConnectError(f'{skill_path} cannot be deleted: {error.strerror}') from error
