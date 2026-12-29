import importlib.util
import json
import os
import platform
import plistlib
import shlex
import shutil
import subprocess
import sys
import time
import tomllib
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path

import aiohttp
from loguru import logger

from antidetect import __version__
from antidetect.abs_install import AbsInstallation
from antidetect.constants import (
    APP_BUNDLE_ID,
    APP_DESCRIPTION,
    APP_TITLE,
    ARM_PYTHON,
    DESKTOP_ENTRY_FILE,
    DOCKER_MARKER_PATH,
    GUI_SCRIPT,
    ICONS_PATH,
    INSTALL_KIND_BY_MARKER_FILE,
    MOVE_TO_ARM_SCRIPT,
    PACKAGE_NAME,
    PAGE_ENV,
    PYPI_INDEX_TYPE,
    PYPI_INDEX_URL,
    RENAMED_APP_TITLE,
    REOPEN_ENV,
    ROOT_PATH,
    ROSETTA_PATH,
    UPDATE_COMMAND_BY_INSTALL_KIND,
    UPDATED_TO_ENV,
    UPDATER_PATH,
    UV_INSTALL_PATH,
    UV_RECEIPT_FILE,
)
from antidetect.device import HostDevice
from antidetect.structures import InstallKind, UpdatePlan
from antidetect.updater import CREATION_FLAGS, Updater


class ShortcutError(Exception):
    """
    Shortcut that this installation cannot have.
    """


