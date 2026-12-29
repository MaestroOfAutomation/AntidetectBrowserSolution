import base64
from pathlib import Path

from nicegui import ui

from antidetect.extension_rights import ExtensionRights
from antidetect.gui.constants import (
    EXTENSION_ICON_SIZE_LIMIT,
    EXTENSION_ICON_TYPE_BY_SUFFIX,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say
from antidetect.structures import Extension


class ExtensionFace:
    """
    Icon and rights of an extension as a person sees them.
    """

    @staticmethod
    def _read_icon(extension: Extension) -> str:
        """
        Read the icon of an extension into an address: 'icon.png' -> 'data:image/png…'.
        """
        path: Path = (extension.path / extension.icon).resolve()
        content_type: str | None = EXTENSION_ICON_TYPE_BY_SUFFIX.get(
            path.suffix.lower(),
        )
        # An archive can hold a link: 'icon.png -> /etc/passwd'.
        is_inside: bool = path.is_relative_to(extension.path.resolve())
        if not content_type or not is_inside:
            return ''

        try:
            if path.stat().st_size > EXTENSION_ICON_SIZE_LIMIT:
                return ''

            content: str = base64.b64encode(path.read_bytes()).decode()

        except OSError:
            return ''

        return f'data:{content_type};base64,{content}'

    @classmethod
    def add_icon(cls, extension: Extension | None):
        """
        Add the icon of an extension, a sign of extensions for one that has none.
        """
        source: str = ''
        if extension and extension.icon:
            source = cls._read_icon(extension)
        if not source:
            ui.icon('sym_o_extension').classes('extension-icon')
            return

        image: ui.element = ui.element('img').classes('extension-icon')
        image.props['src'] = source
        image.props['alt'] = ''

    @staticmethod
    def add_warning(text: str) -> ui.element:
        """
        Add a sentence with the sign of a warning.
        """
        with ui.element('div').classes('dialog-warning') as warning:
            ui.icon('sym_o_warning', size='18px').classes('warn')
            ui.label(text)

        return warning

    @staticmethod
    def _cut_page(page: str) -> str:
        """
        Cut a pattern of pages to its site: 'https://*.shop.example/*' -> 'shop.example'.
        """
        address: str = page.partition('://')[2]

        return address.removeprefix('*.').removesuffix('/*')

    @classmethod
    def list_rights(cls, permissions: tuple[str, ...]) -> list[str]:
        """
        Return what an extension may do: ('cookies', 'https://a.example/*') -> ['Reads and…'].
        """
        pages: dict[str, None] = dict.fromkeys(
            cls._cut_page(permission)
            for permission in permissions
            if '://' in permission
        )
        texts: list[str] = [
            say(text)
            for text in ExtensionRights().list_texts(permissions)
        ]
        if pages and not ExtensionRights.is_everywhere(permissions):
            texts.insert(
                0,
                say('Reads and changes {pages}', pages=Formatter.names([*pages])),
            )

        return texts

    @classmethod
    def describe_new_rights(cls, version: str, permissions: tuple[str, ...]) -> str:
        """
        Name what a new version may do: 'Version 2.0 asks for more: sees the open tabs.'.
        """
        rights: str = ' · '.join(
            Formatter.lower_start(text)
            for text in cls.list_rights(permissions)
        )

        return say(
            'Version {version} asks for more: {rights}.',
            version=version,
            rights=rights,
        )
