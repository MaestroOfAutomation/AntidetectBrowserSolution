import asyncio
import json
from functools import partial
from pathlib import Path
from urllib.parse import SplitResult, urlsplit

from loguru import logger
from patchright.async_api import (
    BrowserContext,
    Error as PlaywrightError,
    Page,
)

from antidetect.constants import (
    INSTALL_PAGE_FILE_SUFFIXES,
    INSTALL_PAGE_PREFIXES,
    INSTALL_PAGES_FILE,
    MANIFEST_FILE,
)
from antidetect.extension_files import (
    ExtensionFormatError,
    ExtensionManifest,
    ExtensionReader,
)
from antidetect.store import Store
from antidetect.structures import Extension, InstallPages


class InstallPageGuard:
    """
    Closes the page 'Thank you for installing' when an extension opens it again.

    A browser forgets the extensions of its switch and of DevTools when it quits: each start is an
    installation for them, and runtime.onInstalled comes with the reason 'install'. abs from 160 on
    installs them once, in a profile of an older browser at its first start.
    """

    def __init__(
        self,
        context: BrowserContext,
        user_data_dir: Path,
        extension_paths: list[str],
        is_last_time: bool,
    ):
        self.context: BrowserContext = context
        self.path: Path = user_data_dir / INSTALL_PAGES_FILE
        self.extension_paths: list[str] = extension_paths
        self.is_last_time: bool = is_last_time
        self.pages_by_id: dict[str, InstallPages] = {}
        self.new_extensions: list[Extension] = []
        self.closed_urls: set[str] = set()
        self.watch_s: float = 20.0
        self.tasks: set[asyncio.Task[None]] = set()

    @staticmethod
    def _cut_address(url: str) -> str:
        """
        Cut an address to its page: 'https://a.example/hi?id=1#top' -> 'https://a.example/hi'.
        """
        return url.partition('#')[0].partition('?')[0]

    @staticmethod
    def _extract_site(url: str) -> str:
        """
        Extract the site of an address: 'https://welcome.shop.co.uk/hi' -> 'shop.co.uk'.
        """
        address: SplitResult = urlsplit(url)
        labels: list[str] = (address.hostname or '').split('.')
        size: int = 2
        if len(labels) > 2 and len(labels[-2]) <= 3:
            size = 3

        return '.'.join(labels[-size:])

    def _read_pages(self) -> dict[str, InstallPages]:
        """
        Read the pages of the extensions that this browser folder knows.
        """
        try:
            return {
                extension_id: InstallPages.model_validate(pages)
                for extension_id, pages in json.loads(
                    self.path.read_text(encoding='utf-8'),
                ).items()
            }

        except (OSError, AttributeError, ValueError):
            return {}

    def _save_pages(self):
        """
        Save the pages of the extensions that this browser folder knows.
        """
        Store.write_atomic(
            path=self.path,
            text=json.dumps(
                {
                    extension_id: pages.model_dump()
                    for extension_id, pages in self.pages_by_id.items()
                },
                indent=2,
            ),
        )

    def _list_new_extensions(self) -> list[Extension]:
        """
        Return the extensions whose version this browser folder has not seen yet.
        """
        new_extensions: list[Extension] = []
        for path in map(Path, self.extension_paths):
            try:
                extension: Extension = ExtensionManifest(
                    partial(ExtensionReader.read_file, path),
                ).generate_extension(path=path, is_shared=False)

            except (ExtensionFormatError, OSError):
                # The start warns about it: 'The extension wallet did not load, fix its folder…'.
                continue

            known: InstallPages | None = self.pages_by_id.get(
                extension.extension_id,
            )
            if not known or known.version != extension.version:
                new_extensions.append(extension)

        return new_extensions

    def _load(self):
        """
        Read what the browser folder knows about its extensions.
        """
        self.pages_by_id = self._read_pages()
        self.new_extensions = self._list_new_extensions()

    @staticmethod
    def _has_site(extension: Extension, site: str) -> bool:
        """
        Check if an extension names a site in its files.
        """
        name: bytes = site.encode()
        # Trap: "update_url" in the manifest of each extension of the store is of google.com.
        is_known: bool = any(
            name in path.read_bytes()
            for path in extension.path.rglob('*')
            if path.suffix in INSTALL_PAGE_FILE_SUFFIXES
            and path.name != MANIFEST_FILE
            and path.is_file()
        )

        return is_known

    def _find_owner(self, url: str) -> Extension | None:
        """
        Find the new extension that has opened a page.
        """
        site: str = self._extract_site(url)
        for extension in self.new_extensions:
            if site == extension.extension_id:
                return extension

            if url.startswith('http') and self._has_site(extension=extension, site=site):
                return extension

        return None

    def _remember_versions(self):
        """
        Remember that the new extensions have opened all of their pages.
        """
        for extension in self.new_extensions:
            urls: list[str] = []
            if extension.extension_id in self.pages_by_id:
                urls = self.pages_by_id[extension.extension_id].urls
            self.pages_by_id[extension.extension_id] = InstallPages(
                version=extension.version,
                urls=urls,
            )
        self._save_pages()

    def _remember_page(self, extension: Extension, url: str):
        """
        Remember a page that a new extension has opened.
        """
        pages: InstallPages = self.pages_by_id.setdefault(
            extension.extension_id,
            InstallPages(version=extension.version),
        )
        pages.version = extension.version
        if url not in pages.urls:
            pages.urls.append(url)
        self._save_pages()

    @staticmethod
    async def _is_from_page(page: Page, url: str) -> bool:
        """
        Check if a link of a site has opened a page, not an extension.
        """
        # Trap: a tab of Ctrl and a click has no opener either, only its page knows the site:
        # document.referrer is 'https://shop.example/', and '' for chrome.tabs.create().
        return url.startswith('http') and bool(
            await page.evaluate('document.referrer'),
        )

    async def _check_page(self, page: Page):
        """
        Close a page that an extension has shown at an earlier start, remember a new one.
        """
        url: str = self._cut_address(page.url)
        # A tab of a person or a script starts as chrome://newtab/ or about:blank.
        if not url.startswith(INSTALL_PAGE_PREFIXES) or await page.opener():
            return

        is_known: bool = any(
            url in pages.urls
            for pages in self.pages_by_id.values()
        )
        if is_known:
            is_again: bool = url in self.closed_urls
            if is_again or await self._is_from_page(page=page, url=url):
                return

            self.closed_urls.add(url)
            # Chrome on Windows and Linux quits with its last tab.
            if len(self.context.pages) > 1:
                await page.close()
            return

        owner: Extension | None = await asyncio.to_thread(self._find_owner, url)
        if owner and not await self._is_from_page(page=page, url=url):
            self._remember_page(extension=owner, url=url)

    async def _handle_page(self, page: Page):
        """
        Check a page that has just opened.
        """
        try:
            await self._check_page(page)

        except (OSError, PlaywrightError) as error:
            logger.debug('Page of an extension not checked', error=str(error))

    def _receive(self, page: Page):
        """
        Start the check of a page.
        """
        task: asyncio.Task[None] = asyncio.create_task(self._handle_page(page))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _watch(self):
        """
        Check the pages of the first seconds.
        """
        await asyncio.to_thread(self._load)
        self.context.on('page', self._receive)
        for page in self.context.pages:
            self._receive(page)
        # An extension calls chrome.tabs.create() 0.3 s after the start of Chrome, later when the
        # computer is busy.
        await asyncio.sleep(self.watch_s)
        self.context.remove_listener('page', self._receive)
        if self.is_last_time:
            self.path.unlink(missing_ok=True)
            return

        if self.new_extensions:
            self._remember_versions()

    def _cancel(self, _: BrowserContext):
        """
        Stop the checks of a browser that is gone.
        """
        for task in self.tasks:
            task.cancel()

    def attach(self):
        """
        Watch the pages of a browser that has just started with extensions.
        """
        if not self.extension_paths:
            return

        if self.is_last_time and not self.path.exists():
            return

        self.context.on('close', self._cancel)
        watch: asyncio.Task[None] = asyncio.create_task(self._watch())
        self.tasks.add(watch)
        watch.add_done_callback(self.tasks.discard)