class Installation:
    """
    Installation of the running app with its update command and shortcuts.
    """

    def __init__(self):
        self.kind: InstallKind = self.determine_kind()
        self.arm_package: str | None = None
        self.pinned_package: str | None = None
        self.program_paths: list[Path] = []
        self.timeout_s: float = 10.0
        self.update_process: subprocess.Popen | None = None
        self.clock_shift_s: float = 0.0
        if self.kind is InstallKind.UV_TOOL:
            self._read_receipt()

    @property
    def update_command(self) -> str:
        """
        Return the command that updates this installation.
        """
        if self.arm_package:
            return f'uv tool upgrade --python {ARM_PYTHON} {PACKAGE_NAME}'

        if self.pinned_package:
            return f'uv tool install --upgrade "{self.pinned_package}"'

        return UPDATE_COMMAND_BY_INSTALL_KIND[self.kind]

    @property
    def desktop_entry_path(self) -> Path:
        """
        Return the .desktop file of the app menu on Linux.
        """
        data_home: str = os.environ.get('XDG_DATA_HOME') or str(Path.home() / '.local/share')

        return Path(data_home) / 'applications' / DESKTOP_ENTRY_FILE

    @property
    def app_bundle_path(self) -> Path:
        """
        Return the app bundle in the Applications folder of the user on macOS.
        """
        bundle_path: Path = Path.home() / 'Applications' / f'{APP_TITLE}.app'
        renamed_path: Path = bundle_path.with_name(f'{RENAMED_APP_TITLE}.app')

        return renamed_path if renamed_path.exists() else bundle_path

    @staticmethod
    def determine_kind() -> InstallKind:
        """
        Return how the running app was installed.
        """
        if (ROOT_PATH / 'main.py').exists():
            return InstallKind.CHECKOUT

        if DOCKER_MARKER_PATH.exists():
            return InstallKind.DOCKER

        prefix_path: Path = Path(sys.prefix)
        for marker_file, kind in INSTALL_KIND_BY_MARKER_FILE.items():
            if (prefix_path / marker_file).exists():
                return kind

        # uvx runs a tool from the uv cache, sys.prefix '~/.cache/uv/archive-v0/<hash>'.
        if 'archive-v0' in prefix_path.parts:
            return InstallKind.UVX

        return InstallKind.PIP

    @staticmethod
    def _list_program_paths(receipt: dict) -> list[Path]:
        """
        Return the programs that uv replaces, those of the tool folder and their copies on PATH.
        """
        paths: list[Path] = [
            path
            for path in (Path(sys.prefix) / 'Scripts').glob('*.exe')
            if not path.name.startswith('python')
        ]
        # uv puts copies on PATH: 'C:\Users\user\.local\bin\antidetect.exe'.
        paths += [
            Path(entrypoint['install-path'])
            for entrypoint in receipt['tool'].get('entrypoints', [])
        ]

        return [path.resolve() for path in paths]

    def _read_receipt(self):
        """
        Find the package that a plain 'uv tool upgrade' does not update as it should.
        """
        is_native: bool = platform.machine() == AbsInstallation.determine_machine()
        receipt_path: Path = Path(sys.prefix) / UV_RECEIPT_FILE
        receipt: dict = tomllib.loads(receipt_path.read_text(encoding='utf-8'))
        if sys.platform == 'win32':
            self.program_paths = self._list_program_paths(receipt)
        for requirement in receipt['tool']['requirements']:
            if requirement['name'] != PACKAGE_NAME:
                continue

            extras: str = ','.join(requirement.get('extras', []))
            package: str = f'{PACKAGE_NAME}[{extras}]' if extras else PACKAGE_NAME
            # uv adds 'path' for a wheel and 'specifier' for a version. 'uv tool upgrade' leaves
            # 'antidetect==3.1.0' as it is, says 'Nothing to upgrade' and ends with 0.
            if requirement.get('specifier', '').startswith('=='):
                self.pinned_package = package
            elif not is_native and requirement.keys() <= {'name', 'extras'}:
                self.arm_package = package

    @staticmethod
    def _parse_version(version: str) -> tuple[int, ...] | None:
        """
        Parse '2.1.0' -> (2, 1, 0), None for a pre-release such as '2.2.0rc1'.
        """
        parts: list[str] = version.split('.')
        if not all(part.isdigit() for part in parts):
            return None

        return tuple(int(part) for part in parts)

    def is_newer(self, version: str) -> bool:
        """
        Check if a version from PyPI is newer than the running one.
        """
        latest: tuple[int, ...] | None = self._parse_version(version)
        current: tuple[int, ...] | None = self._parse_version(__version__)

        return latest is not None and current is not None and latest > current

    def _measure_clock(self, date_text: str):
        """
        Remember how far the clock of this computer is from the one of a server.
        """
        try:
            # 'Tue, 29 Dec 2026 03:39:12 GMT'
            server_at: datetime = parsedate_to_datetime(date_text)

        except ValueError:
            return

        self.clock_shift_s = time.time() - server_at.timestamp()

    async def fetch_latest_version(self) -> str:
        """
        Fetch the newest version that uv, pipx and pip can install now.
        """
        timeout: aiohttp.ClientTimeout = aiohttp.ClientTimeout(
            total=self.timeout_s,
        )
        async with (
            aiohttp.ClientSession(timeout=timeout) as session,
            session.get(PYPI_INDEX_URL, headers={'Accept': PYPI_INDEX_TYPE}) as response,
        ):
            response.raise_for_status()
            self._measure_clock(response.headers.get('Date', ''))
            payload: dict = await response.json()

        # 'antidetect-3.1.0-py3-none-any.whl' -> '3.1.0'
        versions: list[str] = [
            package_file['filename'].split('-')[1]
            for package_file in payload['files']
            if package_file['filename'].endswith('.whl') and not package_file['yanked']
        ]

        return max(filter(self._parse_version, versions), key=self._parse_version)

    @staticmethod
    def _find_program(name: str) -> str | None:
        """
        Return the path of a program on PATH or in the folder of the uv installer.
        """
        found: str | None = shutil.which(name)
        if found:
            return found

        file_name: str = f'{name}.exe' if sys.platform == 'win32' else name
        program_path: Path = UV_INSTALL_PATH / file_name

        return str(program_path) if program_path.exists() else None

    def determine_update_argv(self) -> list[str] | None:
        """
        Return the command that updates this installation, None when only the user can run it.
        """
        # Trap: 'uv tool install' can make the environment again, Windows does not delete the one
        # whose Python runs the updater.
        if self.pinned_package:
            return None

        if self.kind is InstallKind.UV_TOOL:
            uv_path: str | None = self._find_program('uv')
            if uv_path and self.arm_package:
                return [
                    '/bin/sh',
                    '-c',
                    MOVE_TO_ARM_SCRIPT,
                    'sh',
                    uv_path,
                    ARM_PYTHON,
                    self.arm_package,
                ]

            return [uv_path, 'tool', 'upgrade', PACKAGE_NAME] if uv_path else None

        if self.kind is InstallKind.PIPX:
            pipx_path: str | None = self._find_program('pipx')

            return [pipx_path, 'upgrade', PACKAGE_NAME] if pipx_path else None

        if self.kind is InstallKind.PIP and importlib.util.find_spec('pip'):
            return [sys.executable, '-m', 'pip', 'install', '-U', PACKAGE_NAME]

        return None

    def is_in_use(self) -> bool:
        """
        Check if another program on Windows runs the app, such as an AI agent with its MCP server.
        """
        # uv starts Python with the path of the program: 'python.exe …\antidetect-gui.exe'.
        own_paths: set[Path] = {Path(argument).resolve() for argument in sys.orig_argv[:2]}

        return any(
            Updater.is_in_use(path)
            for path in self.program_paths
            if path not in own_paths
        )

    def determine_start_argv(self, env: dict[str, str]) -> list[str]:
        """
        Return the command that starts the GUI again the way it runs now.
        """
        # macOS gives an app it starts its bundle id: '__CFBundleIdentifier=com.apple.Terminal'.
        is_bundle: bool = os.environ.get('__CFBundleIdentifier') == APP_BUNDLE_ID
        if sys.platform == 'darwin' and is_bundle and self.app_bundle_path.exists():
            env_options: list[str] = [
                option
                for name, value in env.items()
                for option in ('--env', f'{name}={value}')
            ]

            return ['open', '-n', *env_options, str(self.app_bundle_path)]

        return [sys.executable, *sys.orig_argv[1:]]

    def start_update(
        self,
        update_argv: list[str],
        version: str,
        log_path: Path,
        profile_ids: list[str],
        page_address: str,
    ):
        """
        Start the updater that waits for the app to quit, updates it and starts it again.
        """
        env: dict[str, str] = {UPDATED_TO_ENV: version, PAGE_ENV: page_address}
        if profile_ids:
            env[REOPEN_ENV] = ','.join(profile_ids)
        plan: UpdatePlan = UpdatePlan(
            update=update_argv,
            start=self.determine_start_argv(env),
            cwd=os.getcwd(),
            log_path=str(log_path),
            env=env,
            program_paths=[str(path) for path in self.program_paths],
        )
        # The updater reads its standard input to the end: the pipe closes when this process quits.
        self.update_process = subprocess.Popen(
            [sys.executable, '-I', str(UPDATER_PATH), json.dumps(plan)],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            creationflags=CREATION_FLAGS,
        )

    def determine_gui_script(self) -> Path:
        """
        Return the antidetect-gui script next to the running Python, the target of shortcuts.
        """
        if self.kind is InstallKind.UVX:
            raise ShortcutError(
                'uvx runs the app from its cache: '
                f'install it with uv tool install "{PACKAGE_NAME}[native]"',
            )

        script_name: str = f'{GUI_SCRIPT}.exe' if sys.platform == 'win32' else GUI_SCRIPT
        script_path: Path = Path(sys.executable).parent / script_name
        if not script_path.exists():
            raise ShortcutError(
                f'{script_name} is not next to {sys.executable}: '
                f'install the app with uv tool install "{PACKAGE_NAME}[native]"',
            )

        return script_path

    def determine_command(self) -> list[str]:
        """
        Return the command that runs the command line of this installation from any folder.
        """
        if self.kind is InstallKind.CHECKOUT:
            return [sys.executable, str(ROOT_PATH / 'main.py')]

        script_name: str = f'{PACKAGE_NAME}.exe' if sys.platform == 'win32' else PACKAGE_NAME
        script_path: Path = Path(sys.executable).parent / script_name
        if self.kind is InstallKind.UVX or not script_path.exists():
            raise ShortcutError(
                f'{sys.executable} has no {script_name} that stays: '
                f'install the app with uv tool install "{PACKAGE_NAME}[native]"',
            )

        return [str(script_path)]

    @staticmethod
    def _generate_desktop_entry(script_path: Path) -> str:
        """
        Generate the .desktop file that puts the app into the Linux app menu.
        """
        lines: list[str] = [
            '[Desktop Entry]',
            'Type=Application',
            f'Name={APP_TITLE}',
            f'Comment={APP_DESCRIPTION}',
            f'Exec="{script_path}"',
            f'Icon={ICONS_PATH / "antidetect.png"}',
            'Terminal=false',
            'Categories=Network;WebBrowser;',
            'StartupNotify=true',
        ]

        return '\n'.join(lines) + '\n'

    @staticmethod
    def _generate_info_plist() -> bytes:
        """
        Generate Info.plist of the macOS app bundle.
        """
        machines: list[str] = ['arm64', 'x86_64']
        if platform.machine() != 'arm64':
            # Trap: a Python of python.org has both halves, and uv on Rosetta gives it packages for
            # Intel: 'arm64' first would start the half that cannot load them.
            machines.reverse()

        return plistlib.dumps({
            'CFBundleDisplayName': APP_TITLE,
            'CFBundleExecutable': APP_TITLE,
            'CFBundleIconFile': 'antidetect.icns',
            'CFBundleIdentifier': APP_BUNDLE_ID,
            'CFBundleName': APP_TITLE,
            'CFBundlePackageType': 'APPL',
            'CFBundleShortVersionString': __version__,
            # Trap: without this list macOS 15 opens an app with a '#!/bin/sh' program on Rosetta.
            'LSArchitecturePriority': machines,
            'LSMinimumSystemVersion': '13.5',
            'NSHighResolutionCapable': True,
        })

    @staticmethod
    def _generate_app_launcher(script_path: Path) -> str:
        """
        Generate the program of the macOS app bundle.
        """
        # A process on Rosetta starts universal programs, such as Python of python.org and Google
        # Chrome, on Rosetta too, also through a native one. 'arch -arm64' ends that.
        native_start: str = '/usr/bin/arch -arm64 ' if platform.machine() == 'arm64' else ''

        return f'#!/bin/sh\nexec {native_start}{shlex.quote(str(script_path))} "$@"\n'

    @staticmethod
    def _generate_windows_script(script_path: Path | None) -> str:
        """
        Generate PowerShell that writes the Start menu and desktop shortcuts, or deletes them.
        """
        # PowerShell takes a single-quoted string as is: 'it''s' -> it's.
        lines: list[str] = [
            "$ErrorActionPreference = 'Stop'",
            # The default console code page prints a user name 'Иван' as '????'.
            '[Console]::OutputEncoding = [System.Text.Encoding]::UTF8',
            "$folders = @([Environment]::GetFolderPath('Programs'), "
            "[Environment]::GetFolderPath('Desktop'))",
            'foreach ($folder in $folders) {',
            # GetFolderPath gives '' for a folder that does not exist, such as a deleted Desktop.
            '    if (-not $folder) { continue }',
            f"    $path = Join-Path $folder '{APP_TITLE}.lnk'",
        ]
        if script_path is None:
            lines += [
                '    if (Test-Path -LiteralPath $path) {',
                '        Remove-Item -LiteralPath $path',
                '        Write-Output $path',
                '    }',
                '}',
            ]

            return '\n'.join(lines)

        target: str = str(script_path).replace("'", "''")
        icon: str = str(ICONS_PATH / 'antidetect.ico').replace("'", "''")
        lines += [
            '    $link = (New-Object -ComObject WScript.Shell).CreateShortcut($path)',
            f"    $link.TargetPath = '{target}'",
            f"    $link.IconLocation = '{icon}'",
            '    $link.WorkingDirectory = $HOME',
            f"    $link.Description = '{APP_DESCRIPTION}'",
            '    $link.Save()',
            '    Write-Output $path',
            '}',
        ]

        return '\n'.join(lines)

    @staticmethod
    def _run_powershell(script: str) -> list[Path]:
        """
        Run a PowerShell script and return the paths it writes, one per line.
        """
        try:
            completed: subprocess.CompletedProcess = subprocess.run(
                ['powershell', '-NoProfile', '-NonInteractive', '-Command', script],
                capture_output=True,
                encoding='utf-8',
                check=True,
            )

        except subprocess.CalledProcessError as error:
            raise ShortcutError(f'PowerShell failed: {error.stderr.strip()}') from error

        return [
            Path(line)
            for line in completed.stdout.splitlines()
            if line.strip()
        ]

    def _is_app_refused(self) -> bool:
        """
        Check if this Mac can refuse an app at the path of the app of 3.0.1.
        """
        # macOS 27 opens an app with a '#!/bin/sh' program natively, the one of 3.0.1 too.
        if (
            platform.machine() != 'arm64'
            or ROSETTA_PATH.exists()
            or HostDevice.determine_macos_version()[0] > 26
        ):
            return False

        info_path: Path = self.app_bundle_path / 'Contents' / 'Info.plist'

        return not info_path.exists() or b'LSArchitecturePriority' not in info_path.read_bytes()

    def _write_app_bundle(self, script_path: Path) -> Path:
        """
        Write the app bundle that starts the GUI script and return its path.
        """
        bundle_path: Path = self.app_bundle_path
        if self._is_app_refused():
            shutil.rmtree(bundle_path, ignore_errors=True)
            bundle_path = bundle_path.with_name(f'{RENAMED_APP_TITLE}.app')
        contents_path: Path = bundle_path / 'Contents'
        launcher_path: Path = contents_path / 'MacOS' / APP_TITLE
        resources_path: Path = contents_path / 'Resources'
        launcher_path.parent.mkdir(parents=True, exist_ok=True)
        resources_path.mkdir(parents=True, exist_ok=True)
        (contents_path / 'Info.plist').write_bytes(self._generate_info_plist())
        launcher_path.write_text(
            self._generate_app_launcher(script_path),
            encoding='utf-8',
        )
        launcher_path.chmod(0o755)
        shutil.copyfile(ICONS_PATH / 'antidetect.icns', resources_path / 'antidetect.icns')
        # macOS 15 reads 'Info.plist' of an app that it knows again only when the folder is newer.
        os.utime(bundle_path)

        return bundle_path

    def refresh_app_bundle(self):
        """
        Write the icon and the version of an update into the app bundle of this installation.
        """
        launcher_path: Path = self.app_bundle_path / 'Contents' / 'MacOS' / APP_TITLE
        if sys.platform != 'darwin' or not launcher_path.exists():
            return

        script_path: Path = Path(sys.executable).parent / GUI_SCRIPT
        try:
            if shlex.quote(str(script_path)) in launcher_path.read_text(encoding='utf-8'):
                self._write_app_bundle(script_path)

        except OSError as error:
            logger.warning('App bundle not updated', error=str(error))

    def create_shortcuts(self) -> list[Path]:
        """
        Add the app to the Start menu and the desktop, Applications or the app menu.
        """
        script_path: Path = self.determine_gui_script()
        if sys.platform == 'win32':
            script: str = self._generate_windows_script(script_path)

            return self._run_powershell(script)

        if sys.platform == 'darwin':
            return [self._write_app_bundle(script_path)]

        self.desktop_entry_path.parent.mkdir(parents=True, exist_ok=True)
        self.desktop_entry_path.write_text(
            self._generate_desktop_entry(script_path),
            encoding='utf-8',
        )

        return [self.desktop_entry_path]

    def remove_shortcuts(self) -> list[Path]:
        """
        Delete the shortcuts that create_shortcuts made and return their paths.
        """
        if sys.platform == 'win32':
            script: str = self._generate_windows_script(None)

            return self._run_powershell(script)

        if sys.platform == 'darwin':
            bundle_path: Path = self.app_bundle_path
            if not bundle_path.exists():
                return []

            shutil.rmtree(bundle_path)

            return [bundle_path]

        if not self.desktop_entry_path.exists():
            return []

        self.desktop_entry_path.unlink()

        return [self.desktop_entry_path]
