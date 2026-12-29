import asyncio
import base64
from collections.abc import Awaitable, Callable
from urllib.parse import quote

import aiohttp
from pydantic import BaseModel, JsonValue, ValidationError

from antidetect.agents.app_client import AppClient
from antidetect.agents.constants import (
    API_PATH_PATTERN,
    CLOSED_APP_TEXT,
    LEFT_OUT_KEYS,
    LOOK_BY_TOOL,
    NEXT_STEP_BY_CODE,
    ONE_TIME_PROFILE_TEXT,
    STARTS_LONG_TEXT,
    TOOL_CARDS,
)
from antidetect.agents.outputs import (
    DeletedProfileOutput,
    ProfileOutput,
    ProfilesOutput,
    RunsOutput,
    SavedProfileOutput,
    ToolOutput,
    WarmUpOutput,
    mark_site_text,
)
from antidetect.agents.structures import (
    AnswerTaskArguments,
    CheckTaskArguments,
    DoStepsArguments,
    ListProfilesArguments,
    ProfileArguments,
    ReadPageArguments,
    ReadTextArguments,
    SaveProfileArguments,
    ScreenshotArguments,
    StartProfileArguments,
    StartTaskArguments,
    ToolAnswer,
    ToolArguments,
    ToolCard,
    WarmUpAction,
    WarmUpArguments,
)
from antidetect.ai.api_structures import PageDetail, RunState, TaskRun
from antidetect.ai.client import AiTaskError

Json = dict[str, JsonValue]
RawAnswer = str | ToolOutput | ToolAnswer
Handler = Callable[[AppClient, ToolArguments], Awaitable[RawAnswer]]


