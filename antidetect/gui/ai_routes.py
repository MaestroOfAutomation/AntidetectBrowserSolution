import asyncio
from pathlib import Path
from time import monotonic
from typing import Annotated

from fastapi import (
    APIRouter,
    Path as PathParameter,
    Query,
    Response,
)
from fastapi.responses import FileResponse

from antidetect.ai.api_structures import (
    AiSummary,
    AnswerRequest,
    ContinueRequest,
    DeletedRun,
    DeletedTask,
    MadeUpAnswer,
    RunQuestion,
    RunState,
    RunStep,
    StartRunsRequest,
    TaskRun,
    TaskSummary,
)
from antidetect.ai.pause_book import SourcePause
from antidetect.ai.service import AiService
from antidetect.ai.structures import (
    AfterRun,
    AiRun,
    AiTask,
    EntryKind,
    RunStatus,
    ValueSource,
)
from antidetect.ai.value_book import ValueBook
from antidetect.gui.api_constants import (
    COMMON_ERROR_CODES,
    FILE_HEADERS,
    NO_STORE_HEADERS,
    RUNS_DESCRIPTION,
)
from antidetect.gui.api_errors import ApiError, ApiRoute, ErrorTranslator
from antidetect.gui.api_structures import ErrorCode, FieldProblem
from antidetect.gui.language import LANGUAGE
from antidetect.gui.run_pictures import RunPictures
from antidetect.gui.run_words import RunWords
from antidetect.store import Store
from antidetect.structures import AiSource

RunReference = Annotated[str, PathParameter(description='Id of the run.', examples=['1f3c9a7e'])]
TaskReference = Annotated[
    str,
    PathParameter(description='Id or name of the task.', examples=['Check the balance']),
]
Forever = Annotated[
    bool,
    Query(description='Delete it at once with its files, past the trash.'),
]


