import re
from urllib.parse import urlsplit

import aiohttp
from loguru import logger

from antidetect.constants import (
    FOREIGN_SUBSCRIPTION_PATTERN,
    SUBSCRIPTION_EMPTY_TEXT,
    SUBSCRIPTION_FORMAT_TEXT,
    SUBSCRIPTION_NOTE_HOST,
    SUBSCRIPTION_REFUSED_TEXT,
    SUBSCRIPTION_SILENT_TEXT,
    SUBSCRIPTION_SIZE_LIMIT,
)
from antidetect.links import LinkParser
from antidetect.store import Store
from antidetect.structures import PastedProxy, SubscriptionChange
from antidetect.trash import Trash


class SubscriptionError(ConnectionError):
    """
    Subscription whose list of servers the app cannot get, its text never has the address.
    """


class Subscriptions:
    """
    Lists of servers that a provider keeps behind an address, saved as proxies.
    """

    def __init__(self, store: Store):
        self.store: Store = store
        self.trash: Trash = Trash(store)
        self.timeout_s: float = 30.0

    @staticmethod
    def get_host(url: str) -> str:
        """
        Return the site of a subscription, the rest of its address is a secret.
        """
        return urlsplit(url).netloc

    async def _fetch(self, url: str) -> str:
        """
        Fetch the text of a subscription over the IP of the computer.
        """
        host: str = self.get_host(url)
        timeout: aiohttp.ClientTimeout = aiohttp.ClientTimeout(
            total=self.timeout_s,
        )
        content: bytearray = bytearray()
        try:
            async with (
                aiohttp.ClientSession(timeout=timeout) as client,
                client.get(url) as answer,
            ):
                if answer.status != 200:
                    raise SubscriptionError(
                        SUBSCRIPTION_REFUSED_TEXT.format(
                            host=host,
                            status=answer.status,
                        ),
                    )

                async for chunk in answer.content.iter_chunked(2**16):
                    content += chunk
                    if len(content) > SUBSCRIPTION_SIZE_LIMIT:
                        raise SubscriptionError(
                            SUBSCRIPTION_FORMAT_TEXT.format(host=host),
                        )

        except (aiohttp.ClientError, TimeoutError) as error:
            logger.warning(
                'Subscription not loaded',
                host=host,
                error=type(error).__name__,
            )
            raise SubscriptionError(
                SUBSCRIPTION_SILENT_TEXT.format(host=host),
            ) from error

        return content.decode('utf-8', errors='replace').strip()

    def _parse(self, host: str, text: str) -> tuple[list[PastedProxy], int]:
        """
        Parse the servers of a subscription and count the lines that the app cannot use.
        """
        if re.search(FOREIGN_SUBSCRIPTION_PATTERN, text):
            raise SubscriptionError(SUBSCRIPTION_FORMAT_TEXT.format(host=host))

        list_text: str = text
        if '://' not in text:
            list_text = LinkParser.decode_base64(text) or text
        lines, bad_lines = self.store.parser.parse_lines(list_text)
        servers: list[PastedProxy] = [
            line
            for line in lines
            if line.proxy.host != SUBSCRIPTION_NOTE_HOST
        ]
        if servers:
            return servers, len(bad_lines)

        if bad_lines:
            raise SubscriptionError(SUBSCRIPTION_FORMAT_TEXT.format(host=host))

        notes: str = ', '.join(line.label for line in lines if line.label)
        raise SubscriptionError(
            SUBSCRIPTION_EMPTY_TEXT.format(
                host=host,
                reason=f': {notes[:120]}' if notes else '',
            ),
        )

    async def load(self, url: str, tags: list[str]) -> SubscriptionChange:
        """
        Save the servers that a subscription has now, 'tags' are for the new ones.
        """
        host: str = self.get_host(url)
        servers, skipped_count = self._parse(
            host=host,
            text=await self._fetch(url),
        )
        change: SubscriptionChange = self.store.take_subscription(
            url=url,
            servers=servers,
            tags=tags,
            kept_ids=self.trash.list_proxy_ids(),
        )
        logger.info(
            'Subscription loaded',
            host=host,
            added=len(change.added_ids),
            changed=len(change.changed_ids),
            removed=change.removed_count,
            skipped=skipped_count,
        )

        return change._replace(skipped_count=skipped_count)

    def list_urls(self) -> list[str]:
        """
        Return the addresses of the saved subscriptions.
        """
        urls: dict[str, None] = {
            entry.subscription_url: None
            for entry in self.store.list_proxies()
            if entry.subscription_url
        }

        return list(urls)
