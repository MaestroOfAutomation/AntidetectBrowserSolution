import asyncio
import base64
import re
import time
from typing import Any, Self
from urllib.parse import urlsplit

import aiohttp
from loguru import logger

from antidetect.ai.constants import (
    NO_MONEY_PATTERN,
    NO_PICTURES_PATTERN,
    OPENROUTER_HOST,
    TOO_LONG_TEXT,
    TROUBLE_TEXTS,
    VENICE_HOST,
)
from antidetect.ai.structures import ModelReply, ProviderFailure, TroubleKind
from antidetect.network import NetworkCatalog


class ModelError(RuntimeError):
    """
    The model did not answer, its empty answers can have cost money.
    """

    def __init__(self, text: str, cost_usd: float = 0.0):
        super().__init__(text)
        self.cost_usd: float = cost_usd


class ProviderError(ModelError):
    """
    Refusal of a provider to answer any question now.
    """

    def __init__(
        self,
        kind: TroubleKind,
        name: str,
        reason: str,
        cost_usd: float = 0.0,
        pause_s: float = 0.0,
    ):
        super().__init__(
            f'{TROUBLE_TEXTS[kind].format(name=name)}: {reason}',
            cost_usd=cost_usd,
        )
        self.kind: TroubleKind = kind
        self.reason: str = reason
        self.pause_s: float = pause_s