class AgentTools:
    """
    Tools of an agent over the API of the app, their answers are short texts.
    """

    def __init__(
        self,
        generate_client: Callable[[], AppClient],
        start_command: str = '',
    ):
        self.generate_client: Callable[[], AppClient] = generate_client
        self.start_command: str = start_command
        self.agent_name: str = ''
        self.start_wait_s: float = 50.0
        self.card_by_name: dict[str, ToolCard] = {
            card.name: card
            for card in TOOL_CARDS
        }
        self.handler_by_name: dict[str, Handler] = {
            'list_profiles': self._list_profiles,
            'save_profile': self._save_profile,
            'start_profile': self._start_profile,
            'stop_profile': self._stop_profile,
            'delete_profile': self._delete_profile,
            'do_steps': self._do_steps,
            'read_page': self._read_page,
            'read_text': self._read_text,
            'take_screenshot': self._take_screenshot,
            'start_task': self._start_task,
            'check_task': self._check_task,
            'answer_task': self._answer_task,
            'warm_up': self._warm_up,
        }
        self.max_listed_runs: int = 20

    @classmethod
    def _shorten_schema(
        cls,
        node: JsonValue,
        definition_by_name: Json,
    ) -> JsonValue:
        """
        Return a schema without references, titles and nulls.
        """
        if isinstance(node, list):
            return [
                cls._shorten_schema(
                    node=part,
                    definition_by_name=definition_by_name,
                )
                for part in node
            ]

        if not isinstance(node, dict):
            return node

        if '$ref' in node:
            # '{"$ref": "#/$defs/StepKind", "description": "…"}'
            name: str = node['$ref'].rpartition('/')[2]
            # Trap: Pydantic writes the docstring of a class into 'description'.
            node = definition_by_name[name] | {'description': None} | {
                key: value
                for key, value in node.items()
                if key != '$ref'
            }
        kinds: list[Json] = [
            kind
            for kind in node.get('anyOf', [])
            if kind != {'type': 'null'}
        ]
        if len(kinds) == 1:
            node = kinds[0] | {
                key: value
                for key, value in node.items()
                if key != 'anyOf'
            }
            return cls._shorten_schema(
                node=node,
                definition_by_name=definition_by_name,
            )

        short: Json = {
            key: cls._shorten_schema(
                node=value,
                definition_by_name=definition_by_name,
            )
            for key, value in node.items()
            if key not in LEFT_OUT_KEYS
            and not (key in ('default', 'description') and value in (None, '', []))
        }
        if kinds:
            short['anyOf'] = kinds

        return short

    @classmethod
    def _generate_object_schema(cls, model: type[BaseModel]) -> Json:
        """
        Generate the short schema of a model.
        """
        schema: Json = model.model_json_schema()
        properties: Json = {
            name: cls._shorten_schema(
                node=field_schema,
                definition_by_name=schema.get('$defs', {}),
            )
            for name, field_schema in schema['properties'].items()
        }

        short: Json = {'type': 'object', 'properties': properties}
        if 'required' in schema:
            short['required'] = schema['required']

        return short

    @classmethod
    def _generate_schema(cls, card: ToolCard) -> Json:
        """
        Generate a tool as a client gets it.
        """
        schema: Json = {
            'name': card.name,
            'title': card.title,
            'description': card.description,
            'inputSchema': {
                **cls._generate_object_schema(card.arguments),
                'additionalProperties': False,
            },
            'annotations': {
                'title': card.title,
                'readOnlyHint': card.hint.is_read_only,
                'destructiveHint': card.hint.is_destructive,
                'idempotentHint': card.hint.is_idempotent,
                'openWorldHint': card.hint.is_open_world,
            },
        }
        if card.output:
            schema['outputSchema'] = cls._generate_object_schema(card.output)

        return schema

    def generate_schemas(self) -> list[Json]:
        """
        Generate all tools as a client gets them.
        """
        return [self._generate_schema(card) for card in TOOL_CARDS]

    @staticmethod
    def _generate_path(name: str, rest: str = '') -> str:
        """
        Generate the path of a profile: 'shop 1' -> '/profiles/shop%201'.
        """
        return f'/profiles/{quote(name, safe="")}{rest}'

    async def _list_profiles(
        self,
        app: AppClient,
        arguments: ListProfilesArguments,
    ) -> ProfilesOutput:
        """
        Return the profiles.
        """
        query: list[tuple[str, str]] = []
        if arguments.running_only:
            query.append(('status', 'running'))
        profiles: list[Json] = await app.call(method='GET', path='/profiles', query=query)
        words: str = arguments.find.casefold()
        found: list[Json] = [
            profile
            for profile in profiles
            if words in ' '.join((profile['name'], *profile['tags'])).casefold()
        ]

        return ProfilesOutput(
            profiles=[
                ProfileOutput.parse(
                    profile=profile,
                    has_details=arguments.details,
                )
                for profile in found[:arguments.limit]
            ],
            more=max(len(found) - arguments.limit, 0),
        )

    async def _save_profile(
        self,
        app: AppClient,
        arguments: SaveProfileArguments,
    ) -> SavedProfileOutput:
        """
        Create a profile or change the given fields of a saved one.
        """
        path: str = self._generate_path(arguments.name)
        fields: Json = arguments.model_dump(
            mode='json',
            exclude={'name', 'new_name'},
            exclude_none=True,
        )
        if fields.get('proxy', '').casefold() == 'none':
            fields['proxy'] = None
        is_new: bool = False
        try:
            await app.call(method='GET', path=path)

        except AiTaskError as error:
            if error.code != 'profile_not_found':
                raise

            is_new = True
        profile: Json = await app.call(method='PUT', path=path, body=fields)
        if arguments.new_name:
            profile = await app.call(
                method='PATCH',
                path=path,
                body={'name': arguments.new_name},
            )

        return SavedProfileOutput(
            profile=ProfileOutput.parse(profile=profile, has_details=False),
            is_new=is_new,
            needs_restart=profile['needs_restart'],
        )

    @staticmethod
    def _describe_steps(done: Json) -> str:
        """
        Return the outcomes of steps, one in a line: '1. click button "Send": ok'.
        """
        lines: list[str] = [
            f'{number}. {step["step"]}: {step["outcome"]}'
            for number, step in enumerate(done['steps'], 1)
        ]
        if done['left_out']:
            lines.append(done['left_out'])
        lines += [f'file: {path}' for path in done['files']]

        return '\n'.join(lines)

    async def _start_profile(
        self,
        app: AppClient,
        arguments: StartProfileArguments,
    ) -> str:
        """
        Start a profile and show its page.
        """
        headless: str = 'true' if arguments.headless else 'false'
        try:
            async with asyncio.timeout(self.start_wait_s):
                profile: Json = await app.call(
                    method='POST',
                    path=self._generate_path(arguments.profile, '/start'),
                    query=[('headless', headless)],
                )

        except TimeoutError:
            # Codex ends a call after 60 seconds, the app goes on with the start.
            return STARTS_LONG_TEXT.format(profile=arguments.profile)

        output: ProfileOutput = ProfileOutput.parse(
            profile=profile,
            has_details=True,
        )
        lines: list[str] = [output.describe(), *profile['warnings']]
        page_path: str = self._generate_path(profile['profile_id'], '/page')
        if arguments.url:
            done: Json = await app.call(
                method='POST',
                path=f'{page_path}/steps',
                body={
                    'steps': [{'do': 'open', 'text': arguments.url}],
                    'detail': PageDetail.SHORT,
                },
            )
            lines += [self._describe_steps(done), mark_site_text(done['page']['text'])]
        else:
            page: Json = await app.call(
                method='GET',
                path=page_path,
                query=[('detail', PageDetail.SHORT)],
            )
            lines.append(mark_site_text(page['text']))

        return '\n'.join(lines)

    async def _check_kept(self, app: AppClient, name: str):
        """
        Refuse to close a one-time profile, nobody can take back what was in it.
        """
        profile: Json = await app.call(
            method='GET',
            path=self._generate_path(name),
        )
        if profile['throwaway']:
            raise AiTaskError(
                ONE_TIME_PROFILE_TEXT.format(profile=profile['name']),
            )

    async def _stop_profile(
        self,
        app: AppClient,
        arguments: ProfileArguments,
    ) -> ProfileOutput:
        """
        Stop a profile.
        """
        await self._check_kept(app=app, name=arguments.profile)
        profile: Json = await app.call(
            method='POST',
            path=self._generate_path(arguments.profile, '/stop'),
        )

        return ProfileOutput.parse(profile=profile, has_details=False)

    async def _delete_profile(
        self,
        app: AppClient,
        arguments: ProfileArguments,
    ) -> DeletedProfileOutput:
        """
        Delete a profile.
        """
        await self._check_kept(app=app, name=arguments.profile)
        await app.call(method='DELETE', path=self._generate_path(arguments.profile))

        return DeletedProfileOutput(deleted=arguments.profile)

    async def _read_text(
        self,
        app: AppClient,
        arguments: ReadTextArguments,
    ) -> str:
        """
        Return the words of a page.
        """
        part: Json = await app.call(
            method='GET',
            path=self._generate_path(arguments.profile, '/page/text'),
            query=[
                ('find', arguments.find),
                ('links', str(arguments.links).lower()),
                ('offset', str(arguments.offset)),
            ],
        )
        text: str = mark_site_text(part['text'] or 'Nothing found')
        if part['next_offset']:
            text += f'\n{part["length"]} characters in all, go on with offset {part["next_offset"]}'

        return text

    async def _do_steps(
        self,
        app: AppClient,
        arguments: DoStepsArguments,
    ) -> str:
        """
        Do steps on the page of a profile.
        """
        steps: list[Json] = [
            step.model_dump(mode='json', exclude_none=True)
            for step in arguments.steps
        ]
        done: Json = await app.call(
            method='POST',
            path=self._generate_path(arguments.profile, '/page/steps'),
            body={
                'steps': steps,
                'detail': PageDetail.NONE if arguments.read_text else PageDetail.CHANGES,
            },
        )
        if arguments.read_text:
            words: str = await self._read_text(
                app=app,
                arguments=ReadTextArguments(profile=arguments.profile),
            )
            return f'{mark_site_text(self._describe_steps(done))}\n{words}'

        # '1. click button "Buy": the browser shows a window: Really?' has words of the site too.
        text: str = '\n'.join((self._describe_steps(done), done['page']['text']))

        return mark_site_text(text)

    async def _read_page(
        self,
        app: AppClient,
        arguments: ReadPageArguments,
    ) -> str:
        """
        Return the page of a profile.
        """
        detail: PageDetail = PageDetail.SHORT
        if arguments.whole:
            detail = PageDetail.WHOLE
        page: Json = await app.call(
            method='GET',
            path=self._generate_path(arguments.profile, '/page'),
            query=[('detail', detail)],
        )

        return mark_site_text(page['text'])

    async def _take_screenshot(
        self,
        app: AppClient,
        arguments: ScreenshotArguments,
    ) -> ToolAnswer:
        """
        Return the screenshot of a page with what has changed there since the last answer.
        """
        content: list[Json] = []
        query: list[tuple[str, str]] = []
        if arguments.on is None:
            page: Json = await app.call(
                method='GET',
                path=self._generate_path(arguments.profile, '/page'),
                query=[('detail', PageDetail.CHANGES)],
            )
            content.append({'type': 'text', 'text': mark_site_text(page['text'])})
        else:
            query.append(('on', str(arguments.on)))
        picture: bytes = await app.fetch_picture(
            path=self._generate_path(arguments.profile, '/page/picture'),
            query=query,
        )
        content.append({
            'type': 'image',
            'data': base64.b64encode(picture).decode(),
            'mimeType': 'image/jpeg',
        })

        return ToolAnswer(content=content)

    async def _start_task(
        self,
        app: AppClient,
        arguments: StartTaskArguments,
    ) -> RunsOutput:
        """
        Start a task of AI automation.
        """
        runs: list[TaskRun] = await app.start(
            prompt=arguments.prompt,
            profiles=arguments.profiles,
            values=arguments.values,
            values_by_profile=arguments.values_by_profile,
            headless=arguments.headless,
        )

        return RunsOutput.parse(runs)

    async def _check_task(
        self,
        app: AppClient,
        arguments: CheckTaskArguments,
    ) -> RunsOutput:
        """
        Return a run once it needs somebody or has ended, or the last runs.
        """
        if not arguments.run_id:
            runs: list[TaskRun] = await app.list_runs(
                limit=self.max_listed_runs,
            )
            return RunsOutput.parse(runs)

        path: str = f'/runs/{quote(arguments.run_id, safe="")}'
        try:
            raw_run: JsonValue = await app.call(
                method='GET',
                path=f'{path}/wait',
                query=[('timeout_s', str(arguments.wait_s))],
            )

        except AiTaskError as error:
            if error.code != 'wait_timeout':
                raise

            raw_run = await app.call(method='GET', path=path)

        return RunsOutput.parse([TaskRun.model_validate(raw_run)])

    async def _answer_task(
        self,
        app: AppClient,
        arguments: AnswerTaskArguments,
    ) -> RunsOutput:
        """
        Answer the question of a run or stop it.
        """
        path: str = f'/runs/{quote(arguments.run_id, safe="")}'
        if arguments.stop:
            raw_run: JsonValue = await app.call(method='POST', path=f'{path}/stop')
            return RunsOutput.parse([TaskRun.model_validate(raw_run)])

        run: TaskRun = TaskRun.model_validate(await app.call(method='GET', path=path))
        if run.status is RunState.ASKING or run.status.is_working:
            run = await app.answer(run=run, text=arguments.text)
        else:
            run = await app.go_on(run=run, text=arguments.text or 'Go on')

        return RunsOutput.parse([run])

    async def _warm_up(
        self,
        app: AppClient,
        arguments: WarmUpArguments,
    ) -> WarmUpOutput:
        """
        Start, show or stop the warm-up of a profile.
        """
        path: str = self._generate_path(arguments.profile, '/warm-up')
        if arguments.action is WarmUpAction.START:
            run: Json = await app.call(
                method='POST',
                path=path,
                body=arguments.model_dump(mode='json', exclude={'profile', 'action'}),
            )
        elif arguments.action is WarmUpAction.STOP:
            run = await app.call(method='POST', path=f'{path}/stop')
        else:
            run = await app.call(method='GET', path=path)

        return WarmUpOutput.parse(run)

    @staticmethod
    def _describe_mistakes(error: ValidationError) -> str:
        """
        Return the wrong arguments in a line: 'steps.0.do: Input should be 'open' or 'click''.
        """
        return '; '.join(
            f'{".".join(map(str, problem["loc"]))}: {problem["msg"]}'
            for problem in error.errors()
        )

    @staticmethod
    def _refuse(text: str) -> ToolAnswer:
        """
        Return a refusal that the agent reads.
        """
        return ToolAnswer(content=[{'type': 'text', 'text': text}], is_error=True)

    @staticmethod
    def _describe_silence(name: str, error: Exception) -> str:
        """
        Return what to do when the app went away in the middle of a tool.
        """
        text: str = f'The app has not answered: {error or type(error).__name__}'
        look: str | None = LOOK_BY_TOOL.get(name)
        if not look:
            return f'{text}. Call the tool again'

        return f'{text}. It may have done this already. Look with {look} before you repeat it'

    def _describe_refusal(self, name: str, error: AiTaskError) -> str:
        """
        Return the refusal of the app with the tool that helps.
        """
        if isinstance(error.__cause__, aiohttp.ClientConnectorError):
            return CLOSED_APP_TEXT.format(
                address=self.generate_client().address,
                command=self.start_command,
            )

        if isinstance(error.__cause__, aiohttp.ClientConnectionError):
            return self._describe_silence(name=name, error=error.__cause__)

        text: str = API_PATH_PATTERN.sub('', str(error)).rstrip('.')
        next_step: str | None = NEXT_STEP_BY_CODE.get(error.code)

        return f'{text}. {next_step}.' if next_step else str(error)

    async def call(self, name: str, raw_arguments: Json) -> ToolAnswer:
        """
        Run a tool and return its answer, a refusal of the app too.
        """
        card: ToolCard = self.card_by_name[name]
        handler: Handler = self.handler_by_name[name]
        try:
            arguments: ToolArguments = card.arguments.model_validate(
                raw_arguments,
            )
            client: AppClient = self.generate_client()
            client.agent_name = self.agent_name
            async with client as app:
                answer: RawAnswer = await handler(app, arguments)

        except ValidationError as error:
            text: str = f'Wrong arguments: {self._describe_mistakes(error)}'
            if card.example:
                text += f'. Example: {card.example}'

            return self._refuse(text)

        except AiTaskError as error:
            return self._refuse(self._describe_refusal(name=name, error=error))

        except (aiohttp.ClientError, TimeoutError) as error:
            return self._refuse(self._describe_silence(name=name, error=error))

        if isinstance(answer, ToolAnswer):
            return answer

        if isinstance(answer, str):
            return ToolAnswer(content=[{'type': 'text', 'text': answer}])

        return ToolAnswer(
            content=[{'type': 'text', 'text': answer.describe()}],
            structured=answer.model_dump(mode='json', exclude_defaults=True),
        )