class AiRoutes:
    """
    REST routes of the tasks of AI automation and of their runs.
    """

    def __init__(self, service: AiService):
        self.service: AiService = service
        self.store: Store = service.manager.store
        self.words: RunWords = RunWords(service)
        self.check_interval_s: float = 0.2

    def _get_run(self, run_id: str) -> AiRun:
        """
        Return a run or refuse.
        """
        run: AiRun | None = self.service.run_by_id.get(run_id)
        if not run:
            raise ApiError(
                code=ErrorCode.RUN_NOT_FOUND,
                detail=f'No run {run_id}: GET /api/runs lists all',
            )

        return run

    def _get_task(self, reference: str) -> AiTask:
        """
        Return a task by its id or name, of several with one name the last used.
        """
        for task in self.service.list_tasks():
            if reference in (task.task_id, task.name):
                return task

        raise ApiError(
            code=ErrorCode.TASK_NOT_FOUND,
            detail=f'No task {reference}: GET /api/tasks lists all',
        )

    def _find_same_task(self, prompt: str) -> AiTask | None:
        """
        Return the last used task with the same text.
        """
        for task in self.service.list_tasks():
            if task.prompt.strip() == prompt.strip():
                return task

        return None

    def _determine_state(self, run: AiRun) -> RunState:
        """
        Determine what a run does now, it has ended only once its browser is closed.
        """
        if not self.service.is_busy(run):
            is_stopped: bool = run.status is RunStatus.STOPPED
            return RunState(run.verdict or ('stopped' if is_stopped else 'failed'))

        if run.status is RunStatus.ASKING:
            return RunState.ASKING

        pause: SourcePause | None = self.service.find_pause(run)
        if pause:
            # Trap: 'wait' comes 2 ms after 'continue', the AI needs seconds for its answer.
            is_asked_again: bool = pause.is_trying or pause.is_called.is_set()
            is_paused: bool = pause.needs_person and not is_asked_again

            return RunState.PAUSED if is_paused else RunState.WAITING

        if self.service.is_start_stopped(run):
            return RunState.PAUSED

        if run.status is RunStatus.WAITING and not run.is_opening:
            return RunState.WAITING

        return RunState.RUNNING

    @staticmethod
    def _find_question(run: AiRun) -> RunQuestion | None:
        """
        Return what a run asks now.
        """
        if run.status is not RunStatus.ASKING:
            return None

        kinds: list[EntryKind] = [entry.kind for entry in run.entries]

        return RunQuestion(
            number=kinds.count(EntryKind.QUESTION),
            text=run.entries[-1].text,
            answers=list(run.entries[-1].answers),
        )

    def _find_reason(self, run: AiRun, state: RunState) -> str | None:
        """
        Return why a run has ended so or what it waits for.
        """
        pause: SourcePause | None = self.service.find_pause(run)
        if pause:
            return pause.text

        if self.service.is_start_stopped(run):
            with LANGUAGE.speak_english():
                return self.words.generate_limit(run)

        if state is RunState.WAITING:
            with LANGUAGE.speak_english():
                return self.words.generate_wait(run) or None

        if state in (RunState.RUNNING, RunState.ASKING):
            return None

        return run.verdict_reason or None

    def _generate_summary(self, run: AiRun) -> TaskRun:
        """
        Generate the API view of a run, without its passwords.
        """
        state: RunState = self._determine_state(run)

        return TaskRun(
            run_id=run.run_id,
            batch_id=run.batch_id,
            first_run_id=run.first_run_id or None,
            task_id=run.task_id,
            profile_id=run.profile_id,
            profile=run.profile_name,
            status=state,
            reason=self._find_reason(run=run, state=state),
            result=run.result_by_name,
            made_up=[
                MadeUpAnswer(
                    field=value.field_name,
                    text=value.text,
                    site=value.host,
                    maybe_given=value.is_maybe_given,
                )
                for value in run.made_up_values
            ],
            question=self._find_question(run),
            files=run.files,
            ai=run.source_name,
            model=run.model,
            exit_ip=run.exit_ip or None,
            cost_usd=run.cost_usd,
            duration_s=round(run.duration_s, 1),
            created_at=run.created_at,
        )

    def _get_ai(self, name: str) -> AiSource:
        """
        Return a connected AI by its name or refuse.
        """
        for source in self.store.settings.ai_sources:
            if source.name.casefold() == name.casefold():
                return source

        raise ApiError(
            code=ErrorCode.TASK_NOT_READY,
            detail=f'No AI {name}: GET /api/ai lists the connected ones',
        )

    def _choose_ai(self, task: AiTask):
        """
        Give a new task the AI and the model of the last one, or the first connected AI.
        """
        for other in self.service.list_tasks():
            if self.service.find_source(other.source_id):
                task.source_id = other.source_id
                task.model = other.model
                return

        for source in self.store.settings.ai_sources[:1]:
            task.source_id = source.source_id
            task.model = source.model

    @staticmethod
    def _raise_if_unknown(
        field_name: str,
        given: dict[str, str],
        known_names: list[str],
    ):
        """
        Refuse a value whose name the task does not have: 'emial' for {email}.
        """
        known: str = ', '.join(f'{{{name}}}' for name in known_names) or 'no values'
        problems: list[FieldProblem] = [
            FieldProblem(
                loc=['body', field_name, name],
                msg=f'The task has no {{{name}}}. It has {known}',
                type='extra_forbidden',
            )
            for name in given
            if name not in known_names
        ]
        if problems:
            raise ApiError(code=ErrorCode.INVALID_REQUEST, detail=problems)

    def _set_values(self, task: AiTask, body: StartRunsRequest):
        """
        Put the values of a request in place of those of a task.
        """
        names: list[str] = ValueBook.list_names(task.prompt)
        self._raise_if_unknown(
            field_name='values',
            given=body.values,
            known_names=names,
        )
        text_by_name_by_row: dict[str, dict[str, str]] = {
            row_id: body.values
            for row_id in task.row_ids
        }
        for reference, text_by_name in body.values_by_profile.items():
            self._raise_if_unknown(
                field_name='values_by_profile',
                given=text_by_name,
                known_names=names,
            )
            profile_id: str = self.store.get_profile(reference).profile_id
            if profile_id not in text_by_name_by_row:
                problem: FieldProblem = FieldProblem(
                    loc=['body', 'values_by_profile', reference],
                    msg='This profile does not do the task: add it to profiles',
                    type='value_error',
                )
                raise ApiError(code=ErrorCode.INVALID_REQUEST, detail=[problem])

            text_by_name_by_row[profile_id] = body.values | text_by_name
        for row_id, text_by_name in text_by_name_by_row.items():
            for name, text in text_by_name.items():
                task.set_typed_text(row_id=row_id, name=name, text=text)
                task.source_by_name[name] = ValueSource()

    def _generate_task(self, body: StartRunsRequest) -> AiTask:
        """
        Generate the task of a request from the known one with this name or text, or a new one.
        """
        known: AiTask | None = (
            self._get_task(body.task)
            if body.task
            else self._find_same_task(body.prompt)
        )
        task: AiTask = AiTask(
            prompt=body.prompt.strip(),
            after_run=AfterRun.CLOSE,
        )
        if known:
            task = known.model_copy(deep=True)
        else:
            self._choose_ai(task)
        if body.ai:
            source: AiSource = self._get_ai(body.ai)
            task.source_id = source.source_id
            task.model = source.model
        task.model = body.model or task.model
        references: list[str] = body.profiles or list(body.values_by_profile)
        if references:
            task.uses_new_profiles = False
            task.profile_ids = list(dict.fromkeys(
                self.store.get_profile(reference).profile_id
                for reference in references
            ))
        self._set_values(task=task, body=body)
        if body.headless is not None:
            task.is_headless = body.headless
        task.parallel = body.parallel or task.parallel
        task.after_run = body.after_run or task.after_run

        return task

    async def start_runs(self, body: StartRunsRequest) -> list[TaskRun]:
        """
        Start a task and answer at once.
        """
        runs: list[AiRun] = await self.service.start(
            task=self._generate_task(body),
            is_from_script=True,
        )

        return [self._generate_summary(run) for run in runs]

    async def list_runs(
        self,
        task: Annotated[
            str | None,
            Query(description='Only runs of this task, by its id or name.'),
        ] = None,
        batch_id: Annotated[str | None, Query(description='Only runs of this start.')] = None,
        status: Annotated[
            list[RunState],
            Query(description='Only runs in this state, or in one of several.'),
        ] = [],
        limit: Annotated[int, Query(ge=1, le=10000, description='The newest ones.')] = 100,
    ) -> list[TaskRun]:
        """
        Return the runs, the newest first.
        """
        task_ids: set[str] = set(self.service.task_by_id)
        if task:
            task_ids = {self._get_task(task).task_id}
        runs: list[AiRun] = sorted(
            (
                run
                for run in self.service.run_by_id.values()
                if run.task_id in task_ids
                and batch_id in (None, run.batch_id)
                and (not status or self._determine_state(run) in status)
            ),
            key=lambda run: run.created_at,
            reverse=True,
        )

        return [self._generate_summary(run) for run in runs[:limit]]

    async def get_run(self, run_id: RunReference) -> TaskRun:
        """
        Return one run.
        """
        return self._generate_summary(self._get_run(run_id))

    async def wait_run(
        self,
        run_id: RunReference,
        timeout_s: Annotated[
            float,
            Query(ge=0.0, le=3600.0, description='How long to wait, at most an hour.'),
        ] = 60.0,
    ) -> TaskRun:
        """
        Answer when a run has ended or needs a person.
        """
        run: AiRun = self._get_run(run_id)
        ends_at: float = monotonic() + timeout_s
        while self._determine_state(run).is_working:
            if monotonic() >= ends_at:
                raise ApiError(
                    code=ErrorCode.WAIT_TIMEOUT,
                    detail=f'The run {run_id} still works after {timeout_s:g} seconds',
                )

            await asyncio.sleep(self.check_interval_s)
            run = self._get_run(run_id)

        return self._generate_summary(run)

    async def answer_run(
        self,
        run_id: RunReference,
        body: AnswerRequest,
    ) -> TaskRun:
        """
        Answer the question of a run, it goes on.
        """
        run: AiRun = self._get_run(run_id)
        question: RunQuestion | None = self._find_question(run)
        if not question or body.number not in (None, question.number):
            raise ApiError(
                code=ErrorCode.RUN_NOT_ASKING,
                detail=(
                    f'The run {run_id} asks something else now: read its question again'
                    if question
                    else f'The run {run_id} asks nothing now'
                ),
            )

        self.service.say(
            run=run,
            text=body.text,
            source_id=run.source_id,
            model=run.model,
        )
        # Workaround: the run takes the answer in the next step of the loop, it still asks now.
        await asyncio.sleep(0)

        return self._generate_summary(run)

    async def continue_run(
        self,
        run_id: RunReference,
        body: ContinueRequest = ContinueRequest(),
    ) -> TaskRun:
        """
        Go on with an ended run, or with one that waits for money or a key of its AI.
        """
        run: AiRun = self._get_run(run_id)
        state: RunState = self._determine_state(run)
        pause: SourcePause | None = self.service.find_pause(run)
        if pause and pause.needs_person:
            self.service.retry_source(run.source_id)

        elif self.service.is_start_stopped(run):
            self.service.allow_more(run)

        elif state.is_working or state is RunState.ASKING:
            raise ApiError(
                code=ErrorCode.RUN_NOT_ENDED,
                detail=f'The run {run_id} has not ended: it is {state.value}',
            )

        else:
            self.service.say(
                run=run,
                text=body.text,
                source_id=run.source_id,
                model=run.model,
            )

        return self._generate_summary(run)

    async def stop_run(self, run_id: RunReference) -> TaskRun:
        """
        Stop a run, an ended one stays as it is.
        """
        run: AiRun = self._get_run(run_id)
        await self.service.stop(run)

        return self._generate_summary(run)

    async def delete_run(
        self,
        run_id: RunReference,
        forever: Forever = False,
    ) -> DeletedRun:
        """
        Stop a run and move it with its screenshots and files into the trash.
        """
        await self.service.delete_runs(
            runs=[self._get_run(run_id)],
            is_forever=forever,
        )

        return DeletedRun(deleted=run_id)

    async def list_steps(self, run_id: RunReference) -> list[RunStep]:
        """
        Return what a run has done, the first step first.
        """
        run: AiRun = self._get_run(run_id)

        return [
            RunStep(
                kind=entry.kind,
                text=entry.text,
                outcome=entry.outcome or None,
                screenshot=(
                    RunPictures.generate_url(run=run, name=entry.picture)
                    if entry.picture
                    else None
                ),
                created_at=entry.created_at,
            )
            for entry in run.entries
        ]

    async def read_values(
        self,
        run_id: RunReference,
        response: Response,
    ) -> dict[str, str]:
        """
        Return the values that a run has typed, passwords too.
        """
        response.headers.update(NO_STORE_HEADERS)

        return self._get_run(run_id).text_by_name

    async def get_file(
        self,
        run_id: RunReference,
        name: Annotated[
            str,
            PathParameter(description='Name from files of the run.', examples=['invoice.pdf']),
        ],
    ) -> FileResponse:
        """
        Return a file that a run has downloaded.
        """
        run: AiRun = self._get_run(run_id)
        path: Path = self.service.get_files_folder(run) / name
        if name not in run.files or not path.is_file():
            raise ApiError(
                code=ErrorCode.FILE_NOT_FOUND,
                detail=(
                    f'The run {run_id} has no file {name}. It has: '
                    f'{", ".join(run.files) or "none"}'
                ),
            )

        return FileResponse(
            path=path,
            filename=name,
            media_type='application/octet-stream',
            headers=FILE_HEADERS,
        )

    def _generate_task_summary(self, task: AiTask) -> TaskSummary:
        """
        Generate the API view of a task.
        """
        source: AiSource | None = self.service.find_source(task.source_id)

        return TaskSummary(
            task_id=task.task_id,
            name=task.name,
            prompt=task.prompt,
            value_names=ValueBook.list_names(task.prompt),
            profile_ids=[] if task.uses_new_profiles else task.profile_ids,
            ai=source.name if source else None,
            model=task.model,
            used_at=task.used_at,
        )

    async def list_tasks(self) -> list[TaskSummary]:
        """
        Return the tasks, the last used first.
        """
        return [
            self._generate_task_summary(task)
            for task in self.service.list_tasks()
        ]

    async def delete_task(
        self,
        reference: TaskReference,
        forever: Forever = False,
    ) -> DeletedTask:
        """
        Stop the runs of a task and move it with all of them into the trash.
        """
        task: AiTask = self._get_task(reference)
        await self.service.delete_task(
            task_id=task.task_id,
            is_forever=forever,
        )

        return DeletedTask(deleted=task.task_id)

    async def list_ais(self) -> list[AiSummary]:
        """
        Return the connected AIs.
        """
        pause_by_source: dict[str, SourcePause] = {
            pause.source_id: pause
            for pause in reversed(self.service.list_pauses())
        }

        return [
            AiSummary(
                name=source.name,
                model=source.model,
                is_ready=self.service.generate_model(
                    source,
                    model=source.model,
                ).is_ready,
                problem=(
                    pause_by_source[source.source_id].text
                    if source.source_id in pause_by_source
                    else None
                ),
            )
            for source in self.store.settings.ai_sources
        ]

    def generate_router(self) -> APIRouter:
        """
        Generate the router of AI automation with its OpenAPI metadata.
        """
        router: APIRouter = APIRouter(
            prefix='/api',
            tags=['ai'],
            responses=ErrorTranslator.generate_responses(*COMMON_ERROR_CODES),
            route_class=ApiRoute,
        )
        no_run: dict[int | str, dict] = ErrorTranslator.generate_responses(
            ErrorCode.RUN_NOT_FOUND,
        )
        no_task: dict[int | str, dict] = ErrorTranslator.generate_responses(
            ErrorCode.TASK_NOT_FOUND,
        )
        router.add_api_route(
            '/runs',
            self.start_runs,
            methods=['POST'],
            summary='Start a task',
            description=RUNS_DESCRIPTION,
            response_description='The new runs, one for each profile.',
            responses=ErrorTranslator.generate_responses(
                ErrorCode.PROFILE_NOT_FOUND,
                ErrorCode.TASK_NOT_FOUND,
                ErrorCode.TASK_NOT_READY,
            ),
            operation_id='startRuns',
        )
        router.add_api_route(
            '/runs',
            self.list_runs,
            methods=['GET'],
            summary='List runs',
            description='The runs from the window and from scripts, the newest first.',
            response_description='The runs.',
            responses=no_task,
            operation_id='listRuns',
        )
        router.add_api_route(
            '/runs/{run_id}',
            self.get_run,
            methods=['GET'],
            summary='Show a run',
            response_description='The run.',
            responses=no_run,
            operation_id='getRun',
        )
        router.add_api_route(
            '/runs/{run_id}/wait',
            self.wait_run,
            methods=['GET'],
            summary='Wait for a run',
            description=(
                'Answers when the run has ended, asks something or stands because its AI answers '
                'nobody. After timeout_s seconds it is a 408: ask again.'
            ),
            response_description='The run.',
            responses=ErrorTranslator.generate_responses(
                ErrorCode.RUN_NOT_FOUND,
                ErrorCode.WAIT_TIMEOUT,
            ),
            operation_id='waitRun',
        )
        router.add_api_route(
            '/runs/{run_id}/answer',
            self.answer_run,
            methods=['POST'],
            summary='Answer a question',
            description=(
                'A run asks for a code from an email, before it types a password on a site that '
                'the task does not name, before it rents a number for several profiles and when '
                'it has cost more than Settings allow. An answer to a question about money spends '
                'the money: let a person decide.'
            ),
            response_description='The run, it goes on.',
            responses=ErrorTranslator.generate_responses(
                ErrorCode.RUN_NOT_FOUND,
                ErrorCode.RUN_NOT_ASKING,
            ),
            operation_id='answerRun',
        )
        router.add_api_route(
            '/runs/{run_id}/continue',
            self.continue_run,
            methods=['POST'],
            summary='Go on with a run',
            description=(
                'Gives an ended run the next words: it goes on in its profile and knows what it '
                'has done. A paused one asks its AI again. Start the task with after_run=keep and '
                'the browser stays open between the two.'
            ),
            response_description='The run, it works again.',
            responses=ErrorTranslator.generate_responses(
                ErrorCode.RUN_NOT_FOUND,
                ErrorCode.RUN_NOT_ENDED,
                ErrorCode.TASK_NOT_READY,
            ),
            operation_id='continueRun',
        )
        router.add_api_route(
            '/runs/{run_id}/stop',
            self.stop_run,
            methods=['POST'],
            summary='Stop a run',
            response_description='The run.',
            responses=no_run,
            operation_id='stopRun',
        )
        router.add_api_route(
            '/runs/{run_id}',
            self.delete_run,
            methods=['DELETE'],
            summary='Delete a run',
            description=(
                'Stops the run and moves it with its screenshots and files into the trash of the '
                'window, 30 days later it is gone for good. The task keeps what it has learned.'
            ),
            response_description='The id of the deleted run.',
            responses=no_run,
            operation_id='deleteRun',
        )
        router.add_api_route(
            '/runs/{run_id}/steps',
            self.list_steps,
            methods=['GET'],
            summary='See what a run has done',
            description='Each action with its outcome and screenshot, to see why it failed.',
            response_description='The lines of the run.',
            responses=no_run,
            operation_id='listSteps',
        )
        router.add_api_route(
            '/runs/{run_id}/values',
            self.read_values,
            methods=['GET'],
            summary='Read the values of a run',
            description=(
                'What the run has typed for the names in braces: given values, a line of a list, '
                'a password that the app has made, a phone number. Passwords are in plain text.'
            ),
            response_description='The values by their names.',
            responses=no_run,
            operation_id='readValues',
        )
        router.add_api_route(
            '/runs/{run_id}/files/{name}',
            self.get_file,
            methods=['GET'],
            summary='Get a file of a run',
            description='A file that the run has downloaded, as it is.',
            response_class=FileResponse,
            response_description='The file.',
            responses=ErrorTranslator.generate_responses(
                ErrorCode.RUN_NOT_FOUND,
                ErrorCode.FILE_NOT_FOUND,
            ),
            operation_id='getFile',
        )
        router.add_api_route(
            '/tasks',
            self.list_tasks,
            methods=['GET'],
            summary='List tasks',
            description='The tasks from the window and from scripts, the last used first.',
            response_description='The tasks.',
            operation_id='listTasks',
        )
        router.add_api_route(
            '/tasks/{reference}',
            self.delete_task,
            methods=['DELETE'],
            summary='Delete a task',
            description=(
                'Stops its runs and moves it with them, their results and files into the trash of '
                'the window, 30 days later it is gone for good.'
            ),
            response_description='The id of the deleted task.',
            responses=no_task,
            operation_id='deleteTask',
        )
        router.add_api_route(
            '/ai',
            self.list_ais,
            methods=['GET'],
            summary='List the connected AIs',
            description='A person connects an AI in the window, its key never leaves the app.',
            response_description='The AIs.',
            operation_id='listAis',
        )

        return router
