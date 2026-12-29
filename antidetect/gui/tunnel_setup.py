import asyncio
from collections.abc import Callable

from antidetect.constants import ENGINE_MISSING_TEXT
from antidetect.gui.language import say, say_finished
from antidetect.store import Store
from antidetect.structures import AbsProgress, ProxyEntry
from antidetect.tunnel_engine import EngineInstallError, TunnelEngine


class TunnelSetup:
    """
    Download of the program for the links of VPN servers, one for all tabs of the app.
    """

    def __init__(self, store: Store, on_changed: Callable[[], None]):
        self.store: Store = store
        self.on_changed: Callable[[], None] = on_changed
        self.engine: TunnelEngine = TunnelEngine()
        self.download: asyncio.Task[None] | None = None
        self.error: str = ''

    @property
    def progress(self) -> AbsProgress:
        """
        Return the progress of the download.
        """
        return self.engine.progress

    @property
    def megabytes(self) -> int:
        """
        Return the size of the download.
        """
        return round(self.engine.file.size_bytes / 1_000_000)

    @property
    def missing_text(self) -> str:
        """
        Return the error of a start without the program.
        """
        return ENGINE_MISSING_TEXT.format(megabytes=self.megabytes)

    @property
    def is_supported(self) -> bool:
        """
        Check if there is a build of the program for this computer.
        """
        return bool(self.engine.file)

    def is_need_over(self, error: str) -> bool:
        """
        Check if an error asks for the program and it is there now.
        """
        return (
            self.is_supported
            and error == self.missing_text
            and self.engine.is_installed
        )

    def is_missing(self, proxy_id: str | None) -> bool:
        """
        Check if a saved proxy is a link of a server and the program for it is not there.
        """
        entry: ProxyEntry | None = self.store.proxy_by_id.get(proxy_id or '')
        if not entry or self.engine.is_installed:
            return False

        return bool(self.store.parse_proxy(entry).link)

    def list_waiting_ids(self) -> list[str]:
        """
        Return ids of the saved links that wait for the program.
        """
        return [
            entry.proxy_id
            for entry in self.store.list_proxies()
            if self.is_missing(entry.proxy_id)
        ]

    def generate_progress_text(self) -> str:
        """
        Generate the state of the download: 'Downloading Mihomo, 12 of 25 MB'.
        """
        return say(
            'Downloading Mihomo, {done} of {total} MB',
            done=round(self.progress.done_bytes / 1_000_000),
            total=self.megabytes,
        )

    async def _install(self):
        """
        Download the program and keep why it did not work.
        """
        self.error = ''
        self.on_changed()
        try:
            await self.engine.install()

        except EngineInstallError as error:
            self.error = say('{reason}. Try again.', reason=say_finished(str(error)))

        finally:
            self.download = None
            self.on_changed()

    def begin(self):
        """
        Begin the download unless it runs already.
        """
        if not self.download:
            self.download = asyncio.create_task(self._install())

    async def install(self) -> bool:
        """
        Download the program or wait for its running download, True when the program is there.
        """
        self.begin()
        await asyncio.wait([self.download])

        return self.engine.is_installed

    def stop(self):
        """
        Stop the running download.
        """
        if self.download:
            self.download.cancel()
