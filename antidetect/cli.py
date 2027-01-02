import argparse
import asyncio
import contextlib
import getpass
import importlib.util
import io
import json
import locale
import os
import secrets
import signal
import socket
import stat
import sys
from collections import Counter
from datetime import datetime
from functools import partial
from pathlib import Path

from loguru import logger
from pydantic import SecretStr, ValidationError

from antidetect import __version__
from antidetect.abs_fetch import AbsFetcher
from antidetect.abs_install import AbsInstallation, AbsInstallError
from antidetect.agents.app_client import AppClient
from antidetect.agents.connector import AgentConnector, ConnectError
from antidetect.agents.constants import NO_AGENTS_TEXT, PLACE_BY_AGENT
from antidetect.agents.links import InstallLinks
from antidetect.agents.protocol import McpServer
from antidetect.agents.stdio import StdioTransport
from antidetect.agents.structures import AgentKind, InstallKind
from antidetect.agents.tools import AgentTools
from antidetect.ai.text_decoder import TextDecoder
from antidetect.browser import BrowserUnavailableError, ChromeSetup
from antidetect.constants import (
    ABS_MISSING_HINT,
    ABS_VERSION,
    ABS_VERSION_HINT,
    APP_CONTROL_WARNING,
    APP_TITLE,
    BOUND_LOGINS_TEXT,
    BROWSERS_PATH_ENV,
    CLOSED_DATA_TEXT,
    COMMANDS_WITHOUT_DATA,
    CONTAINER_MARK_PATHS,
    ENGINE_VERSION,
    GUI_LOG_FILE,
    IMPORT_TOKEN_ENV,
    LEFT_OUT_COOKIES_TEXT,
    LIBRARY_PATH_ENV,
    LOCAL_HOSTS,
    LOGS_DIR,
    NATIVE_WINDOW_PLATFORMS,
    OPEN_HOST_HINT,
    ORIGINAL_LIBRARY_PATH_ENV,
    OWN_DEVICE_HINT,
    PASSWORDS_DIFFER_TEXT,
    PROXY_FORMATS_TEXT,
    SERVER_PORT,
    STORAGE_LEFT_OUT_TEXT,
    TOKEN_ENV,
    TRANSFER_PASSWORD_ENV,
    TRASH_DAYS,
    TRASHED_PROFILE_HINT,
    VERSION_FILE,
)
from antidetect.cookie_files import (
    CookieFileParser,
    CookieFileWriter,
    CookieFormatError,
)
from antidetect.cookie_jar import CookieJar, UnreadableCookiesError
from antidetect.doctor import Doctor
from antidetect.gui.constants import (
    BROWSER_TITLE_BY_KIND,
    NO_PROXY_TEXT,
    OTHER_SYSTEM_TEXT,
    TWO_COMPUTERS_TEXT,
)
from antidetect.install import Installation, ShortcutError
from antidetect.launcher import LAUNCH_ERRORS, BrowserSession
from antidetect.login_files import LoginReader
from antidetect.login_vault import LoginVaultError
from antidetect.manager import ProfileAlreadyRunningError, ProfileManager
from antidetect.moving.constants import BETA_TEXT, SOURCE_INFO_BY_KIND
from antidetect.moving.mover import SOURCE_BY_KIND, ProfileMover
from antidetect.moving.source import SourceError
from antidetect.moving.structures import SourceAccess, SourceInfo, SourceKind
from antidetect.own_ip import OwnIpForbiddenError
from antidetect.profile_export import TRANSFER_ERRORS, ProfileExport
from antidetect.profile_import import ProfileImport
from antidetect.profile_list import ProfileImporter
from antidetect.profile_parts import TransferError, TransferProgress
from antidetect.profile_table import ProfileTable
from antidetect.profile_writer import IdentityConflictError, ProfileNameError
from antidetect.proxy import ProxyFormatError
from antidetect.spreadsheet import CellFileError
from antidetect.sticky import StickySessionError, StickyTemplateError
from antidetect.store import DuplicateNameError, ProfileNotFoundError, Store
from antidetect.structures import (
    AbsBuild,
    AbsProgress,
    AbsRelease,
    BrowserKind,
    CookieFormat,
    ExitChange,
    FingerprintPlatform,
    GeoInfo,
    GoogleParts,
    HealthFact,
    LoginChange,
    ParsedCookies,
    ParsedLogin,
    ParsedVisits,
    Profile,
    ProfileColor,
    ProfileCookies,
    ProfileFields,
    ProfileList,
    ProxyEntry,
    RestoredProfile,
    SavedCookies,
    SavedVisits,
    Settings,
    SiteLogin,
    StickyStatus,
    SubscriptionChange,
    TakenLogins,
    TransferredProfile,
    TrashedProfile,
)
from antidetect.subscription import SubscriptionError, Subscriptions
from antidetect.trash import DamagedProfileError, NotInTrashError
from antidetect.tunnel_engine import EngineInstallError, TunnelEngine
from antidetect.visit_files import VisitFileParser, VisitFormatError
from antidetect.warm_up.service import (
    NewExitError,
    ProfileBusyError,
    WarmUpService,
)
from antidetect.warm_up.structures import (
    WarmUpRequest,
    WarmUpRun,
    WarmUpStatus,
)


