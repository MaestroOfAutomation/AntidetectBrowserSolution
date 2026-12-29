from collections.abc import Sequence
from typing import Self

import aiohttp
from pydantic import JsonValue

from antidetect.ai.client import AiTasks


class AppClient(AiTasks):
    """
    API of the running app for the tools of an agent.
    """

    def __init__(self, address: str, token: str, host: str = ''):
        super().__init__(address=address, token=token)
        self.host: str = host

    async def __aenter__(self) -> Self:
        await super().__aenter__()
        if self.host:
            # In a container the app is reached at 172.17.0.2 and lets in only 'localhost'.
            self.session.headers['Host'] = self.host

        return self

    async def call(
        self,
        method: str,
        path: str,
        body: dict[str, JsonValue] | None = None,
        query: Sequence[tuple[str, str]] = (),
    ) -> JsonValue:
        """
        Call the API and return its answer.
        """
        return await self._request(
            method=method,
            path=path,
            body=body,
            query=query,
        )

    async def fetch_picture(
        self,
        path: str,
        query: Sequence[tuple[str, str]],
    ) -> bytes:
        """
        Fetch a picture.
        """
        async with self._call(method='GET', path=path, query=query) as answer:
            answer: aiohttp.ClientResponse

            return await answer.read()
