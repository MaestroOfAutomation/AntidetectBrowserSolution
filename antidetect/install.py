import os
import plistlib
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import aiohttp

from antidetect import __version__
from antidetect.constants import (
    APP_BUNDLE_ID,
    APP_DESCRIPTION,
    APP_TITLE,
    DESKTOP_ENTRY_FILE,
    DOCKER_MARKER_PATH,
    GUI_SCRIPT,
    ICONS_PATH,
    INSTALL_KIND_BY_MARKER_FILE,
    PACKAGE_NAME,
    PYPI_JSON_URL,
    ROOT_PATH,
    UPDATE_COMMAND_BY_INSTALL_KIND,
)
from antidetect.structures import InstallKind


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
        self.timeout_s: float = 10.0

    @property
    def update_command(self) -> str:
        """
        Return the command that updates this installation.
        """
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
        return Path.home() / 'Applications' / f'{APP_TITLE}.app'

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

    async def fetch_latest_version(self) -> str:
        """
        Fetch the newest version of the package on PyPI.
        """
        timeout: aiohttp.ClientTimeout = aiohttp.ClientTimeout(
            total=self.timeout_s,
        )
        async with (
            aiohttp.ClientSession(timeout=timeout) as session,
            session.get(PYPI_JSON_URL) as response,
        ):
            response.raise_for_status()
            payload: dict = await response.json()

        return payload['info']['version']

    def determine_gui_script(self) -> Path:
        """
        Return the antidetect-gui script next to the running Python, the target of shortcuts.
        """
        if self.kind is InstallKind.UVX:
            raise ShortcutError(
                f'uvx runs the app from its cache: install it with uv tool install {PACKAGE_NAME}',
            )

        script_name: str = f'{GUI_SCRIPT}.exe' if sys.platform == 'win32' else GUI_SCRIPT
        script_path: Path = Path(sys.executable).parent / script_name
        if not script_path.exists():
            raise ShortcutError(
                f'{script_name} is not next to {sys.executable}: '
                f'install the app with uv tool install {PACKAGE_NAME}',
            )

        return script_path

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
        return plistlib.dumps({
            'CFBundleDisplayName': APP_TITLE,
            'CFBundleExecutable': APP_TITLE,
            'CFBundleIconFile': 'antidetect.icns',
            'CFBundleIdentifier': APP_BUNDLE_ID,
            'CFBundleName': APP_TITLE,
            'CFBundlePackageType': 'APPL',
            'CFBundleShortVersionString': __version__,
            'LSMinimumSystemVersion': '13.5',
            'NSHighResolutionCapable': True,
        })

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

    def _write_app_bundle(self, script_path: Path) -> Path:
        """
        Write the app bundle that starts the GUI script and return its path.
        """
        contents_path: Path = self.app_bundle_path / 'Contents'
        launcher_path: Path = contents_path / 'MacOS' / APP_TITLE
        resources_path: Path = contents_path / 'Resources'
        launcher_path.parent.mkdir(parents=True, exist_ok=True)
        resources_path.mkdir(parents=True, exist_ok=True)
        (contents_path / 'Info.plist').write_bytes(self._generate_info_plist())
        launcher_path.write_text(
            f'#!/bin/sh\nexec {shlex.quote(str(script_path))} "$@"\n',
            encoding='utf-8',
        )
        launcher_path.chmod(0o755)
        shutil.copyfile(ICONS_PATH / 'antidetect.icns', resources_path / 'antidetect.icns')

        return self.app_bundle_path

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
            if not self.app_bundle_path.exists():
                return []

            shutil.rmtree(self.app_bundle_path)

            return [self.app_bundle_path]

        if not self.desktop_entry_path.exists():
            return []

        self.desktop_entry_path.unlink()

        return [self.desktop_entry_path]
