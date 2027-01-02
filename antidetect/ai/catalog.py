import io
from time import monotonic
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from PIL import Image, ImageDraw, ImageFont
from pydantic import ValidationError

from antidetect.ai.agent import Agent
from antidetect.ai.constants import (
    AGENT_PROMPT,
    LOCAL_MODEL_URLS,
    OPENROUTER_HOST,
    RECOMMENDED_MODELS,
    TASK_INPUT_TOKENS,
    TASK_OUTPUT_TOKENS,
    VENICE_HOST,
)
from antidetect.ai.model import ModelClient, ModelError
from antidetect.ai.structures import ActionKind, AgentTurn, ModelCheck, ModelInfo, ModelReply
from antidetect.constants import CONTAINER_COMPUTER_HOST, CONTAINER_MARK_PATHS


class ModelCatalog:
    """
    Models of a provider that can work on tasks.
    """

    def __init__(self):
        self.timeout_s: float = 15.0

    @staticmethod
    def _determine_task_cost(input_usd: float, output_usd: float) -> float | None:
        """
        Return the price of a task from the prices of a million tokens.
        """
        # OpenRouter gives -1 for a router that picks a model itself.
        if input_usd < 0:
            return None

        return (input_usd * TASK_INPUT_TOKENS + output_usd * TASK_OUTPUT_TOKENS) / 1_000_000

    def _parse_openrouter(self, raw_model: dict[str, Any]) -> ModelInfo:
        """
        Parse {"id": ..., "pricing": {"prompt": "0.0000001"}, "architecture": {...}}.
        """
        pricing: dict[str, str] = raw_model['pricing']

        return ModelInfo(
            model_id=raw_model['id'],
            name=raw_model['name'],
            task_cost_usd=self._determine_task_cost(
                input_usd=float(pricing['prompt']) * 1_000_000,
                output_usd=float(pricing['completion']) * 1_000_000,
            ),
            can_see='image' in raw_model['architecture']['input_modalities'],
            is_private=None,
        )

    def _parse_venice(self, raw_model: dict[str, Any]) -> ModelInfo:
        """
        Parse {"id": ..., "model_spec": {"name": ..., "pricing": {"input": {"usd": 0.04}}, ...}}.
        """
        spec: dict[str, Any] = raw_model['model_spec']
        pricing: dict[str, dict[str, float]] = spec['pricing']

        return ModelInfo(
            model_id=raw_model['id'],
            name=spec['name'],
            task_cost_usd=self._determine_task_cost(
                input_usd=pricing['input']['usd'],
                output_usd=pricing['output']['usd'],
            ),
            can_see=spec['capabilities']['supportsVision'],
            is_private=spec['privacy'] == 'private',
        )

    def _parse_models(self, host: str, raw_models: list[dict[str, Any]]) -> list[ModelInfo]:
        """
        Parse the models that see pictures, the recommended and the cheapest first.
        """
        models: list[ModelInfo] = []
        for raw_model in raw_models:
            if host == OPENROUTER_HOST:
                is_chat: bool = raw_model['architecture']['output_modalities'] == ['text']
                # A model ':batch' answers within hours.
                if not is_chat or raw_model['id'].endswith(':batch'):
                    continue

                model: ModelInfo = self._parse_openrouter(raw_model)
            elif host == VENICE_HOST:
                # Models with E2EE want prompts that the client has encrypted.
                if raw_model['model_spec']['capabilities'].get('supportsE2EE'):
                    continue

                model = self._parse_venice(raw_model)
            else:
                model = ModelInfo(
                    model_id=raw_model['id'],
                    name=raw_model['id'],
                    task_cost_usd=None,
                    can_see=None,
                    is_private=None,
                )
            if model.can_see is not False:
                models.append(model)

        return sorted(
            models,
            key=lambda model: (
                model.model_id not in RECOMMENDED_MODELS,
                model.task_cost_usd is None,
                model.task_cost_usd or 0.0,
                model.name,
            ),
        )

    async def fetch(self, url: str, key: str) -> list[ModelInfo]:
        """
        Fetch the models of a provider.
        """
        headers: dict[str, str] = {'Authorization': f'Bearer {key}'} if key else {}
        host: str = urlsplit(url).hostname or ''
        timeout: aiohttp.ClientTimeout = aiohttp.ClientTimeout(total=self.timeout_s)
        try:
            async with (
                aiohttp.ClientSession(timeout=timeout, headers=headers) as session,
                session.get(f'{url.rstrip("/")}/models') as answer,
            ):
                payload: Any = await answer.json(content_type=None)

        except (aiohttp.ClientError, TimeoutError, ValueError) as error:
            raise ModelError(
                f'The AI at {host or url} does not answer: check its address or pick another AI',
            ) from error

        if not isinstance(payload, dict) or 'data' not in payload:
            raise ModelError(f'{host} gives no list of models: check the address and the key')

        return self._parse_models(host=host, raw_models=payload['data'] or [])

    async def find_local_url(self) -> str | None:
        """
        Return the address of Ollama or LM Studio when one runs on this computer.
        """
        urls: list[str] = list(LOCAL_MODEL_URLS)
        if any(path.exists() for path in CONTAINER_MARK_PATHS):
            urls += [url.replace('127.0.0.1', CONTAINER_COMPUTER_HOST) for url in LOCAL_MODEL_URLS]
        for url in urls:
            try:
                await self.fetch(url=url, key='')

            except ModelError:
                continue

            return url

        return None


class ModelExam:
    """
    Small task on a drawn page: read a number on the picture and press a button.
    """

    def __init__(self, model: ModelClient):
        self.model: ModelClient = model
        self.number: str = '4827'

    def _draw_page(self) -> bytes:
        """
        Draw a page with the number that the lines of the page do not have.
        """
        image: Image.Image = Image.new('RGB', (1000, 1000), 'white')
        draw: ImageDraw.ImageDraw = ImageDraw.Draw(image)
        draw.text(
            (300, 200),
            self.number,
            fill='black',
            font=ImageFont.load_default(size=120),
        )
        draw.text((300, 500), 'Cancel      OK', fill='black', font=ImageFont.load_default(size=50))
        output: io.BytesIO = io.BytesIO()
        image.save(output, 'JPEG', quality=80)

        return output.getvalue()

    async def run(self) -> ModelCheck:
        """
        Give the task to the model and check its answer.
        """
        started_at: float = monotonic()
        reply: ModelReply = await self.model.ask(
            prompt=AGENT_PROMPT.replace('{sms_actions}\n', '').replace('{look_action}', ''),
            text=(
                'TASK:\nWrite the big number of the screenshot into "seen", then press OK\n\n'
                'DONE SO FAR:\nnothing\n\nTHE PAGE NOW:\nAddress: https://shop.example/\n'
                'ON THE SCREEN:\n[1] button "Cancel"\n[2] button "OK"'
            ),
            picture=self._draw_page(),
        )
        latency_s: float = monotonic() - started_at
        try:
            turn: AgentTurn = Agent.parse_turn(reply.text)

        except (ValidationError, ValueError):
            return ModelCheck(
                can_see=self.number in reply.text,
                can_act=False,
                latency_s=latency_s,
                cost_usd=reply.cost_usd,
            )

        return ModelCheck(
            can_see=self.number in turn.seen,
            can_act=turn.actions[0].do is ActionKind.CLICK and turn.actions[0].on == 2,
            latency_s=latency_s,
            cost_usd=reply.cost_usd,
        )
