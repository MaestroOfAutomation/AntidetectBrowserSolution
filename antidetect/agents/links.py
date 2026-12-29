import base64
import io
import json
import shlex
import subprocess
import sys
import zipfile
from pathlib import Path
from urllib.parse import quote, urlencode

from pydantic import JsonValue

from antidetect import __version__
from antidetect.agents.constants import (
    BUNDLE_SCHEMA_VERSION,
    SERVER_ABOUT_TEXT,
    SERVER_NAME,
    TOKEN_INPUT_ID,
    TOKEN_TEXT,
    TOOL_CARDS,
)
from antidetect.constants import APP_TITLE, TOKEN_ENV
from antidetect.gui.constants import REPOSITORY_URL

Config = dict[str, JsonValue]


class InstallLinks:
    """
    Links and a file that add the app to a program, which asks its person before it does so.
    """

    def __init__(self, entry: Config):
        self.command: list[str] = [entry['command'], *entry['args']]
        self.has_token: bool = 'env' in entry
        self.icon_path: Path = Path(__file__).parents[1] / 'icons' / 'antidetect.png'

    def generate_cursor_link(self) -> str | None:
        """
        Generate the link for Cursor, None for an app with a token.
        """
        if self.has_token:
            # Trap: Cursor does not ask for a token, and a link with one stays in a chat.
            return None

        config: str = json.dumps({'command': self.command[0], 'args': self.command[1:]})
        query: str = urlencode({
            'name': SERVER_NAME,
            'config': base64.b64encode(config.encode()).decode(),
        })

        return f'cursor://anysphere.cursor-deeplink/mcp/install?{query}'

    def generate_vscode_link(self) -> str:
        """
        Generate the link for VS Code.
        """
        config: Config = {
            'name': SERVER_NAME,
            'type': 'stdio',
            'command': self.command[0],
            'args': self.command[1:],
        }
        if self.has_token:
            config['env'] = {TOKEN_ENV: f'${{input:{TOKEN_INPUT_ID}}}'}
            config['inputs'] = [{
                'type': 'promptString',
                'id': TOKEN_INPUT_ID,
                'description': TOKEN_TEXT,
                'password': True,
            }]

        return f'vscode:mcp/install?{quote(json.dumps(config), safe="")}'

    def _generate_starter(self) -> tuple[str, str]:
        """
        Generate the name and the text of the program inside the extension.
        """
        if sys.platform == 'win32':
            return f'server/{SERVER_NAME}.cmd', f'@{subprocess.list2cmdline(self.command)}\r\n'

        return f'server/{SERVER_NAME}', f'#!/bin/sh\nexec {shlex.join(self.command)}\n'

    def _generate_manifest(self, entry_point: str) -> Config:
        """
        Generate the description of the extension.
        """
        manifest: Config = {
            'manifest_version': BUNDLE_SCHEMA_VERSION,
            'name': SERVER_NAME,
            'display_name': APP_TITLE,
            'version': __version__,
            'description': SERVER_ABOUT_TEXT,
            'author': {'name': APP_TITLE, 'url': REPOSITORY_URL},
            'homepage': REPOSITORY_URL,
            'icon': 'icon.png',
            'server': {
                'type': 'binary',
                'entry_point': entry_point,
                'mcp_config': {'command': self.command[0], 'args': self.command[1:]},
            },
            'tools': [
                {'name': card.name, 'description': card.description}
                for card in TOOL_CARDS
            ],
            'compatibility': {'platforms': [sys.platform]},
        }
        if self.has_token:
            manifest['server']['mcp_config']['env'] = {TOKEN_ENV: '${user_config.token}'}
            manifest['user_config'] = {
                'token': {
                    'type': 'string',
                    'title': 'Token',
                    'description': TOKEN_TEXT,
                    'required': True,
                    'sensitive': True,
                },
            }

        return manifest

    def generate_bundle(self) -> bytes:
        """
        Generate the extension for Claude Desktop, a .mcpb file for this computer only.
        """
        entry_point, starter = self._generate_starter()
        # Trap: a bundle fails without its entry point: 'Binary entry point is not executable'.
        starter_info: zipfile.ZipInfo = zipfile.ZipInfo(entry_point)
        starter_info.external_attr = 0o100755 << 16
        content: io.BytesIO = io.BytesIO()
        with zipfile.ZipFile(content, mode='w', compression=zipfile.ZIP_DEFLATED) as bundle:
            bundle.writestr(
                'manifest.json',
                json.dumps(
                    self._generate_manifest(entry_point),
                    ensure_ascii=False,
                    indent=2,
                ),
            )
            bundle.writestr(starter_info, starter)
            bundle.write(self.icon_path, arcname='icon.png')

        return content.getvalue()
