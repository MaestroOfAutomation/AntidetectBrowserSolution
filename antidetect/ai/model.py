import asyncio
import base64
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from loguru import logger

from antidetect.ai.constants import OPENROUTER_HOST, VENICE_HOST
from antidetect.ai.structures import ModelReply
from antidetect.network import NetworkCatalog


class ModelError(RuntimeError):
    """
    The model did not answer.
    """


class ModelClient:
    """
    Client of a chat model over the API of OpenAI: OpenRouter, Venice, or a server of the person.
    """

    def __init__(self, url: str, key: str, model: str):
        self.url: str = url.rstrip('/')
        self.key: str = key
        self.model: str = model
        self.host: str = urlsplit(url).hostname or ''
        self.can_see: bool = True
        self.is_thinking_forced: bool = False
        self.timeout_s: float = 90.0
        self.retry_pauses_s: tuple[float, ...] = (2.0, 6.0)
        self.session: aiohttp.ClientSession | None = None

    async def __aenter__(self) -> 'ModelClient':
        headers: dict[str, str] = {'Authorization': f'Bearer {self.key}'} if self.key else {}
        self.session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=self.timeout_s),
            headers=headers,
        )

        return self

    async def __aexit__(self, *_: object):
        await self.session.close()

    @property
    def has_access(self) -> bool:
        """
        Check if the provider can be asked: a server in the own network needs no key.
        """
        return bool(self.key) or NetworkCatalog.is_local_host(self.host)

    @property
    def is_ready(self) -> bool:
        """
        Check if the model can be asked.
        """
        return bool(self.model) and self.has_access

    def _generate_content(self, text: str, picture: bytes | None) -> str | list[dict[str, Any]]:
        """
        Generate the message of a person: a text, or a text with a picture.
        """
        if picture is None or not self.can_see:
            return text

        encoded: str = base64.b64encode(picture).decode()

        return [
            {'type': 'text', 'text': text},
            {'type': 'image_url', 'image_url': {'url': f'data:image/jpeg;base64,{encoded}'}},
        ]

    def _generate_body(self, prompt: str, text: str, picture: bytes | None) -> dict[str, Any]:
        """
        Generate the request with the options that only its provider knows.
        """
        body: dict[str, Any] = {
            'model': self.model,
            'messages': [
                {'role': 'system', 'content': prompt},
                {'role': 'user', 'content': self._generate_content(text=text, picture=picture)},
            ],
        }
        if self.host == OPENROUTER_HOST:
            body['usage'] = {'include': True}
            # Only servers that do not keep the pages.
            body['provider'] = {'data_collection': 'deny'}
            body['reasoning'] = {'enabled': False}
            if self.is_thinking_forced:
                body['reasoning'] = {'effort': 'low'}
        elif self.host == VENICE_HOST:
            body['venice_parameters'] = {
                'include_venice_system_prompt': False,
                'disable_thinking': True,
            }

        return body

    @staticmethod
    def _parse_error(payload: Any) -> str:
        """
        Parse {"error": {"message": "No auth credentials found", "code": 401}}.
        """
        error: Any = payload.get('error') if isinstance(payload, dict) else payload
        if not isinstance(error, dict):
            return str(error or 'an empty answer')

        # OpenRouter: {"message": "Provider returned error", "metadata": {"raw": "..."}}.
        metadata: dict[str, Any] = error.get('metadata') or {}
        reason: str = str(error.get('message', error))
        if metadata.get('raw'):
            reason += f': {metadata["raw"]}'

        return reason[:400]

    async def _post(self, body: dict[str, Any]) -> tuple[int, Any]:
        """
        Send a request and return the status and the JSON of the answer.
        """
        try:
            async with self.session.post(f'{self.url}/chat/completions', json=body) as answer:
                return answer.status, await answer.json(content_type=None)

        except (aiohttp.ClientError, TimeoutError) as error:
            raise ModelError(f'{self.host} does not answer: {type(error).__name__}') from error

        except ValueError as error:
            raise ModelError(f'{self.host} has no chat API at this address') from error

    @staticmethod
    def _parse_cost(payload: dict[str, Any]) -> float | None:
        """
        Parse the price: "usage": {"cost": 0.0004} of OpenRouter, "cost": {"usd": 0.0004} of Venice.
        """
        usage: dict[str, Any] = payload.get('usage') or {}
        cost: Any = usage.get('cost', payload.get('cost'))
        if isinstance(cost, dict):
            cost = cost.get('usd')

        return float(cost) if cost is not None else None

    def _adapt(self, reason: str) -> bool:
        """
        Change the next request when the model refuses pictures or answers without thinking.
        """
        words: str = reason.casefold()
        if self.can_see and 'image' in words:
            self.can_see = False
            return True

        if not self.is_thinking_forced and 'reasoning' in words:
            self.is_thinking_forced = True
            return True

        return False

    async def ask(self, prompt: str, text: str, picture: bytes | None = None) -> ModelReply:
        """
        Ask the model, again after a pause when its provider is busy.
        """
        pauses_s: list[float] = list(self.retry_pauses_s)
        while True:
            status, payload = await self._post(
                self._generate_body(prompt=prompt, text=text, picture=picture),
            )
            choices: list[dict[str, Any]] = []
            if isinstance(payload, dict):
                choices = payload.get('choices') or []
            answer: str = (choices[0].get('message') or {}).get('content') or '' if choices else ''
            if answer.strip():
                return ModelReply(text=answer, cost_usd=self._parse_cost(payload))

            reason: str = self._parse_error(payload)
            if status == 401:
                raise ModelError(f'{self.host} does not accept the API key')

            if self._adapt(reason):
                continue

            is_temporary: bool = status in (200, 408, 429) or status >= 500
            if not is_temporary or not pauses_s:
                raise ModelError(f'{self.model}: {reason}')

            logger.warning('Model did not answer', model=self.model, status=status, reason=reason)
            await asyncio.sleep(pauses_s.pop(0))
