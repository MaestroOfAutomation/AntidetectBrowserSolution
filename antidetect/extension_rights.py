import re

from antidetect.constants import (
    EVERY_PAGE_PATTERN,
    EXTENSION_EVERY_PAGE_RIGHT,
    EXTENSION_RIGHT_BY_PERMISSION,
)
from antidetect.structures import Extension


class ExtensionRights:
    """
    Permissions of an extension that matter to a person.
    """

    @staticmethod
    def is_everywhere(pages: tuple[str, ...]) -> bool:
        """
        Check if the pages of an extension are all pages.
        """
        return any(re.fullmatch(EVERY_PAGE_PATTERN, page) for page in pages)

    def list_new(self, old: Extension, new: Extension) -> list[str]:
        """
        Return what a new version may do and the old one may not: ['proxy', 'https://*/*'].
        """
        permissions: list[str] = [
            permission
            for permission in new.permissions
            if permission in EXTENSION_RIGHT_BY_PERMISSION
            and permission not in old.permissions
        ]
        pages: list[str] = []
        if not self.is_everywhere(old.pages):
            pages = [page for page in new.pages if page not in old.pages]

        return permissions + pages

    def list_texts(self, permissions: tuple[str, ...]) -> list[str]:
        """
        Return what the permissions let an extension do: ('proxy',) -> ['changes the proxy'].
        """
        texts: list[str] = []
        if self.is_everywhere(permissions):
            texts.append(EXTENSION_EVERY_PAGE_RIGHT)
        texts += [
            text
            for permission, text in EXTENSION_RIGHT_BY_PERMISSION.items()
            if permission in permissions
        ]

        return list(dict.fromkeys(texts))