class Cli:
    """
    Command line of the app.
    """

    def __init__(self):
        self.manager: ProfileManager | None = None

    @staticmethod
    def write(text: str):
        """
        Write a line to stdout, 'antidetect list | head -1' closes it early.
        """
        with contextlib.suppress(BrokenPipeError):
            sys.stdout.write(f'{text}\n')

    @staticmethod
    def flush_output():
        """
        Send the written lines to a pipe or a file.
        """
        try:
            sys.stdout.flush()

        except BrokenPipeError:
            # Python flushes stdout again at exit and writes 'Exception ignored' for a closed pipe.
            sys.stdout = open(os.devnull, 'w', encoding='utf-8')  # noqa: SIM115

    @staticmethod
    def write_note(text: str):
        """
        Write a line to stderr: 'cookies export shop-1 -' has nothing but JSON in stdout.
        """
        sys.stderr.write(f'{text}\n')

    @staticmethod
    def write_error(text: str):
        """
        Write a line to stderr.
        """
        sys.stderr.write(f'error: {text}\n')

    @staticmethod
    def is_native_default() -> bool:
        """
        Check if a start without a command opens a window of its own.
        """
        return getattr(sys, 'frozen', False) and sys.platform in NATIVE_WINDOW_PLATFORMS

    @staticmethod
    def is_native_available() -> bool:
        """
        Check if pywebview can open a window of the app on this system.
        """
        return (
            sys.platform in NATIVE_WINDOW_PLATFORMS
            and importlib.util.find_spec('webview') is not None
        )

    @staticmethod
    def is_in_container() -> bool:
        """
        Check if the app runs in Docker or Podman.
        """
        return any(path.exists() for path in CONTAINER_MARK_PATHS)

    @staticmethod
    def prepare_frozen_env():
        """
        Point the built app at the browsers in the user cache and at the system libraries.
        """
        # patchright puts PLAYWRIGHT_BROWSERS_PATH=0 into a built app: browsers in the app folder.
        cache_path: Path = ChromeSetup.determine_browsers_path()
        os.environ.setdefault(BROWSERS_PATH_ENV, str(cache_path))
        # LD_LIBRARY_PATH of the bootloader makes Chrome load the libraries bundled with Python.
        original_path: str | None = os.environ.get(ORIGINAL_LIBRARY_PATH_ENV)
        if original_path is None:
            os.environ.pop(LIBRARY_PATH_ENV, None)
        else:
            os.environ[LIBRARY_PATH_ENV] = original_path

    @staticmethod
    def _add_cookie_commands(commands: argparse._SubParsersAction):
        """
        Add the commands that move cookies between browsers.
        """
        cookies: argparse.ArgumentParser = commands.add_parser(
            'cookies',
            help='export or import the cookies of a profile, they are its logins',
        )
        actions: argparse._SubParsersAction = cookies.add_subparsers(
            dest='action',
            required=True,
        )
        export: argparse.ArgumentParser = actions.add_parser(
            'export',
            help='save the cookies of a profile in a file',
        )
        export.add_argument('name')
        export.add_argument('file', help='cookies.json or cookies.txt, - for stdout')
        export.add_argument('--site', help='only the cookies that this site gets: shop.example')
        export.add_argument(
            '--format',
            choices=[cookie_format.value for cookie_format in CookieFormat],
            help=(
                'json: Cookie-Editor and other extensions, playwright: storage_state, netscape: '
                'cookies.txt. Default: netscape for a .txt file, else json'
            ),
        )
        import_command: argparse.ArgumentParser = actions.add_parser(
            'import',
            help='add the cookies of a file to a profile',
        )
        import_command.add_argument('name')
        import_command.add_argument(
            'file',
            help=(
                'JSON of a browser extension, storage_state of Playwright or cookies.txt, - for '
                'stdin'
            ),
        )
        import_command.add_argument(
            '--replace',
            action='store_true',
            help='delete the old cookies of the sites in the file first',
        )

    @staticmethod
    def _add_transfer_commands(commands: argparse._SubParsersAction):
        """
        Add the commands that take profiles with their logins to another computer.
        """
        profiles: argparse.ArgumentParser = commands.add_parser(
            'profiles',
            help='move profiles with their logins to another computer',
            description=(
                f'The commands ask for the password of the file, or take it from '
                f'{TRANSFER_PASSWORD_ENV}.'
            ),
        )
        actions: argparse._SubParsersAction = profiles.add_subparsers(
            dest='action',
            required=True,
        )
        export: argparse.ArgumentParser = actions.add_parser(
            'export',
            help='write closed profiles with their logins into one file under a password',
        )
        export.add_argument('file', type=Path, help='new file: shop.absprofiles')
        export.add_argument('names', nargs='+', metavar='name')
        export.add_argument(
            '--all-logins',
            action='store_true',
            help='take every login of the page Logins, not only those of these profiles',
        )
        import_command: argparse.ArgumentParser = actions.add_parser(
            'import',
            help='add the profiles of such a file, the ones that are here stay as they are',
        )
        import_command.add_argument('file', type=Path)

    @staticmethod
    def _add_login_commands(commands: argparse._SubParsersAction):
        """
        Add the commands for the accounts of the page Logins.
        """
        logins: argparse.ArgumentParser = commands.add_parser(
            'logins',
            help='import or export the logins that all profiles share',
            description=(
                f'The file with the logins of this app has a password: the commands ask for it, or '
                f'take it from {TRANSFER_PASSWORD_ENV}.'
            ),
        )
        actions: argparse._SubParsersAction = logins.add_subparsers(
            dest='action',
            required=True,
        )
        import_command: argparse.ArgumentParser = actions.add_parser(
            'import',
            help='add the logins of a file, a second import changes nothing',
        )
        import_command.add_argument(
            'file',
            type=Path,
            help=(
                'lines "site, login, password, 2FA key", a CSV of Chrome, Firefox or a password '
                'manager, or a file of "logins export"'
            ),
        )
        import_command.add_argument(
            '--site',
            default='',
            metavar='shop.example',
            help='site of the lines that have none: "ann@mail.example:password"',
        )
        export: argparse.ArgumentParser = actions.add_parser(
            'export',
            help='write all logins into one file under a password',
        )
        export.add_argument('file', type=Path, help='new file: logins.json')

    @staticmethod
    def _add_history_commands(commands: argparse._SubParsersAction):
        """
        Add the command that takes the browsing history of another browser.
        """
        history: argparse.ArgumentParser = commands.add_parser(
            'browsing-history',
            help='import the browsing history of another browser into a profile',
        )
        actions: argparse._SubParsersAction = history.add_subparsers(
            dest='action',
            required=True,
        )
        import_command: argparse.ArgumentParser = actions.add_parser(
            'import',
            help='add the pages of a history file to a closed profile',
        )
        import_command.add_argument('name')
        import_command.add_argument(
            'file',
            type=Path,
            help=(
                'History of Chrome, Edge, Brave or Opera, places.sqlite of Firefox, or the export '
                'of Google Takeout or Safari'
            ),
        )

    @staticmethod
    def _add_table_commands(commands: argparse._SubParsersAction):
        """
        Add the commands that move profiles from and to a table.
        """
        table: argparse.ArgumentParser = commands.add_parser(
            'table',
            help='add the profiles of a table or of AdsPower, or write a table of all profiles',
        )
        actions: argparse._SubParsersAction = table.add_subparsers(
            dest='action',
            required=True,
        )
        import_command: argparse.ArgumentParser = actions.add_parser(
            'import',
            help='add a profile for each line of a file',
        )
        import_command.add_argument(
            'file',
            help=(
                '.xlsx or CSV with the titles name, proxy, tags, notes, cookies, start pages, or '
                'the text file of AdsPower, - for stdin'
            ),
        )
        import_command.add_argument(
            '--dry-run',
            action='store_true',
            help='only show what the import would do',
        )
        import_command.add_argument(
            '--rename-taken',
            action='store_true',
            help='add a profile whose name is taken as "shop-1 2"',
        )
        export: argparse.ArgumentParser = actions.add_parser(
            'export',
            help='write a CSV table of all profiles, without passwords and cookies',
        )
        export.add_argument('file', help='profiles.csv, - for stdout')

    @staticmethod
    def _add_import_command(commands: argparse._SubParsersAction):
        """
        Add the command that takes the profiles of another antidetect browser.
        """
        import_command: argparse.ArgumentParser = commands.add_parser(
            'import',
            help='add the profiles of another antidetect browser with their proxies and cookies',
            description=(
                'Add the profiles of your account in another antidetect browser. The command asks '
                f'for the token, or takes it from stdin or from the env {IMPORT_TOKEN_ENV}. Run '
                'it again for the rest after a break: profiles that are here stay as they are.'
            ),
        )
        import_command.add_argument(
            'source',
            choices=[kind.value for kind in SourceKind],
        )
        import_command.add_argument(
            '--dry-run',
            action='store_true',
            help='only show what the import would do',
        )
        import_command.add_argument(
            '--port',
            type=int,
            help='port of the API of its app, for one that does not use the usual port',
        )
        import_command.add_argument(
            '--no-cookies',
            action='store_true',
            help='take the profiles without their cookies',
        )
        import_command.add_argument(
            '--without-proxy',
            action='store_true',
            help='add a profile whose proxy cannot come too, sites see your own IP in it',
        )

    @staticmethod
    def _add_warm_up_command(commands: argparse._SubParsersAction):
        """
        Add the command that lets profiles live by themselves for a time.
        """
        warm_up: argparse.ArgumentParser = commands.add_parser(
            'warm-up',
            help='let closed profiles search, read sites and watch videos by themselves',
        )
        warm_up.add_argument('names', nargs='+', metavar='name')
        warm_up.add_argument(
            '--minutes',
            type=int,
            default=10,
            help='time of each profile, 1 to 120, default 10: about 250 MB of traffic',
        )
        warm_up.add_argument(
            '--no-videos',
            action='store_true',
            help='without YouTube: 10 minutes are about 130 MB of traffic',
        )
        warm_up.add_argument(
            '--search',
            action='append',
            default=[],
            help='a search of your own, repeat it for several',
        )
        warm_up.add_argument(
            '--site',
            action='append',
            default=[],
            help='a site of your own, shop.example, repeat it for several',
        )
        warm_up.add_argument(
            '--parallel',
            type=int,
            default=3,
            help='profiles that warm up at once, default 3',
        )
        warm_up.add_argument('--headless', action='store_true', help='without a window')
        warm_up.add_argument(
            '--allow-new-exit',
            action='store_true',
            help='go on in another country than before, or without the proxy of before',
        )

    def _add_code_commands(self, commands: argparse._SubParsersAction):
        """
        Add the commands for people who drive abs from their own code.
        """
        fetch: argparse.ArgumentParser = commands.add_parser(
            'fetch',
            help='download ABS for scripts unless it is here, and print the path of its program',
        )
        fetch.add_argument(
            'version',
            nargs='?',
            help=f'default: {ABS_VERSION}, the one that fits this version of the package',
        )
        doctor: argparse.ArgumentParser = commands.add_parser(
            'doctor',
            help='check ABS, what a page sees of it, and the way of an AI agent to the profiles',
        )
        doctor.add_argument('--proxy', help='check this proxy too')
        doctor.add_argument(
            '--os',
            choices=[platform.value for platform in FingerprintPlatform],
            help='device to check, default: the system of this computer',
        )
        doctor.add_argument(
            '--port',
            type=self._parse_port,
            help='port of the app for AI agents, default: the one in Settings',
        )
        doctor.add_argument('--json', action='store_true', help='answer for a program')

    @staticmethod
    def _parse_port(text: str) -> int:
        """
        Parse the port of the app: '8188' -> 8188.
        """
        if not text.isdecimal() or not 0 < int(text) < 65536:
            raise argparse.ArgumentTypeError('a port is a number from 1 to 65535')

        return int(text)

    @staticmethod
    def _parse_count(text: str) -> int:
        """
        Parse a number of sessions, seconds or minutes: '20' -> 20.
        """
        if not text.isdecimal() or not int(text):
            raise argparse.ArgumentTypeError('write a whole number from 1')

        return int(text)

    def _add_serve_command(self, commands: argparse._SubParsersAction):
        """
        Add the command that gives browsers to scripts of any language.
        """
        serve: argparse.ArgumentParser = commands.add_parser(
            'serve',
            help='browser server without a window: Playwright and Puppeteer connect to its address',
        )
        serve.add_argument(
            '--host',
            default='0.0.0.0' if self.is_in_container() else '127.0.0.1',
            help='0.0.0.0 serves other computers and asks for a token, the default in a container',
        )
        serve.add_argument(
            '--port',
            type=self._parse_port,
            default=SERVER_PORT,
            help=f'default: {SERVER_PORT}',
        )
        serve.add_argument(
            '--token',
            default=os.environ.get(TOKEN_ENV),
            help=f'access token, env {TOKEN_ENV}. Without it a server for others makes one up',
        )
        serve.add_argument(
            '--max-sessions',
            type=self._parse_count,
            default=10,
            help='browsers at once, default 10',
        )
        serve.add_argument(
            '--idle-timeout',
            type=self._parse_count,
            default=300,
            metavar='SECONDS',
            help='close a browser whose client has not come back for this time, default 300',
        )
        serve.add_argument(
            '--max-minutes',
            type=self._parse_count,
            help='close any browser after this time, default: never',
        )

    @staticmethod
    def _parse_agent(text: str) -> AgentKind:
        """
        Parse the name of a program with an AI agent: 'codex'.
        """
        try:
            return AgentKind(text.lower())

        except ValueError as error:
            names: str = ', '.join(kind.value for kind in AgentKind)
            raise argparse.ArgumentTypeError(
                f'the app knows {names}. For another program: antidetect connect --show',
            ) from error

    def _add_agent_commands(self, commands: argparse._SubParsersAction):
        """
        Add the commands that give the profiles to an AI agent.
        """
        connect: argparse.ArgumentParser = commands.add_parser(
            'connect',
            help='let Claude Code, Codex, Cursor, OpenCode and Gemini CLI use your profiles',
        )
        connect.add_argument(
            'agents',
            nargs='*',
            metavar='agent',
            type=self._parse_agent,
            help='claude, codex, cursor, opencode or gemini, default: all on this computer',
        )
        connect.add_argument(
            '--show',
            action='store_true',
            help='only print the settings and the links for any other program with MCP',
        )
        connect.add_argument(
            '--mcpb',
            type=Path,
            metavar='file',
            help='only write an extension for Claude Desktop: antidetect.mcpb',
        )
        connect.add_argument(
            '--port',
            type=self._parse_port,
            help='port of the app, default: the one in Settings',
        )
        disconnect: argparse.ArgumentParser = commands.add_parser(
            'disconnect',
            help='refuse these programs from now on and take the app out of them',
        )
        disconnect.add_argument(
            'agents',
            nargs='*',
            metavar='agent',
            type=self._parse_agent,
            help='claude, codex, cursor, opencode or gemini, default: all on this computer',
        )
        disconnect.set_defaults(show=False, mcpb=None, port=None)
        mcp: argparse.ArgumentParser = commands.add_parser(
            'mcp',
            help='MCP server for an AI agent, which starts it by itself',
        )
        mcp.add_argument(
            '--agent',
            default='',
            metavar='key',
            help='key that antidetect connect has written for this program',
        )
        mcp.add_argument(
            '--port',
            type=self._parse_port,
            help='port of the running app, default: the one in Settings',
        )

    def _generate_parser(self) -> argparse.ArgumentParser:
        """
        Generate the argument parser with every command.
        """
        parser = argparse.ArgumentParser(
            prog='antidetect',
            description='Chrome profiles with their own proxy, location and storage.',
        )
        parser.add_argument('--version', action='version', version=f'{APP_TITLE} {__version__}')
        parser.add_argument(
            '--data',
            type=Path,
            help=(
                'data folder, default $ANTIDETECT_HOME, ./user_data '
                'or ~/.antidetect-browser-solution'
            ),
        )
        parser.set_defaults(
            host='127.0.0.1',
            port=None,
            native=self.is_native_default(),
            no_show=False,
            token=os.environ.get(TOKEN_ENV),
        )
        commands = parser.add_subparsers(dest='command')
        gui = commands.add_parser('gui', help='open the GUI, the default command')
        gui.add_argument(
            '--host',
            default='127.0.0.1',
            help='0.0.0.0 serves other machines, set --token then',
        )
        gui.add_argument(
            '--port',
            type=self._parse_port,
            help='default: the port in Settings, 8188',
        )
        gui.add_argument(
            '--native',
            action='store_true',
            help='own window instead of a browser tab',
        )
        gui.add_argument('--no-show', action='store_true', help='do not open a browser tab')
        gui.add_argument(
            '--token',
            default=os.environ.get(TOKEN_ENV),
            help=f'access token, env {TOKEN_ENV}',
        )
        commands.add_parser('list', help='list profiles')
        create = commands.add_parser('create', help='create a profile')
        create.add_argument('name')
        create.add_argument(
            '--proxy',
            help='any format: socks5://user:pass@host:port, host:port:user:pass, vless://...',
        )
        create.add_argument(
            '--browser',
            choices=[kind.value for kind in BrowserKind],
            help='default: the browser of new profiles in Settings',
        )
        create.add_argument(
            '--os',
            choices=[platform.value for platform in FingerprintPlatform],
            help='computer that sites see, only on ABS. Default: the one that you have',
        )
        create.add_argument('--tag', action='append', default=[], help='repeat it for several')
        create.add_argument(
            '--color',
            choices=[color.value for color in ProfileColor],
            help='default: one that few other profiles have',
        )
        create.add_argument(
            '--sticky',
            action='store_true',
            help='experimental: keep one exit IP, see the sticky command',
        )
        start = commands.add_parser(
            'start',
            help='start a profile and wait until its browser closes',
        )
        start.add_argument('name')
        start.add_argument('--headless', action='store_true', help='without a window')
        start.add_argument(
            '--allow-own-ip',
            action='store_true',
            help='start also when the profile has lost its proxy and sites would see your own IP',
        )
        start.add_argument('--cdp', action='store_true', help='print a CDP address for automation')
        start.add_argument(
            '--allow-older-browser',
            action='store_true',
            help='start also when a newer browser has written the profile, it can lose its logins',
        )
        reset = commands.add_parser(
            'reset',
            help='delete the cookies, logins and tabs of profiles and take a new exit IP',
        )
        reset.add_argument('names', nargs='+', metavar='name')
        reset.add_argument('--keep-ip', action='store_true', help='keep the exit IP')
        delete = commands.add_parser(
            'delete',
            help=f'move a profile into the trash, it can come back for {TRASH_DAYS} days',
        )
        delete.add_argument('name')
        delete.add_argument(
            '--forever',
            action='store_true',
            help='delete it at once with its cookies and logins',
        )
        trash = commands.add_parser(
            'trash',
            help='list deleted profiles, take one back or empty the trash',
        )
        trash.add_argument(
            'action',
            choices=['list', 'restore', 'empty'],
            nargs='?',
            default='list',
        )
        trash.add_argument('name', nargs='?', help='restore: id or name of the profile')
        self._add_cookie_commands(commands)
        self._add_transfer_commands(commands)
        self._add_login_commands(commands)
        self._add_history_commands(commands)
        self._add_warm_up_command(commands)
        self._add_agent_commands(commands)
        self._add_table_commands(commands)
        self._add_import_command(commands)
        proxies = commands.add_parser(
            'proxies',
            help='list, add or check saved proxies, update those of subscriptions',
        )
        proxies.add_argument(
            'action',
            choices=['list', 'add', 'check', 'update'],
            nargs='?',
            default='list',
        )
        proxies.add_argument(
            'source',
            nargs='?',
            help=(
                'add: a file with one proxy, server link or address of a subscription per line, '
                '- for stdin'
            ),
        )
        proxies.add_argument('--tag', action='append', default=[], help='add: tag of the proxies')
        sticky = commands.add_parser(
            'sticky',
            help='experimental: keep one exit IP for a profile of a rotating proxy',
        )
        sticky.add_argument('name')
        sticky.add_argument(
            'action',
            choices=['status', 'on', 'off', 'new-ip'],
            nargs='?',
            default='status',
        )
        sticky.add_argument(
            '--template',
            help='on: login of an unknown provider, {user}-session-{session}, "" takes it away',
        )
        browsers = commands.add_parser('browsers', help='show which browsers are installed')
        browsers.add_argument(
            '--install',
            action='store_true',
            help='download Chromium of patchright first',
        )
        abs_command = commands.add_parser(
            'abs',
            help='download or update ABS, the own Chromium, or show its build',
        )
        abs_command.add_argument(
            'action',
            choices=['status', 'install'],
            nargs='?',
            default='status',
        )
        abs_command.add_argument(
            'archive',
            nargs='?',
            type=Path,
            help='install: a downloaded abs-<version>-<platform>.tar.xz, not the newest release',
        )
        tunnel = commands.add_parser(
            'tunnel',
            help='download Mihomo, the program for vless:// and other links of VPN servers',
        )
        tunnel.add_argument(
            'action',
            choices=['status', 'install'],
            nargs='?',
            default='status',
        )
        self._add_code_commands(commands)
        self._add_serve_command(commands)
        shortcut = commands.add_parser(
            'shortcut',
            help='add the app to the Start menu, Applications or the app menu',
        )
        shortcut.add_argument('--remove', action='store_true', help='delete the shortcuts')

        return parser

    def _list_profiles(self):
        """
        Write the profiles table.
        """
        store: Store = self.manager.store
        profiles: list[Profile] = store.list_profiles()
        if not profiles:
            self.write(
                'No profiles. Create one: antidetect create <name> --proxy user:pass@host:port',
            )
            return

        for profile in profiles:
            proxy_text: str = 'no proxy'
            if profile.proxy_id:
                entry: ProxyEntry | None = store.proxy_by_id.get(
                    profile.proxy_id,
                )
                proxy_text = 'proxy is gone'
                if entry:
                    proxy_text = store.parse_proxy(entry).masked
            tags: str = ', '.join(profile.tags)
            name: str = f'{profile.name:<24}'
            browser: str = f'{profile.browser:<9}'
            self.write(
                f'{profile.profile_id}  {name} {browser} {proxy_text}  {tags}',
            )

    def _create_profile(self, arguments: argparse.Namespace):
        """
        Create a profile with an optional proxy.
        """
        profile: Profile = self.manager.writer.create_profile(
            name=arguments.name,
            fields=ProfileFields(
                proxy=arguments.proxy,
                browser=arguments.browser,
                os=arguments.os,
                tags=arguments.tag,
                color=arguments.color,
                sticky_session=arguments.sticky,
            ),
        )
        browser_title: str = BROWSER_TITLE_BY_KIND[profile.browser]
        self.write(
            f'Created {profile.name} ({profile.profile_id}) on {browser_title}',
        )
        is_picked: bool = (
            bool(arguments.browser)
            or self.manager.store.settings.is_browser_chosen
        )
        if (
                profile.browser is not BrowserKind.ABS
                and not is_picked
                and AbsInstallation().determine_target()
        ):
            self.write_note(OWN_DEVICE_HINT.format(browser=browser_title))

    @staticmethod
    def _end_on_sigterm():
        """
        Make SIGTERM cancel the running command as Ctrl+C does.
        """
        if sys.platform != 'win32':
            command: asyncio.Task = asyncio.current_task()
            # 'docker stop' sends SIGTERM and then kills Chrome, before it saves the last cookies.
            asyncio.get_running_loop().add_signal_handler(
                signal.SIGTERM,
                command.cancel,
            )

    async def _start_profile(self, arguments: argparse.Namespace):
        """
        Start a profile and wait until its browser closes or Ctrl+C.
        """
        profile: Profile = self.manager.store.get_profile(arguments.name)
        self._end_on_sigterm()
        session: BrowserSession = await self.manager.start(
            profile_id=profile.profile_id,
            headless=arguments.headless,
            cdp=arguments.cdp,
            allow_own_ip=arguments.allow_own_ip,
            allow_older_browser=arguments.allow_older_browser,
        )
        geo: GeoInfo | None = None
        if session.proxy_check:
            geo = session.proxy_check.geo
        timezone: str = session.plan.timezone or 'system'
        exit_ip: str = geo.ip if geo else 'own'
        self.write(
            f'Started {profile.name}: timezone {timezone}, exit IP {exit_ip}',
        )
        if session.cdp_url:
            self.write(f'CDP: {session.cdp_url}')
        try:
            # Trap: stdout of a pipe waits for 8 KB, a script gets the address when Chrome closes.
            self.flush_output()
            # A script takes the first tab of a browser with a CDP port.
            if not arguments.cdp and not arguments.headless:
                # Workaround: NiceGUI imports for about a second, other commands skip it.
                from antidetect.gui.start_page import StartPage

                await StartPage(self.manager).open_first_tab(session)
            await session.closed.wait()
        finally:
            await self.manager.stop(profile.profile_id)

    async def _reset_profiles(self, arguments: argparse.Namespace):
        """
        Delete the browser data of profiles and write what happened to their exit IPs.
        """
        profiles: list[Profile] = [
            self.manager.store.get_profile(name)
            for name in arguments.names
        ]
        is_failed: bool = False
        for profile in profiles:
            try:
                exit_change: ExitChange = await self.manager.reset_browser_data(
                    profile_id=profile.profile_id,
                    keep_exit=arguments.keep_ip,
                )

            except (ProfileAlreadyRunningError, OSError) as error:
                self.write_error(f'{profile.name}: {error}')
                is_failed = True
                continue

            self.write(f'Reset {profile.name}. {exit_change.text}')
        if is_failed:
            raise SystemExit(1)

    async def _delete_profile(self, arguments: argparse.Namespace):
        """
        Delete a profile.
        """
        profile: Profile = self.manager.store.get_profile(arguments.name)
        trash_id: str | None = await self.manager.delete_profile(
            profile_id=profile.profile_id,
            is_forever=arguments.forever,
        )
        self.write(f'Deleted {profile.name}')
        if trash_id:
            self.write_note(
                TRASHED_PROFILE_HINT.format(days=TRASH_DAYS, trash_id=trash_id),
            )
        self.manager.trash.clean()

    def _list_trash(self):
        """
        Write the table of the deleted profiles.
        """
        trashed_profiles: list[TrashedProfile] = (
            self.manager.trash.list_profiles()
        )
        if not trashed_profiles:
            self.write('The trash is empty')
            return

        for trashed in trashed_profiles:
            deleted_at: datetime = trashed.deleted_at.astimezone()
            expires_at: datetime = trashed.expires_at.astimezone()
            self.write(
                f'{trashed.trash_id}  {trashed.name:<24} deleted {deleted_at:%Y-%m-%d}, '
                f'gone for good {expires_at:%Y-%m-%d}',
            )

    async def _run_trash(self, arguments: argparse.Namespace):
        """
        List deleted profiles, take one back or empty the trash.
        """
        if arguments.action == 'list':
            self.manager.trash.clean()
            self._list_trash()
            return

        if arguments.action == 'empty':
            count: int = self.manager.trash.delete_all()
            self.write(f'Deleted for good: {count}')
            return

        if not arguments.name:
            self.write_error('Name the profile: antidetect trash restore shop-1')
            raise SystemExit(2)

        restored: RestoredProfile = await self.manager.restore_profile(
            arguments.name,
        )
        self.write(f'Restored {restored.profile.name}')
        for change in restored.changes:
            self.write_note(change)

    def _write_export_notes(
        self,
        profile: Profile,
        read_cookies: ProfileCookies,
        left_out_count: int,
    ):
        """
        Write what an exported file does not have.
        """
        if left_out_count:
            self.write_note(LEFT_OUT_COOKIES_TEXT.format(count=left_out_count))
        if read_cookies.unreadable_count:
            self.write_note(
                CookieJar.describe_unreadable(
                    profile=profile,
                    count=read_cookies.unreadable_count,
                ),
            )
        if read_cookies.bound_sites:
            self.write_note(
                BOUND_LOGINS_TEXT.format(
                    sites=', '.join(read_cookies.bound_sites),
                ),
            )

    async def _export_cookies(self, arguments: argparse.Namespace):
        """
        Write the cookies of a profile into a file or to stdout.
        """
        profile: Profile = self.manager.store.get_profile(arguments.name)
        cookie_format: CookieFormat = CookieFormat.JSON
        if arguments.format:
            cookie_format = CookieFormat(arguments.format)
        elif arguments.file.endswith('.txt'):
            cookie_format = CookieFormat.NETSCAPE
        read_cookies: ProfileCookies = await self.manager.read_cookies(
            profile_id=profile.profile_id,
            site=arguments.site,
        )
        if arguments.site and not read_cookies.cookies:
            self._write_export_notes(
                profile=profile,
                read_cookies=read_cookies,
                left_out_count=0,
            )
            self.write_error(
                f'{profile.name} has no cookies of {arguments.site}.',
            )
            raise SystemExit(1)

        writer: CookieFileWriter = CookieFileWriter()
        left_out_count: int = writer.count_left_out(
            cookies=read_cookies.cookies,
            cookie_format=cookie_format,
        )
        content: bytes = writer.write(
            cookies=read_cookies.cookies,
            cookie_format=cookie_format,
        ).encode()
        if arguments.file == '-':
            sys.stdout.buffer.write(content)
        else:
            opener: partial = partial(os.open, mode=0o600)
            with open(arguments.file, 'wb', opener=opener) as file:
                # Trap: os.open() gives 'mode' only to a new file, an old one keeps 0o644.
                if (
                        sys.platform != 'win32'
                        and stat.S_ISREG(os.fstat(file.fileno()).st_mode)
                ):
                    with contextlib.suppress(PermissionError):
                        os.fchmod(file.fileno(), 0o600)
                file.write(content)
            count: str = writer.describe_count(
                len(read_cookies.cookies) - left_out_count,
            )
            self.write_note(
                f'Saved {count} of {profile.name} in {arguments.file}. Keep the file like a '
                'password: whoever has it is in these accounts.',
            )
        self._write_export_notes(
            profile=profile,
            read_cookies=read_cookies,
            left_out_count=left_out_count,
        )

    def _read_source(self, source: str | None) -> bytes:
        """
        Read a file, or stdin for '-' and for a command without a file.
        """
        if source not in (None, '-'):
            return Path(source).read_bytes()

        if sys.stdin.isatty():
            keys: str = 'Ctrl+Z and Enter' if sys.platform == 'win32' else 'Ctrl+D'
            self.write_note(f'Paste the text here, press Enter and then {keys}')

        return sys.stdin.buffer.read()

    async def _import_cookies(self, arguments: argparse.Namespace):
        """
        Add the cookies of a file or of stdin to a profile and write which ones it did not take.
        """
        profile: Profile = self.manager.store.get_profile(arguments.name)
        content: bytes = self._read_source(arguments.file)
        parsed: ParsedCookies = CookieFileParser().parse_file(content)
        saved: SavedCookies = await self.manager.save_cookies(
            profile_id=profile.profile_id,
            parsed=parsed,
            replace=arguments.replace,
        )
        count: str = CookieFileWriter.describe_count(saved.saved)
        self.write(f'Saved {count} in {profile.name}, skipped {len(saved.skipped)}')
        for skipped in saved.skipped:
            self.write(
                f'  ? {skipped.item}: {skipped.name} of {skipped.domain}: {skipped.reason}',
            )
        if parsed.storage_count:
            self.write(STORAGE_LEFT_OUT_TEXT)
        if not saved.saved:
            raise SystemExit(1)

    async def _import_history(self, arguments: argparse.Namespace):
        """
        Add the pages of a history file to a profile and write which ones it did not take.
        """
        profile: Profile = self.manager.store.get_profile(arguments.name)
        parser: VisitFileParser = VisitFileParser()
        parsed: ParsedVisits = parser.parse_file(arguments.file)
        saved: SavedVisits = await self.manager.save_visits(
            profile_id=profile.profile_id,
            parsed=parsed,
        )
        self.write(f'Saved {parser.describe_count(saved.saved)} in {profile.name}')
        for count, reason in (
            (saved.known, 'known already'),
            (saved.old, 'older than 90 days, the browser keeps nothing older'),
            (saved.wrong, 'without a web address or a time'),
        ):
            if count:
                self.write(f'  left out {count:,}: {reason}')
        if not saved.saved and not saved.known:
            raise SystemExit(1)

    async def _import_table(self, arguments: argparse.Namespace):
        """
        Add the profiles of a table and write which lines have none.
        """
        importer: ProfileImporter = ProfileImporter(self.manager)
        plan: ProfileList = importer.plan(
            profile_list=importer.parser.parse_file(
                self._read_source(arguments.file),
            ),
            renames_taken=arguments.rename_taken,
        )
        for left_out in plan.left_out:
            subject: str = f'{left_out.name}: ' if left_out.name else ''
            self.write_error(f'  - {left_out.line}: {subject}{left_out.reason}')
        if plan.unknown_columns:
            self.write(f'Not taken: {", ".join(plan.unknown_columns)}')
        if plan.without_proxy_count:
            self.write(f'No proxy: {plan.without_proxy_count}. {NO_PROXY_TEXT}')
        if arguments.dry_run:
            for listed in plan.profiles:
                self.write(f'  + {listed.line}: {listed.name}  {listed.proxy or "no proxy"}')
                for warning in listed.warnings:
                    self.write(f'      {warning}')
            self.write(f'Would add {len(plan.profiles)}, leave out {len(plan.left_out)}')
            return

        count: int = 0
        async for added_profiles in importer.add(plan.profiles):
            count += len(added_profiles)
            for added in added_profiles:
                self.write(f'  + {added.line}: {added.name}')
                for warning in added.warnings:
                    self.write(f'      {warning}')
        self.write(f'Added {count}, left out {len(plan.left_out)}')
        if not count:
            raise SystemExit(1)

    def _read_import_token(self, info: SourceInfo) -> str:
        """
        Read the token of another browser from the env, a question without an echo or stdin.
        """
        token: str = os.environ.get(IMPORT_TOKEN_ENV, '')
        if token or not info.takes_token:
            return token

        for number, step in enumerate(info.steps, start=1):
            self.write_note(f'{number}. {step}')
        if not sys.stdin.isatty():
            return sys.stdin.readline().strip()

        ending: str = '' if info.needs_token else ', or Enter without one'

        return getpass.getpass(f'Token of {info.title}{ending}: ')

    def _write_move_end(self, mover: ProfileMover):
        """
        Write what did not come from the other browser.
        """
        for left_out in mover.left_out:
            self.write_error(f'  - {left_out.name}: {left_out.reason}')
        if mover.missing_extensions:
            self.write('Extensions that are not here yet:')
        for extension in sorted(mover.missing_extensions):
            self.write(f'  {extension.url or extension.title}')

    async def _move_profiles(self, arguments: argparse.Namespace):
        """
        Add the profiles of another antidetect browser and write which ones stay there.
        """
        source: SourceKind = SourceKind(arguments.source)
        info: SourceInfo = SOURCE_INFO_BY_KIND[source]
        if info.is_beta:
            self.write_note(BETA_TEXT.format(title=info.title))
        token: str = self._read_import_token(info)
        access: SourceAccess = SourceAccess(
            token=SecretStr(token),
            port=arguments.port,
        )
        mover: ProfileMover = ProfileMover(
            manager=self.manager,
            source=SOURCE_BY_KIND[source](access),
        )
        mover.takes_cookies = not arguments.no_cookies
        try:
            found: ProfileList = await mover.find_profiles()

        finally:
            if mover.report_url:
                self.write_note(f'Tell us about the answer: {mover.report_url}')

        plan: ProfileList = mover.choose(
            plan=found,
            source_ids=None,
            takes_without_proxy=arguments.without_proxy,
        )
        for left_out in plan.left_out:
            self.write_error(f'  - {left_out.name}: {left_out.reason}')
        if arguments.dry_run:
            for listed in plan.profiles:
                self.write(f'  + {listed.name}  {listed.proxy or "no proxy"}')
                for warning in listed.warnings:
                    self.write(f'      {warning}')
            counts: str = f'{len(plan.profiles)}, leave out {len(plan.left_out)}'
            self.write(f'Would add {counts}')
            return

        count: int = 0
        try:
            async for added_profiles in mover.move(plan.profiles):
                count += len(added_profiles)
                for added in added_profiles:
                    self.write(f'  + {added.name}  cookies: {added.cookie_count}')
                    for warning in added.warnings:
                        self.write(f'      {warning}')

        finally:
            self._write_move_end(mover)
            left_out_count: int = len(plan.left_out) + len(mover.left_out)
            self.write(f'Added {count}, left out {left_out_count}')

    def _export_table(self, target: str):
        """
        Write a table of all profiles into a file or to stdout.
        """
        text: str = ProfileTable(self.manager.store).write()
        if target == '-':
            self.write(text.rstrip())
            return

        # Trap: Excel reads a CSV file without '\ufeff' in the code page of the country.
        Path(target).write_text(text, encoding='utf-8-sig', newline='')
        self.write(f'Saved {target}')

    @staticmethod
    def _read_password(is_new: bool) -> str:
        """
        Return the password of a file with profiles, a typed new one is asked twice.
        """
        password: str | None = os.environ.get(TRANSFER_PASSWORD_ENV)
        if password is not None:
            return password

        if not sys.stdin or not sys.stdin.isatty():
            raise TransferError(
                f'Put the password of the file into {TRANSFER_PASSWORD_ENV}: nobody can type it '
                'here.',
            )

        password = getpass.getpass('Password of the file: ')
        if is_new and getpass.getpass('The same password again: ') != password:
            raise TransferError(PASSWORDS_DIFFER_TEXT)

        return password

    def _write_transferred(self, transferred: list[TransferredProfile]):
        """
        Write the moved profiles and what of them stays behind.
        """
        for profile in transferred:
            self.write(profile.name)
            if profile.taken_name:
                self.write(
                    f'  {profile.taken_name} is here already: the new profile is {profile.name}',
                )
            for note in profile.notes:
                self.write(f'  {note}')
        if any(profile.is_from_other_system for profile in transferred):
            self.write_note(OTHER_SYSTEM_TEXT)
        self.write_note(TWO_COMPUTERS_TEXT)

    async def _export_profiles(self, arguments: argparse.Namespace):
        """
        Write profiles with their logins into a new file.
        """
        profile_ids: list[str] = [
            self.manager.store.get_profile(name).profile_id
            for name in arguments.names
        ]
        if arguments.file.exists():
            raise TransferError(
                f'{arguments.file} is there already: choose another name.',
            )

        export: ProfileExport = ProfileExport(self.manager)
        transferred: list[TransferredProfile] = await export.export(
            profile_ids=list(dict.fromkeys(profile_ids)),
            path=arguments.file,
            password=self._read_password(is_new=True),
            progress=TransferProgress(),
            takes_all_logins=arguments.all_logins,
        )
        self._write_transferred(transferred)

    async def _import_profiles(self, arguments: argparse.Namespace):
        """
        Add the profiles of a file with logins.
        """
        profile_import: ProfileImport = ProfileImport(self.manager)
        transferred: list[TransferredProfile] = await profile_import.take(
            path=arguments.file,
            password=self._read_password(is_new=False),
            progress=TransferProgress(),
        )
        self._write_transferred(transferred)
        taken: TakenLogins = profile_import.taken_logins
        if taken.added_count or taken.united_count:
            self.write(
                f'Logins: {taken.added_count} added, {taken.united_count} united with those here',
            )

    def _export_logins(self, path: Path):
        """
        Write all accounts into a new file.
        """
        if path.exists():
            raise LoginVaultError(f'{path} is there already: choose another name.')

        count: int = self.manager.logins.export_file(
            path=path,
            password=self._read_password(is_new=True),
        )
        self.write(f'Exported {count} logins')

    def _import_logins(self, path: Path, site: str):
        """
        Add the accounts of a table or of an exported file.
        """
        text: str | None = TextDecoder.decode(path.read_bytes())
        if text is None:
            raise LoginVaultError(f'{path} is not a text: export a CSV file.')

        if text.lstrip().startswith('{'):
            taken: TakenLogins = self.manager.logins.import_file(
                path=path,
                password=self._read_password(is_new=False),
            )
            self.write(f'{taken.added_count} added, {taken.united_count} united with those here')
            return

        parsed: list[ParsedLogin] = [
            ParsedLogin(
                number=row.number,
                problem='no site in it: add --site shop.example',
            )
            if row.login and not row.login.site
            else row
            for row in LoginReader().parse(text=text, site=site)
        ]
        rows: list[SiteLogin] = [row.login for row in parsed if row.login]
        count_by_change: Counter[LoginChange] = Counter(
            self.manager.logins.compare(rows),
        )
        self.manager.logins.take_table(rows)
        self.write(
            f'{count_by_change[LoginChange.NEW]} added, '
            f'{count_by_change[LoginChange.CHANGED]} changed, '
            f'{count_by_change[LoginChange.SAME]} here already',
        )
        for row in parsed:
            if not row.login:
                self.write_error(f'Line {row.number}: {row.problem}')
        if not rows:
            raise SystemExit(1)

    def _write_warm_up_end(self, run: WarmUpRun):
        """
        Write how a warm-up has ended.
        """
        if run.status is WarmUpStatus.FAILED:
            self.write_error(f'{run.profile_name}: {run.reason}')
            return

        title: str = 'Done' if run.status is WarmUpStatus.DONE else 'Stopped'
        counts: str = run.counts.describe(run.new_cookie_count)
        end_text: str = ', '.join(filter(None, (run.reason, counts)))
        self.write(f'{run.profile_name}: {title}: {end_text}')

    async def _follow_warm_ups(
        self,
        service: WarmUpService,
        runs: list[WarmUpRun],
    ):
        """
        Write what profiles do in their warm-ups until the last one has ended.
        """
        written_count_by_id: Counter[str] = Counter()
        while runs:
            await asyncio.sleep(0.2)
            for run in runs:
                written_count: int = written_count_by_id[run.run_id]
                for deed_line in run.list_lines(written_count):
                    self.write(f'{run.profile_name}: {deed_line.text}')
                written_count_by_id[run.run_id] = len(run.deeds)
            busy_runs: list[WarmUpRun] = [
                run
                for run in runs
                if service.is_busy(run.profile_id)
            ]
            for run in runs:
                if run not in busy_runs:
                    self._write_warm_up_end(run)
            runs = busy_runs
            self.flush_output()

    def _generate_warm_up_request(
        self,
        arguments: argparse.Namespace,
    ) -> WarmUpRequest:
        """
        Generate the wishes for a warm-up, or write which option is wrong.
        """
        try:
            return WarmUpRequest(
                minutes=arguments.minutes,
                videos=not arguments.no_videos,
                searches=arguments.search,
                sites=arguments.site,
                headless=arguments.headless,
                parallel=arguments.parallel,
                allow_new_exit=arguments.allow_new_exit,
            )

        except ValidationError as error:
            for problem in error.errors():
                text: str = problem['msg'].removeprefix('Value error, ')
                self.write_error(f'{problem["loc"][0]}: {text}')
            raise SystemExit(1) from error

    async def _warm_up(self, arguments: argparse.Namespace):
        """
        Warm profiles up and write what they do until the last one has ended.
        """
        request: WarmUpRequest = self._generate_warm_up_request(arguments)
        profiles: list[Profile] = [
            self.manager.store.get_profile(name)
            for name in arguments.names
        ]
        self._end_on_sigterm()
        service: WarmUpService = WarmUpService(self.manager)
        runs: list[WarmUpRun] = []
        for profile in profiles:
            try:
                run: WarmUpRun = service.start(
                    profile_id=profile.profile_id,
                    request=request,
                )

            except BrowserUnavailableError as error:
                self.write_error(f'{profile.name}: {error}')
                continue

            except (
                NewExitError,
                OwnIpForbiddenError,
                ProfileBusyError,
            ) as error:
                self.write_error(str(error))
                continue

            runs.append(run)
        try:
            await self._follow_warm_ups(service=service, runs=runs)

        finally:
            await service.stop_all()
        done_runs: list[WarmUpRun] = [
            run
            for run in runs
            if run.status is WarmUpStatus.DONE
        ]
        if len(done_runs) < len(profiles):
            raise SystemExit(1)

    def _write_proxy(self, entry: ProxyEntry):
        """
        Write one line about a saved proxy.
        """
        state: str = 'unchecked'
        if entry.check and entry.check.is_ok and entry.check.geo:
            geo: GeoInfo = entry.check.geo
            place: str = f'{geo.ip} {geo.country_code} {geo.timezone}'
            state = f'ok {entry.check.latency_ms} ms  {place}'
        elif entry.check:
            state = f'failed: {entry.check.error}'
        address: str = f'{self.manager.store.parse_proxy(entry).masked:<44}'
        self.write(f'{entry.proxy_id}  {address} {state}')

    @staticmethod
    def _decode_proxies(content: bytes) -> str:
        """
        Decode a list of proxies that another program has saved.
        """
        # PowerShell 5.1 writes UTF-16 with '>', a note of Notepad can be in windows-1251.
        try:
            return content.decode(json.detect_encoding(content))

        except UnicodeDecodeError:
            return content.decode(locale.getencoding(), errors='replace')

    async def _load_subscriptions(self, urls: list[str], tags: list[str]):
        """
        Load the servers of subscriptions and write what has changed.
        """
        subscriptions: Subscriptions = Subscriptions(self.manager.store)
        for url in urls:
            change: SubscriptionChange = await subscriptions.load(
                url=url,
                tags=tags,
            )
            self.write(
                f'{subscriptions.get_host(url)}: {len(change.added_ids)} new servers, '
                f'{len(change.changed_ids)} changed, {change.removed_count} removed, '
                f'skipped {change.skipped_count} lines',
            )

    async def _add_proxies(self, arguments: argparse.Namespace):
        """
        Save the proxies and the subscriptions of a list.
        """
        store: Store = self.manager.store
        source_text: str = self._decode_proxies(
            self._read_source(arguments.source),
        )
        urls, list_text = store.parser.split_subscriptions(source_text)
        pasted, bad_lines = store.parser.parse_lines(list_text)
        entries: list[ProxyEntry] = store.add_pasted(
            pasted=pasted,
            tags=arguments.tag,
        )
        if pasted or bad_lines or not urls:
            self.write(f'Saved {len(entries)} proxies, skipped {len(bad_lines)} lines')
        for bad_line in bad_lines:
            self.write(f'  ? {store.parser.mask_line(bad_line)}')
        await self._load_subscriptions(urls=urls, tags=arguments.tag)
        if bad_lines and not entries and not urls:
            raise ProxyFormatError(PROXY_FORMATS_TEXT)

    async def _run_proxies(self, arguments: argparse.Namespace):
        """
        List, add, check or update saved proxies.
        """
        store: Store = self.manager.store
        if arguments.action == 'add':
            await self._add_proxies(arguments)
            return

        if arguments.action == 'update':
            await self._load_subscriptions(
                urls=Subscriptions(store).list_urls(),
                tags=[],
            )
            return

        entries: list[ProxyEntry] = store.list_proxies()
        if arguments.action == 'check':
            entries = await self.manager.check_proxies(
                [entry.proxy_id for entry in entries],
            )
        for entry in entries:
            self._write_proxy(entry)

    def _write_sticky(self, status: StickyStatus):
        """
        Write the sticky session of a profile.
        """
        self.write(f'{status.state.value:<9} {status.text}')
        if status.current_exit:
            self.write(f'{"exit":<9} {status.current_exit.text}')

    async def _run_sticky(self, arguments: argparse.Namespace):
        """
        Show, switch or renew the sticky session of a profile.
        """
        profile: Profile = self.manager.store.get_profile(arguments.name)
        if arguments.template is not None:
            self.manager.sticky.save_template(
                profile=profile,
                template=arguments.template,
            )
        if arguments.action in ('on', 'off'):
            profile = self.manager.store.update_profile(
                profile_id=profile.profile_id,
                changes={'sticky_session': arguments.action == 'on'},
            )
        status: StickyStatus = self.manager.sticky.describe(profile)
        if arguments.action == 'new-ip':
            status = await self.manager.renew_exit(profile.profile_id)
        self._write_sticky(status)

    def _list_browsers(self):
        """
        Write which browsers can start.
        """
        setup: ChromeSetup = ChromeSetup(self.manager.store.settings)
        for kind in BrowserKind:
            missing: str | None = setup.check_browser(kind)
            self.write(f'{kind.value:<9} {missing or "ready"}')

    async def _write_progress(self, progress: AbsProgress):
        """
        Write each stage of a running install and every tenth of its download.
        """
        written: str = ''
        while True:
            line: str = progress.stage
            if progress.total_bytes:
                percent: int = progress.done_bytes * 10 // progress.total_bytes * 10
                line = f'{progress.stage} {percent}%'
            if line and line != written:
                self.write(line)
                written = line
            await asyncio.sleep(0.5)

    def _write_app_control(self, installation: AbsInstallation):
        """
        Warn that Windows can refuse to start abs.
        """
        if installation.is_app_control_on():
            self.write(f'{"warning":<10} {APP_CONTROL_WARNING}')

    def _write_abs_build(self, installation: AbsInstallation, build: AbsBuild):
        """
        Write a build of abs with the parts of Google Chrome it has.
        """
        self.write(f'{"ABS":<10} {build.version}  {build.binary_path}')
        parts: GoogleParts = installation.determine_google_parts(
            installation.determine_app_path(build.path),
        )
        widevine: str = parts.widevine_version or 'missing: install Google Chrome, run abs install'
        self.write(f'{"widevine":<10} {widevine}')
        if sys.platform != 'darwin':
            return

        model_library: str = 'from Google Chrome' if parts.has_model_library else 'missing'
        self.write(f'{"ai library":<10} {model_library}')

    async def _add_abs_google_parts(
        self,
        installation: AbsInstallation,
        build: AbsBuild,
        chrome_path: str | None,
    ):
        """
        Copy the parts of Google Chrome that a build misses.
        """
        app_path: Path = installation.determine_app_path(build.path)
        if not chrome_path:
            return

        parts: GoogleParts = installation.determine_google_parts(app_path)
        has_library: bool = parts.has_model_library or sys.platform != 'darwin'
        if parts.widevine_version and has_library:
            return

        await asyncio.to_thread(
            installation.add_google_parts,
            app_path=app_path,
            chrome_path=chrome_path,
        )

    async def _run_abs_install(
        self,
        installation: AbsInstallation,
        archive_path: Path | None,
        chrome_path: str | None,
    ) -> AbsBuild:
        """
        Install abs from an archive or the newest release, or complete the newest build.
        """
        if archive_path:
            version: str = installation.determine_archive_version(archive_path)

            return await asyncio.to_thread(
                installation.install_archive,
                archive_path=archive_path,
                version=version,
                chrome_path=chrome_path,
            )

        release: AbsRelease | None = await installation.fetch_latest_release()
        if not release:
            raise AbsInstallError('GitHub has no build of ABS for this computer yet')

        build: AbsBuild | None = installation.find_newest_build()
        if not build or installation.is_newer(release):
            return await installation.install_release(release=release, chrome_path=chrome_path)

        await self._add_abs_google_parts(
            installation=installation,
            build=build,
            chrome_path=chrome_path,
        )

        return build

    async def _install_abs(self, archive_path: Path | None):
        """
        Install abs with its progress and write the build.
        """
        installation: AbsInstallation = AbsInstallation(
            own_path=self.manager.store.settings.abs_path,
        )
        self._write_app_control(installation)
        chrome_path: str | None = ChromeSetup(self.manager.store.settings).find_chrome_path()
        progress_task: asyncio.Task = asyncio.create_task(
            self._write_progress(installation.progress),
        )
        try:
            build: AbsBuild = await self._run_abs_install(
                installation=installation,
                archive_path=archive_path,
                chrome_path=chrome_path,
            )

        finally:
            progress_task.cancel()

        self._write_abs_build(installation=installation, build=build)

    async def _show_abs(self):
        """
        Write which abs runs, the downloaded build and the newest release.
        """
        installation: AbsInstallation = AbsInstallation()
        abs_path: str | None = ChromeSetup(self.manager.store.settings).find_abs_path()
        self.write(f'{"in use":<10} {abs_path or "none: run antidetect abs install"}')
        self._write_app_control(installation)
        build: AbsBuild | None = installation.find_newest_build()
        if build:
            self._write_abs_build(installation=installation, build=build)
        try:
            release: AbsRelease | None = await installation.fetch_latest_release()

        except AbsInstallError as error:
            self.write(f'{"newest":<10} unknown: {error}')
            return

        if not release:
            self.write(f'{"newest":<10} GitHub has no build of ABS for this computer yet')
            return

        state: str = 'downloaded'
        if installation.is_newer(release):
            state = 'run antidetect abs install'
        self.write(f'{"newest":<10} {release.version}, {state}')

    def _show_tunnel(self):
        """
        Write if the program for the links of VPN servers is there.
        """
        engine: TunnelEngine = TunnelEngine()
        self.write(engine.problem or f'Mihomo {ENGINE_VERSION}  {engine.path}')

    async def _install_tunnel(self):
        """
        Download the program for the links of VPN servers with its progress.
        """
        engine: TunnelEngine = TunnelEngine()
        progress_task: asyncio.Task = asyncio.create_task(
            self._write_progress(engine.progress),
        )
        try:
            await engine.install()

        finally:
            progress_task.cancel()

        self._show_tunnel()

    async def _fetch_abs(self, version: str | None):
        """
        Download abs for scripts and write the path of its program.
        """
        if version and not AbsInstallation.parse_version(version):
            raise AbsInstallError(ABS_VERSION_HINT.format(version=version))

        build: AbsBuild = await AbsFetcher(
            settings=Settings(),
            version=version,
        ).get_build()
        self.write(str(build.binary_path))

    async def _run_doctor(self, arguments: argparse.Namespace):
        """
        Check abs and the way of an AI agent to the profiles, end with 1 when something has failed.
        """
        platform: FingerprintPlatform | None = None
        if arguments.os:
            platform = FingerprintPlatform(arguments.os)
        connector: AgentConnector | None = None
        data_path: Path = arguments.data or Store.determine_data_path()
        if (data_path / VERSION_FILE).exists():
            self._open_data(arguments.data)
            connector = AgentConnector(
                store=self.manager.store,
                port=arguments.port,
                token=arguments.token,
            )
        doctor: Doctor = Doctor(
            proxy=arguments.proxy,
            fingerprint_platform=platform,
            connector=connector,
            settings=Settings(),
        )
        facts: list[HealthFact] = await doctor.examine()
        if arguments.json:
            raw_facts: list[dict[str, str]] = [
                fact.model_dump(mode='json')
                for fact in facts
            ]
            self.write(json.dumps(raw_facts, indent=2))
        else:
            for fact in facts:
                self.write(fact.line)
        if not doctor.is_healthy:
            self.flush_output()
            raise SystemExit(1)

    def _make_shortcuts(self, arguments: argparse.Namespace):
        """
        Create or delete the shortcuts of the app and write their paths.
        """
        installation: Installation = Installation()
        if arguments.remove:
            paths: list[Path] = installation.remove_shortcuts()
        else:
            paths = installation.create_shortcuts()
        for path in paths:
            self.write(str(path))

    def _write_install_ways(
        self,
        connector: AgentConnector,
        bundle_path: Path | None,
    ):
        """
        Write the extension for Claude Desktop, or print the settings and links for programs.
        """
        if bundle_path:
            links: InstallLinks = connector.generate_links(
                InstallKind.CLAUDE_DESKTOP,
            )
            bundle_path.write_bytes(links.generate_bundle())
            self.write(f'{bundle_path}: open it with Claude Desktop')
            return

        self.write(connector.generate_example())
        cursor_link: str | None = (
            connector.generate_links(AgentKind.CURSOR).generate_cursor_link()
        )
        if cursor_link:
            self.write(f'\nCursor: {cursor_link}')
        vscode_link: str = (
            connector.generate_links(InstallKind.VSCODE).generate_vscode_link()
        )
        self.write(f'\nVS Code: {vscode_link}')

    def _connect_agents(self, arguments: argparse.Namespace):
        """
        Add the app to the programs with an AI agent or take it out of them.
        """
        is_connect: bool = arguments.command == 'connect'
        connector: AgentConnector = AgentConnector(
            store=self.manager.store,
            port=arguments.port,
            token=arguments.token,
        )
        if arguments.show or arguments.mcpb:
            self._write_install_ways(
                connector=connector,
                bundle_path=arguments.mcpb,
            )
            return

        kinds: list[AgentKind] = arguments.agents or [
            state.kind
            for state in connector.list_states()
            if state.is_found
        ]
        if not kinds:
            raise ConnectError(NO_AGENTS_TEXT)

        problems: list[str] = []
        for kind in kinds:
            title: str = PLACE_BY_AGENT[kind].title
            try:
                if is_connect:
                    connector.connect(kind)
                    self.write(f'{title} can use your profiles. Start it again, then ask it.')
                else:
                    connector.disconnect(kind)
                    self.write(f'{title} has no access any more')

            except ConnectError as error:
                problems.append(str(error))
        if problems:
            raise ConnectError('\n'.join(problems))

    async def _serve_agent(self, arguments: argparse.Namespace):
        """
        Give the tools of the running app to the agent that has started this process.
        """
        store: Store = self.manager.store
        connector: AgentConnector = AgentConnector(
            store=store,
            port=arguments.port,
            token=arguments.token,
        )
        tools: AgentTools = AgentTools(
            generate_client=partial(
                AppClient,
                address=f'http://127.0.0.1:{connector.port}',
                token=arguments.token or '',
                agent_key=arguments.agent,
                agent_folder=str(Path.cwd()),
            ),
            start_command=connector.generate_start_command(),
        )
        try:
            connector.refresh_skills()

        except OSError as error:
            logger.warning('The skill of an agent is not written', error=str(error))
        await StdioTransport(McpServer(tools)).run()

    def _run_gui(self, arguments: argparse.Namespace):
        """
        Open the GUI.
        """
        if arguments.host not in LOCAL_HOSTS and not arguments.token:
            # 'docker run -p 127.0.0.1:8188:8188' needs 0.0.0.0 inside the container.
            if not self.is_in_container():
                self.write_error(OPEN_HOST_HINT.format(host=arguments.host))
                raise SystemExit(1)

            logger.warning('No token: publish the port on 127.0.0.1 only')
        # Workaround: NiceGUI imports for about a second, other commands skip it.
        from antidetect.gui.app import GuiServer

        logger.add(
            self.manager.store.data_path / LOGS_DIR / GUI_LOG_FILE,
            level='INFO',
            format='{time:YYYY-MM-DD HH:mm:ss} {level:<7} {message} {extra}',
            rotation='5 MB',
            retention=3,
            # Tracebacks of loguru print the values of variables, proxy passwords too.
            diagnose=False,
        )
        GuiServer(self.manager).run(
            host=arguments.host,
            port=arguments.port,
            native=arguments.native,
            show=not arguments.no_show,
            token=arguments.token,
        )

    def _prepare_server_browser(self):
        """
        Download abs when this computer has none, refuse to serve without it.
        """
        settings: Settings = self.manager.store.settings
        problem: str | None = ChromeSetup(settings).check_browser(
            BrowserKind.ABS,
        )
        if problem == ABS_MISSING_HINT:
            asyncio.run(AbsFetcher(settings).get_build())
        elif problem:
            raise BrowserUnavailableError(problem)

    def _run_server(self, arguments: argparse.Namespace):
        """
        Serve browsers to scripts until stopped.
        """
        # Workaround: FastAPI imports for half a second, other commands skip it.
        from antidetect.server.app import BrowserServer

        token: str | None = arguments.token
        address: str = f'http://127.0.0.1:{arguments.port}?os=windows'
        if token:
            address = f'{address}&token=<your token>'
        elif arguments.host not in LOCAL_HOSTS:
            token = secrets.token_urlsafe(16)
            address = f'{address}&token={token}'
        self.manager.hides_files = arguments.host not in LOCAL_HOSTS
        self._prepare_server_browser()
        try:
            listener: socket.socket = socket.create_server(
                (arguments.host, arguments.port),
                family=socket.AF_INET6 if ':' in arguments.host else socket.AF_INET,
            )

        except OSError as error:
            raise OSError(
                f'Port {arguments.port} is not free, choose another --port: {error.strerror}',
            ) from error

        self.write(f'Browser server on {arguments.host}:{arguments.port}')
        self.write(f"In a script: playwright.chromium.connect_over_cdp('{address}')")
        self.flush_output()
        BrowserServer(
            manager=self.manager,
            token=token,
            limit=arguments.max_sessions,
            idle_timeout_s=arguments.idle_timeout,
            time_limit_s=arguments.max_minutes and arguments.max_minutes * 60,
        ).run(listener)

    def _run_command(self, arguments: argparse.Namespace):
        """
        Run the command of the parsed arguments.
        """
        if arguments.command in (None, 'gui'):
            self._run_gui(arguments)
        elif arguments.command == 'list':
            self._list_profiles()
        elif arguments.command == 'create':
            self._create_profile(arguments)
        elif arguments.command == 'start':
            asyncio.run(self._start_profile(arguments))
        elif arguments.command == 'reset':
            asyncio.run(self._reset_profiles(arguments))
        elif arguments.command == 'delete':
            asyncio.run(self._delete_profile(arguments))
        elif arguments.command == 'trash':
            asyncio.run(self._run_trash(arguments))
        elif arguments.command == 'cookies' and arguments.action == 'export':
            asyncio.run(self._export_cookies(arguments))
        elif arguments.command == 'cookies':
            asyncio.run(self._import_cookies(arguments))
        elif arguments.command == 'profiles' and arguments.action == 'export':
            asyncio.run(self._export_profiles(arguments))
        elif arguments.command == 'profiles':
            asyncio.run(self._import_profiles(arguments))
        elif arguments.command == 'logins' and arguments.action == 'export':
            self._export_logins(arguments.file)
        elif arguments.command == 'logins':
            self._import_logins(path=arguments.file, site=arguments.site)
        elif arguments.command == 'browsing-history':
            asyncio.run(self._import_history(arguments))
        elif arguments.command == 'import':
            asyncio.run(self._move_profiles(arguments))
        elif arguments.command == 'table' and arguments.action == 'import':
            asyncio.run(self._import_table(arguments))
        elif arguments.command == 'table':
            self._export_table(arguments.file)
        elif arguments.command == 'warm-up':
            asyncio.run(self._warm_up(arguments))
        elif arguments.command == 'proxies':
            asyncio.run(self._run_proxies(arguments))
        elif arguments.command == 'sticky':
            asyncio.run(self._run_sticky(arguments))
        elif arguments.command == 'browsers':
            if arguments.install:
                asyncio.run(self.manager.install_chromium())
            self._list_browsers()
        elif arguments.command == 'abs' and arguments.action == 'install':
            asyncio.run(self._install_abs(arguments.archive))
        elif arguments.command == 'abs':
            asyncio.run(self._show_abs())
        elif arguments.command == 'tunnel' and arguments.action == 'install':
            asyncio.run(self._install_tunnel())
        elif arguments.command == 'tunnel':
            self._show_tunnel()
        elif arguments.command == 'fetch':
            asyncio.run(self._fetch_abs(arguments.version))
        elif arguments.command == 'serve':
            self._run_server(arguments)
        elif arguments.command == 'doctor':
            asyncio.run(self._run_doctor(arguments))
        elif arguments.command == 'shortcut':
            self._make_shortcuts(arguments)
        elif arguments.command in ('connect', 'disconnect'):
            self._connect_agents(arguments)
        elif arguments.command == 'mcp':
            asyncio.run(self._serve_agent(arguments))

    def _open_data(self, data_path: Path | None):
        """
        Load the data folder with its profiles.
        """
        try:
            self.manager = ProfileManager(data_path)

        except OSError as error:
            error_text: str = str(error)
            if isinstance(error, PermissionError):
                error_text = CLOSED_DATA_TEXT.format(error=error)
            self.write_error(error_text)
            raise SystemExit(1) from error

        for profile in self.manager.converted_profiles:
            self.write_note(f'Converted 1.x profile {profile.name}')

    def run(self, argv: list[str] | None = None):
        """
        Parse the arguments and run the command.
        """
        # A start without a console (a shortcut on Windows) has 'sys.stdout = None', and uvicorn
        # calls 'sys.stdout.isatty()'.
        if sys.stdout is None:
            sys.stdout = open(os.devnull, 'w', encoding='utf-8')  # noqa: SIM115
        if sys.stderr is None:
            sys.stderr = open(os.devnull, 'w', encoding='utf-8')  # noqa: SIM115
        for output in (sys.stdout, sys.stderr):
            # Windows writes a file and a pipe in cp1252, which has no letters for the name 'Анна'.
            if isinstance(output, io.TextIOWrapper):
                output.reconfigure(errors='backslashreplace')
        if getattr(sys, 'frozen', False):
            self.prepare_frozen_env()
        logger.remove()
        logger.add(
            sys.stderr,
            level='INFO',
            format='{time:HH:mm:ss} {level:<7} {message} {extra}',
            diagnose=False,
        )
        logger.enable('antidetect')
        arguments: argparse.Namespace = self._generate_parser().parse_args(argv)
        if arguments.command not in COMMANDS_WITHOUT_DATA:
            self._open_data(arguments.data)
        try:
            self._run_command(arguments)
            self.flush_output()

        except (
            ProfileNotFoundError,
            ProfileAlreadyRunningError,
            DuplicateNameError,
            IdentityConflictError,
            ProfileNameError,
            ProxyFormatError,
            ShortcutError,
            StickySessionError,
            StickyTemplateError,
            AbsInstallError,
            EngineInstallError,
            SubscriptionError,
            CellFileError,
            ConnectError,
            SourceError,
            CookieFormatError,
            DamagedProfileError,
            NotInTrashError,
            UnreadableCookiesError,
            VisitFormatError,
            *TRANSFER_ERRORS,
            *LAUNCH_ERRORS,
        ) as error:
            self.write_error(str(error))
            raise SystemExit(1) from error

        except (asyncio.CancelledError, KeyboardInterrupt):
            raise SystemExit(130) from None
