import asyncio
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from types import TracebackType
from typing import Self
from urllib.parse import quote

import aiohttp
from pydantic import JsonValue

from antidetect.ai.api_structures import (
    AiSummary,
    AnswerRequest,
    ContinueRequest,
    RunState,
    RunStep,
    StartRunsRequest,
    TaskRun,
    TaskSummary,
)
from antidetect.ai.structures import AfterRun
from antidetect.constants import TOKEN_ENV

DEFAULT_ADDRESS = 'http://127.0.0.1:8188'
FILE_CONTENT_TYPES: frozenset[str] = frozenset({'application/octet-stream', 'image/jpeg'})


class AiTaskError(RuntimeError):
    """
    Refusal of the app with its stable code, empty when no app answers.
    """

    def __init__(self, text: str, code: str = ''):
        super().__init__(text)
        self.code: str = code


class AiTasks:
    """
    AI automation of the running app for a script.
    """

    def __init__(
        self,
        address: str = DEFAULT_ADDRESS,
        token: str | None = None,
    ):
        self.address: str = address.rstrip('/')
        self.token: str = token or os.environ.get(TOKEN_ENV, '')
        self.session: aiohttp.ClientSession | None = None
        self.wait_s: float = 60.0

    async def __aenter__(self) -> Self:
        headers: dict[str, str] = {'X-Token': self.token} if self.token else {}
        self.session = aiohttp.ClientSession(headers=headers)

        return self

    async def __aexit__(
        self,
        error_type: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ):
        await self.session.close()

    @staticmethod
    async def _raise_for_refusal(answer: aiohttp.ClientResponse):
        """
        Raise the refusal of the app: {'detail': 'No run 1f3c9a7e: …', 'code': 'run_not_found'}.
        """
        is_json: bool = answer.content_type == 'application/json'
        if answer.ok and (is_json or answer.content_type in FILE_CONTENT_TYPES):
            return

        refusal: dict[str, JsonValue] = await answer.json() if is_json else {}
        if 'code' not in refusal:
            raise AiTaskError(f'{answer.url.origin()} is not the app: it answers {answer.status}')

        text: JsonValue = refusal['detail']
        if isinstance(text, list):
            text = '; '.join(
                f'{".".join(map(str, problem["loc"][1:]))}: {problem["msg"]}'.removeprefix(': ')
                for problem in text
            )
        raise AiTaskError(text, code=refusal['code'])

    @asynccontextmanager
    async def _call(
        self,
        method: str,
        path: str,
        body: dict[str, JsonValue] | None = None,
        query: Sequence[tuple[str, str]] = (),
    ) -> AsyncIterator[aiohttp.ClientResponse]:
        """
        Call the API of the app and raise its refusal.
        """
        try:
            async with self.session.request(
                method=method,
                url=f'{self.address}/api{path}',
                json=body,
                params=query,
            ) as answer:
                await self._raise_for_refusal(answer)
                yield answer

        except aiohttp.ClientConnectionError as error:
            raise AiTaskError(
                f'The app does not answer on {self.address}. Start it: antidetect gui --no-show',
            ) from error

    async def _request(
        self,
        method: str,
        path: str,
        body: dict[str, JsonValue] | None = None,
        query: Sequence[tuple[str, str]] = (),
    ) -> JsonValue:
        """
        Call the API of the app and return its answer.
        """
        async with self._call(
            method=method,
            path=path,
            body=body,
            query=query,
        ) as answer:
            return await answer.json()

    async def _change_run(
        self,
        run: TaskRun,
        action: str,
        body: AnswerRequest | ContinueRequest | None = None,
    ) -> TaskRun:
        """
        Do something with a run and return it as it is then.
        """
        return TaskRun.model_validate(await self._request(
            method='POST',
            path=f'/runs/{run.run_id}/{action}',
            body=body.model_dump() if body else None,
        ))

    async def start(
        self,
        prompt: str = '',
        profiles: Sequence[str] = (),
        values: dict[str, str] | None = None,
        values_by_profile: dict[str, dict[str, str]] | None = None,
        task: str = '',
        headless: bool | None = None,
        ai: str | None = None,
        model: str | None = None,
        parallel: int | None = None,
        after_run: AfterRun | None = None,
    ) -> list[TaskRun]:
        """
        Start a task in several profiles and return its runs at once.
        """
        request: StartRunsRequest = StartRunsRequest(
            prompt=prompt,
            task=task,
            profiles=list(profiles),
            values=values or {},
            values_by_profile=values_by_profile or {},
            headless=headless,
            ai=ai,
            model=model,
            parallel=parallel,
            after_run=after_run,
        )
        raw_runs: JsonValue = await self._request(
            method='POST',
            path='/runs',
            body=request.model_dump(mode='json'),
        )

        return [TaskRun.model_validate(raw_run) for raw_run in raw_runs]

    async def answer(self, run: TaskRun, text: str) -> TaskRun:
        """
        Answer the question of a run, it goes on.
        """
        return await self._change_run(
            run=run,
            action='answer',
            body=AnswerRequest(
                text=text,
                number=run.question.number if run.question else None,
            ),
        )

    async def wait(
        self,
        run: TaskRun,
        on_question: Callable[[TaskRun], Awaitable[str]] | None = None,
    ) -> TaskRun:
        """
        Wait until a run has ended or needs a person, on_question answers its questions.
        """
        while True:
            try:
                run = TaskRun.model_validate(await self._request(
                    method='GET',
                    path=f'/runs/{run.run_id}/wait',
                    query=[('timeout_s', str(self.wait_s))],
                ))

            except AiTaskError as error:
                if error.code != 'wait_timeout':
                    raise

                continue

            if run.status is not RunState.ASKING or not on_question:
                return run

            run = await self.answer(run=run, text=await on_question(run))

    async def run(
        self,
        profile: str,
        prompt: str = '',
        values: dict[str, str] | None = None,
        task: str = '',
        headless: bool | None = None,
        ai: str | None = None,
        model: str | None = None,
        after_run: AfterRun | None = None,
        on_question: Callable[[TaskRun], Awaitable[str]] | None = None,
    ) -> TaskRun:
        """
        Do a task in one profile and return the run with its result.
        """
        runs: list[TaskRun] = await self.start(
            prompt=prompt,
            profiles=[profile],
            values=values,
            task=task,
            headless=headless,
            ai=ai,
            model=model,
            after_run=after_run,
        )

        return await self.wait(run=runs[0], on_question=on_question)

    async def go_on(self, run: TaskRun, text: str = 'Go on') -> TaskRun:
        """
        Give an ended run its next words, wait for it as for a new one.
        """
        return await self._change_run(
            run=run,
            action='continue',
            body=ContinueRequest(text=text),
        )

    async def stop(self, run: TaskRun) -> TaskRun:
        """
        Stop a run and close the browser that it has started.
        """
        return await self._change_run(run=run, action='stop')

    async def delete(self, run: TaskRun, forever: bool = False):
        """
        Move a run with its screenshots and files into the trash, or delete it at once.
        """
        await self._request(
            method='DELETE',
            path=f'/runs/{run.run_id}',
            query=[('forever', 'true')] if forever else [],
        )

    async def list_runs(
        self,
        task: str = '',
        status: Sequence[RunState] = (),
        limit: int = 100,
    ) -> list[TaskRun]:
        """
        Return the runs of all tasks or of one, the newest first.
        """
        query: list[tuple[str, str]] = [('status', state) for state in status]
        if task:
            query.append(('task', task))
        raw_runs: JsonValue = await self._request(
            method='GET',
            path='/runs',
            query=[*query, ('limit', str(limit))],
        )

        return [TaskRun.model_validate(raw_run) for raw_run in raw_runs]

    async def list_steps(self, run: TaskRun) -> list[RunStep]:
        """
        Return what a run has done, to find out why it failed.
        """
        raw_steps: JsonValue = await self._request(
            method='GET',
            path=f'/runs/{run.run_id}/steps',
        )

        return [RunStep.model_validate(raw_step) for raw_step in raw_steps]

    async def read_values(self, run: TaskRun) -> dict[str, str]:
        """
        Return the values that a run has typed, with the passwords that the app has made.
        """
        return await self._request(
            method='GET',
            path=f'/runs/{run.run_id}/values',
        )

    async def save_file(
        self,
        run: TaskRun,
        name: str,
        folder: str | Path,
    ) -> Path:
        """
        Save a file that a run has downloaded into a folder and return its path.
        """
        path: Path = Path(folder) / Path(name).name
        async with self._call(
            method='GET',
            path=f'/runs/{run.run_id}/files/{quote(name, safe="")}',
        ) as answer:
            content: bytes = await answer.read()
        path.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(path.write_bytes, content)

        return path

    async def list_tasks(self) -> list[TaskSummary]:
        """
        Return the tasks from the window and from scripts, the last used first.
        """
        raw_tasks: JsonValue = await self._request(method='GET', path='/tasks')

        return [TaskSummary.model_validate(raw_task) for raw_task in raw_tasks]

    async def delete_task(self, task: str, forever: bool = False):
        """
        Move a task by its id or name with all its runs into the trash, or delete it at once.
        """
        await self._request(
            method='DELETE',
            path=f'/tasks/{quote(task, safe="")}',
            query=[('forever', 'true')] if forever else [],
        )

    async def list_ais(self) -> list[AiSummary]:
        """
        Return the AIs that the person has connected in the window.
        """
        raw_ais: JsonValue = await self._request(method='GET', path='/ai')

        return [AiSummary.model_validate(raw_ai) for raw_ai in raw_ais]