class ModelClient:
    """
    Client of a chat model over the API of OpenAI: OpenRouter, Venice, or a server of the person.
    """

    def __init__(self, url: str, key: str, model: str):
        self.url: str = url.rstrip('/')
        self.key: str = key
        self.model: str = model
        self.can_see: bool = True
        self.has_temperature: bool = True
        self.is_thinking_forced: bool = False
        self.timeout_s: float = 90.0
        self.connect_timeout_s: float = 15.0
        self.retry_pauses_s: tuple[float, ...] = (2.0, 6.0)
        self.max_pause_s: float = 60.0
        self.session: aiohttp.ClientSession | None = None

    async def __aenter__(self) -> Self:
        self.session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(
                total=self.timeout_s,
                sock_connect=self.connect_timeout_s,
            ),
        )

        return self

    async def __aexit__(self, *_: object):
        await self.session.close()

    @property
    def host(self) -> str:
        """
        Return the name of the provider's server.
        """
        return urlsplit(self.url).hostname or ''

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
        if picture is None:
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
    def _parse_pause(raw_pause: str, raw_reset: str) -> float:
        """
        Parse 'Retry-After: 30' or 'X-RateLimit-Reset: 1798012800000' of OpenRouter.
        """
        # Another form is a date: 'Wed, 21 Oct 2026 07:28:00 GMT'.
        if raw_pause.isdigit():
            return float(raw_pause)

        # Other providers count seconds or write '1s'.
        if raw_reset.isdigit() and len(raw_reset) == 13:
            return max(int(raw_reset) / 1000 - time.time(), 0.0)

        return 0.0

    @staticmethod
    def _find_error(payload: Any) -> Any:
        """
        Find the error in an answer, a dict or a text, None when there is none.
        """
        if not isinstance(payload, dict):
            return payload

        # A model that breaks off at OpenRouter: 200 {"choices": [{"error": {"code": 502, ...}}]}.
        choices: list[dict[str, Any]] = payload.get('choices') or [{}]
        error: Any = payload.get('error') or choices[0].get('error')
        if error or 'choices' in payload:
            return error

        return payload

    @staticmethod
    def _determine_kind(
        status: int,
        words: str,
        pause_s: float,
        is_page_refused: bool,
    ) -> TroubleKind | None:
        """
        Return why a provider answers no question now, None when it refuses only this one.
        """
        # OpenRouter 402 with 'Retry-After': {"limit_source": "openrouter_in_flight_budget"}.
        if status == 402 and pause_s:
            return TroubleKind.LIMIT

        has_no_money: bool = bool(
            re.search(NO_MONEY_PATTERN, words, re.IGNORECASE),
        )
        if status == 402 or (status < 500 and has_no_money):
            return TroubleKind.MONEY

        if status == 401 or (status == 403 and not is_page_refused):
            return TroubleKind.KEY

        if status == 429 and TOO_LONG_TEXT not in words.casefold():
            return TroubleKind.LIMIT

        return TroubleKind.NETWORK if status == 408 or status >= 500 else None

    def _parse_failure(
        self,
        status: int,
        payload: Any,
        pause_s: float,
    ) -> ProviderFailure:
        """
        Parse {"error": {"message": "No auth credentials found", "code": 401}}.
        """
        error: Any = self._find_error(payload)
        if not isinstance(error, dict):
            error = {'message': str(error or 'an empty answer')}
        raw_code: Any = error.get('code')
        if status == 200 and isinstance(raw_code, int):
            status = raw_code
        # OpenRouter: {"message": "Provider returned error", "metadata": {"raw": "..."}}.
        metadata: dict[str, Any] = error.get('metadata') or {}
        reason: str = str(error.get('message') or error)
        if metadata.get('raw'):
            reason += f': {metadata["raw"]}'
        if self.key:
            reason = reason.replace(self.key, '***')

        return ProviderFailure(
            status=status,
            reason=reason[:400],
            pause_s=pause_s,
            kind=self._determine_kind(
                status=status,
                words=f'{raw_code} {error.get("type")} {reason}',
                pause_s=pause_s,
                # A 403 about the page: {"reasons": ["violence"], "flagged_input": "..."}.
                is_page_refused='flagged_input' in metadata,
            ),
        )

    async def _post(self, body: dict[str, Any]) -> tuple[int, Any, float]:
        """
        Send a request and return the status, the JSON and the pause that the provider asks for.
        """
        status: int = 503
        pause_s: float = 0.0
        try:
            async with self.session.post(
                f'{self.url}/chat/completions',
                json=body,
                headers={'Authorization': f'Bearer {self.key}'} if self.key else {},
            ) as answer:
                status = answer.status
                pause_s = self._parse_pause(
                    raw_pause=answer.headers.get('Retry-After', ''),
                    raw_reset=answer.headers.get('X-RateLimit-Reset', ''),
                )

                return status, await answer.json(content_type=None), pause_s

        except TimeoutError as error:
            raise ProviderError(
                kind=TroubleKind.NETWORK,
                name=self.host,
                reason='no answer in time',
            ) from error

        except aiohttp.ClientConnectorError as error:
            if not NetworkCatalog.is_local_host(self.host):
                return 503, 'no connection', pause_s

            raise ProviderError(
                kind=TroubleKind.NETWORK,
                name=self.host,
                reason=f'no program runs at {self.url}, start it',
            ) from error

        except aiohttp.ClientError as error:
            return 503, type(error).__name__, pause_s

        except ValueError as error:
            if status in (200, 404, 405):
                raise ModelError(f'{self.host} has no chat API at this address') from error

            # A gateway answers for a model that restarts: 502 '<html>Bad gateway</html>'.
            return status, f'HTTP {status}', pause_s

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

    @staticmethod
    def _find_answer(payload: dict[str, Any]) -> str:
        """
        Return the text of the model, an empty one when it has broken off.
        """
        choices: list[dict[str, Any]] = payload.get('choices') or [{}]
        if choices[0].get('error'):
            return ''

        message: dict[str, Any] = choices[0].get('message') or {}
        content: str | list[dict[str, Any]] | None = message.get('content')
        # The API of Mistral: [{"type": "thinking", …}, {"type": "text", "text": "ok"}].
        if isinstance(content, list):
            content = ''.join(part.get('text', '') for part in content)
        answer: str = (content or '').strip()
        if answer:
            return answer

        # A server of OpenRouter: {"content": null, "reasoning": "{\"actions\": [...]}"}.
        thoughts: str = (message.get('reasoning') or '').strip()

        return thoughts if thoughts.startswith('{') else ''

    def _adapt(
        self,
        failure: ProviderFailure,
        picture: bytes | None,
    ) -> bool:
        """
        Change the next request for a model that takes no pictures or has to think first.
        """
        if failure.kind not in (None, TroubleKind.NETWORK):
            return False

        reason: str = failure.reason
        if picture and re.search(NO_PICTURES_PATTERN, reason, re.IGNORECASE):
            self.can_see = False
            return True

        # OpenAI o3: "Unsupported value: 'temperature' does not support 0 with this model".
        is_temperature_refused: bool = 'temperature' in reason.casefold()
        if self.has_temperature and is_temperature_refused:
            self.has_temperature = False
            return True

        if not self.is_thinking_forced and 'reasoning' in reason.casefold():
            self.is_thinking_forced = True
            return True

        return False

    def _generate_error(
        self,
        failure: ProviderFailure,
        cost_usd: float,
    ) -> ModelError:
        """
        Generate the error of a question that has got no answer.
        """
        if not failure.kind:
            return ModelError(f'{self.model}: {failure.reason}', cost_usd=cost_usd)

        return ProviderError(
            kind=failure.kind,
            name=self.host,
            reason=failure.reason,
            cost_usd=cost_usd,
            pause_s=failure.pause_s,
        )

    async def ask(
        self,
        prompt: str,
        text: str,
        picture: bytes | None = None,
        temperature: float | None = None,
    ) -> ModelReply:
        """
        Ask the model, again after a pause when its provider is busy.
        """
        pauses_s: list[float] = list(self.retry_pauses_s)
        cost_usd: float | None = None
        while True:
            if not self.can_see:
                picture = None
            body: dict[str, Any] = self._generate_body(
                prompt=prompt,
                text=text,
                picture=picture,
            )
            if temperature is not None and self.has_temperature:
                body['temperature'] = temperature
            status, payload, asked_pause_s = await self._post(body)
            if isinstance(payload, dict):
                cost: float | None = self._parse_cost(payload)
                if cost is not None:
                    cost_usd = (cost_usd or 0.0) + cost
                answer: str = self._find_answer(payload)
                if answer:
                    return ModelReply(text=answer, cost_usd=cost_usd)

            failure: ProviderFailure = self._parse_failure(
                status=status,
                payload=payload,
                pause_s=asked_pause_s,
            )
            if self._adapt(failure=failure, picture=picture):
                continue

            if picture and failure.is_picture_refused:
                picture = None
                continue

            is_too_long: bool = failure.pause_s > self.max_pause_s
            if not failure.is_passing or not pauses_s or is_too_long:
                raise self._generate_error(
                    failure=failure,
                    cost_usd=cost_usd or 0.0,
                )

            logger.warning(
                'Model did not answer',
                model=self.model,
                status=failure.status,
                reason=failure.reason,
            )
            await asyncio.sleep(max(pauses_s.pop(0), failure.pause_s))
