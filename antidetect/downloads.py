import asyncio
import contextlib
import shutil
from collections.abc import Callable
from pathlib import Path

from patchright.async_api import (
    Browser,
    BrowserContext,
    CDPSession,
    Error as PlaywrightError,
    Frame,
    Page,
)


class DownloadError(RuntimeError):
    """
    Reason why a file of a site is not here: 'the browser has stopped it'.
    """


class SiteDownload:
    """
    File that a site gives, the browser saves it as it does for a person.
    """

    def __init__(self, guid: str, frame_id: str, name: str):
        self.guid: str = guid
        self.frame_id: str = frame_id
        self.name: str = name
        self.path: Path | None = None
        self.size: int = 0
        self.over: asyncio.Event = asyncio.Event()
        self.settled: asyncio.Event = asyncio.Event()
        self.holding: asyncio.TimerHandle | None = None
        self.hold_s: float = 15.0

    @property
    def is_held(self) -> bool:
        """
        Check if the browser has the whole file and asks a person whether to keep it.
        """
        return self.settled.is_set() and not self.over.is_set()

    def follow(self, progress: dict[str, str | int]):
        """
        Take the news of the browser about the file.
        """
        self.size = int(progress['receivedBytes'])
        if progress['state'] == 'inProgress':
            is_whole: bool = 0 < int(progress['totalBytes']) <= self.size
            # Chrome on Windows tells nothing more about 'setup.dll' until a person keeps it, about
            # 'setup.exe' neither when Safe Browsing has a doubt.
            if is_whole and not self.holding:
                self.holding = asyncio.get_running_loop().call_later(
                    self.hold_s,
                    self.settled.set,
                )
            return

        if self.holding:
            self.holding.cancel()
        if progress['state'] == 'completed':
            self.path = Path(progress['filePath'])
        self.over.set()
        self.settled.set()

    def _copy(self, path: Path):
        """
        Copy the file and check that all of it is there.
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.path, path)
        size: int = path.stat().st_size
        if size < self.size:
            path.unlink()
            raise DownloadError(f'only {size} of its {self.size} bytes are on the disk')

    async def save_as(self, path: Path):
        """
        Copy the file to a place of the app once the browser has all of it.
        """
        await self.over.wait()
        if not self.path:
            raise DownloadError('the browser has stopped it')

        try:
            await asyncio.to_thread(self._copy, path)

        except OSError as error:
            raise DownloadError(error.strerror or str(error)) from error


class SiteDownloads:
    """
    Files that sites give to the tabs of a browser, the browser itself tells about them.
    """

    def __init__(self, context: BrowserContext):
        self.context: BrowserContext = context
        self.devtools: CDPSession | None = None
        self.download_by_guid: dict[str, SiteDownload] = {}
        self.parent_ids_by_target: dict[str, set[str]] = {}
        self.listeners: list[Callable[[SiteDownload], None]] = []
        self.max_targets: int = 1000
        self.answer_timeout_s: float = 5.0

    def _add_target(self, event: dict[str, dict]):
        """
        Remember which tab a new tab or a frame of another site belongs to.
        """
        target: dict[str, str | bool] = event['targetInfo']
        self.parent_ids_by_target[target['targetId']] = {
            target[name]
            for name in ('parentId', 'openerId', 'openerFrameId')
            if name in target
        }
        if len(self.parent_ids_by_target) > self.max_targets:
            oldest_id: str = next(iter(self.parent_ids_by_target))
            del self.parent_ids_by_target[oldest_id]

    def _begin(self, event: dict[str, str]):
        """
        Pass a file that a site has begun to give on to the listeners.
        """
        download: SiteDownload = SiteDownload(
            guid=event['guid'],
            frame_id=event['frameId'],
            name=event['suggestedFilename'],
        )
        self.download_by_guid[download.guid] = download
        for listener in list(self.listeners):
            listener(download)

    def _follow(self, event: dict[str, str | int]):
        """
        Pass the news about a file on to it.
        """
        download: SiteDownload | None = self.download_by_guid.get(event['guid'])
        if not download:
            return

        download.follow(event)
        if download.over.is_set():
            del self.download_by_guid[download.guid]

    async def attach(self):
        """
        Let the browser tell about its files, it goes on to save them where a person finds them.
        """
        if self.devtools:
            return

        browser: Browser = self.context.browser
        devtools: CDPSession = await browser.new_browser_cdp_session()
        devtools.on('Target.targetCreated', self._add_target)
        devtools.on('Browser.downloadWillBegin', self._begin)
        devtools.on('Browser.downloadProgress', self._follow)
        # Trap: Chrome has no events without a rule for the files of a context. A rule for the one
        # with the tabs turns 'Show in folder' off, and a script loses the folder it has set.
        spare: dict[str, str] = await devtools.send('Target.createBrowserContext')
        spare_id: str = spare['browserContextId']
        await devtools.send(
            'Browser.setDownloadBehavior',
            {
                'behavior': 'default',
                'browserContextId': spare_id,
                'eventsEnabled': True,
            },
        )
        await devtools.send(
            'Target.disposeBrowserContext',
            {'browserContextId': spare_id},
        )
        self.devtools = devtools

    async def listen(self, listener: Callable[[SiteDownload], None]):
        """
        Add somebody who gets every new file from now on.
        """
        self.listeners.append(listener)
        await self.attach()
        # A link with target=_blank gives its file to a new tab, which Chrome closes at once.
        await self.devtools.send(
            'Target.setDiscoverTargets',
            {
                'discover': True,
                'filter': [{'type': 'page'}, {'type': 'iframe'}],
            },
        )

    def leave(self, listener: Callable[[SiteDownload], None]):
        """
        Remove somebody who gets the new files.
        """
        self.listeners.remove(listener)

    def _list_places(self, frame_id: str) -> set[str]:
        """
        Return a frame with the frames around it and the tabs that have opened its tab.
        """
        places: set[str] = set()
        next_ids: set[str] = {frame_id}
        while next_ids:
            places |= next_ids
            next_ids = {
                parent_id
                for place in next_ids
                for parent_id in self.parent_ids_by_target.get(place, ())
            } - places

        return places

    async def _fetch(self, place: Page | Frame, method: str) -> dict:
        """
        Return the answer of a tab or a frame, nothing for one that is gone.
        """
        # A frame of the same site as its page has no session: 'This frame does not have a separate
        # CDP session, it is a part of the parent frame's session'.
        with contextlib.suppress(PlaywrightError):
            devtools: CDPSession = await self.context.new_cdp_session(place)
            answer: dict = await devtools.send(method)
            await devtools.detach()

            return answer

        return {}

    def _list_frames(self, tree: dict) -> set[str]:
        """
        Return the ids of a frame and the ones in it.
        """
        frame_ids: set[str] = {tree['frame']['id']}
        for child in tree.get('childFrames', []):
            frame_ids |= self._list_frames(child)

        return frame_ids

    async def _is_from(self, places: set[str], pages: list[Page]) -> bool:
        """
        Check if one of the places is in some tabs.
        """
        for page in pages:
            # Chrome answers this also for a tab that hangs, 'Page.getFrameTree' waits there.
            tab: dict = await self._fetch(page, 'Target.getTargetInfo')
            if tab and tab['targetInfo']['targetId'] in places:
                return True

        for page in pages:
            for frame in (page, *page.frames[1:]):
                part: dict = await self._fetch(frame, 'Page.getFrameTree')
                if part and places & self._list_frames(part['frameTree']):
                    return True

        return False

    async def is_from(self, download: SiteDownload, pages: list[Page]) -> bool:
        """
        Check if a file comes from some tabs, their frames or the tabs that they have opened.
        """
        try:
            async with asyncio.timeout(self.answer_timeout_s):
                return await self._is_from(
                    places=self._list_places(download.frame_id),
                    pages=pages,
                )

        except TimeoutError:
            return False

    async def _stop(self, download: SiteDownload):
        """
        Stop a file on its way, Chrome deletes what it has of it.
        """
        with contextlib.suppress(PlaywrightError, TimeoutError):
            await self.devtools.send(
                'Browser.cancelDownload',
                {'guid': download.guid},
            )
            await asyncio.wait_for(download.over.wait(), self.answer_timeout_s)

    async def refuse(self, download: SiteDownload):
        """
        Leave nothing of a file on the disk.
        """
        await self._stop(download)
        # A small file is whole before Chrome gets to stop it.
        if download.path:
            await asyncio.to_thread(download.path.unlink, missing_ok=True)

    async def stop_all(self):
        """
        Stop the files on their way: Chrome with one of them ends only after 30 s, killed.
        """
        for download in list(self.download_by_guid.values()):
            await self._stop(download)
