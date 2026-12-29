import base64
import secrets
from collections.abc import Awaitable, Callable
from urllib.parse import quote, urlsplit

import aiohttp
from pydantic import JsonValue, ValidationError

from antidetect.agents.app_client import AppClient
from antidetect.agents.constants import (
    CLOSED_APP_TEXT,
    LEFT_OUT_KEYS,
    TOOL_CARDS,
)
from antidetect.agents.structures import (
    AnswerTaskArguments,
    CheckTaskArguments,
    DoStepsArguments,
    ListProfilesArguments,
    ProfileArguments,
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
from antidetect.ai.api_structures import RunState, TaskRun
from antidetect.ai.client import AiTaskError
from antidetect.warm_up.structures import DeedCounts

Json = dict[str, JsonValue]
Handler = Callable[[AppClient, ToolArguments], Awaitable[str | ToolAnswer]]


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
            node = definition_by_name[name] | {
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
            and not (key == 'default' and value in (None, '', []))
        }
        if kinds:
            short['anyOf'] = kinds

        return short

    @classmethod
    def _generate_schema(cls, card: ToolCard) -> Json:
        """
        Generate a tool as a client gets it.
        """
        schema: Json = card.arguments.model_json_schema()
        properties: Json = {
            name: cls._shorten_schema(
                node=field_schema,
                definition_by_name=schema.get('$defs', {}),
            )
            for name, field_schema in schema['properties'].items()
        }

        return {
            'name': card.name,
            'title': card.title,
            'description': card.description,
            'inputSchema': {
                'type': 'object',
                'properties': properties,
                'required': schema.get('required', []),
                'additionalProperties': False,
            },
            'annotations': {
                'readOnlyHint': card.hint.is_read_only,
                'destructiveHint': card.hint.is_destructive,
                'openWorldHint': card.hint.is_open_world,
            },
        }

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

    @staticmethod
    def _mark(text: str) -> str:
        """
        Put the text of a site between tags that the site cannot know.
        """
        tag: str = f'site-{secrets.token_hex(3)}'

        return f'<{tag}>\n{text}\n</{tag}>'

    @staticmethod
    def _describe_profile(profile: Json) -> str:
        """
        Return a profile in a line: 'shop-1 | running | abs, windows | proxy 203.0.113.10:1080'.
        """
        parts: list[str] = [
            profile['name'],
            profile['status'],
            ', '.join(filter(None, (profile['browser'], profile['os']))),
            'no proxy',
        ]
        if profile['proxy']:
            # 'socks5://user:***@203.0.113.10:1080': the login is nothing for an agent.
            parts[-1] = f'proxy {urlsplit(profile["proxy"]).netloc.rpartition("@")[2]}'
        if profile['exit_ip']:
            parts.append(f'sites see {profile["exit_ip"]}, {profile["timezone"]}')
        if profile['tags']:
            parts.append(f'tags: {", ".join(profile["tags"])}')
        if profile['error']:
            parts.append(f'last start failed: {profile["error"]}')

        return ' | '.join(parts)

    def _describe_run(self, run: TaskRun) -> str:
        """
        Return a run in lines with its question and what it has found.
        """
        lines: list[str] = [f'run {run.run_id} | {run.profile} | {run.status.value}']
        if run.status.is_working:
            lines[0] += ', ask again with check_task'
        if run.reason:
            lines.append(f'reason: {self._mark(run.reason)}')
        if run.question:
            lines.append(f'it asks: {self._mark(run.question.text)}')
        if run.question and run.question.answers:
            lines.append(f'ready answers: {" | ".join(run.question.answers)}')
        if run.result:
            found: str = '\n'.join(f'{name}: {text}' for name, text in run.result.items())
            lines.append(f'found: {self._mark(found)}')
        if run.files:
            lines.append(f'files: {", ".join(run.files)}')
        if run.cost_usd:
            lines.append(f'cost: {run.cost_usd:.4f} USD')

        return '\n'.join(lines)

    def _describe_page(self, page: Json) -> str:
        """
        Return a page between tags.
        """
        return self._mark(page['text'])

    async def _list_profiles(
        self,
        app: AppClient,
        arguments: ListProfilesArguments,
    ) -> str:
        """
        Return the profiles, one in a line.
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
        lines: list[str] = [
            self._describe_profile(profile)
            for profile in found[:arguments.limit]
        ]
        if len(found) > len(lines):
            lines.append(f'{len(found) - len(lines)} more: use find or limit')

        return '\n'.join(lines) or 'No profiles'

    async def _save_profile(
        self,
        app: AppClient,
        arguments: SaveProfileArguments,
    ) -> str:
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
        title: str = 'Changed'
        try:
            await app.call(method='GET', path=path)

        except AiTaskError as error:
            if error.code != 'profile_not_found':
                raise

            title = 'New profile'
        profile: Json = await app.call(method='PUT', path=path, body=fields)
        if arguments.new_name:
            profile = await app.call(
                method='PATCH',
                path=path,
                body={'name': arguments.new_name},
            )
        text: str = f'{title}: {self._describe_profile(profile)}'
        if profile['needs_restart']:
            text += '\nIt runs with the old proxy: stop it and start it again.'

        return text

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
        profile: Json = await app.call(
            method='POST',
            path=self._generate_path(arguments.profile, '/start'),
            query=[('headless', headless)],
        )
        lines: list[str] = [self._describe_profile(profile), *profile['warnings']]
        page_path: str = self._generate_path(profile['profile_id'], '/page')
        if arguments.url:
            done: Json = await app.call(
                method='POST',
                path=f'{page_path}/steps',
                body={'steps': [{'do': 'open', 'text': arguments.url}]},
            )
            lines += [self._describe_steps(done), self._describe_page(done['page'])]
        else:
            page: Json = await app.call(method='GET', path=page_path)
            lines.append(self._describe_page(page))

        return '\n'.join(lines)

    async def _stop_profile(
        self,
        app: AppClient,
        arguments: ProfileArguments,
    ) -> str:
        """
        Stop a profile.
        """
        profile: Json = await app.call(
            method='POST',
            path=self._generate_path(arguments.profile, '/stop'),
        )

        return self._describe_profile(profile)

    async def _delete_profile(
        self,
        app: AppClient,
        arguments: ProfileArguments,
    ) -> str:
        """
        Delete a profile.
        """
        await app.call(method='DELETE', path=self._generate_path(arguments.profile))

        return f'{arguments.profile} is deleted'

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
            body={'steps': steps, 'changes_only': True},
        )

        # '1. click button "Buy": the browser shows a window: Really?' has words of the site too.
        text: str = '\n'.join((self._describe_steps(done), done['page']['text']))

        return self._mark(text)

    async def _read_page(
        self,
        app: AppClient,
        arguments: ProfileArguments,
    ) -> str:
        """
        Return the page of a profile.
        """
        page: Json = await app.call(
            method='GET',
            path=self._generate_path(arguments.profile, '/page'),
        )

        return self._describe_page(page)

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
        text: str = self._mark(part['text'] or 'Nothing found')
        if part['next_offset']:
            text += f'\n{part["length"]} characters in all, go on with offset {part["next_offset"]}'

        return text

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
                query=[('changes_only', 'true')],
            )
            content.append({'type': 'text', 'text': self._describe_page(page)})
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
    ) -> str:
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

        return '\n'.join(map(self._describe_run, runs))

    async def _check_task(
        self,
        app: AppClient,
        arguments: CheckTaskArguments,
    ) -> str:
        """
        Return a run once it needs somebody or has ended, or the last runs.
        """
        if not arguments.run_id:
            runs: list[TaskRun] = await app.list_runs(
                limit=self.max_listed_runs,
            )
            return '\n'.join(map(self._describe_run, runs)) or 'No runs'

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

        return self._describe_run(TaskRun.model_validate(raw_run))

    async def _answer_task(
        self,
        app: AppClient,
        arguments: AnswerTaskArguments,
    ) -> str:
        """
        Answer the question of a run or stop it.
        """
        path: str = f'/runs/{quote(arguments.run_id, safe="")}'
        if arguments.stop:
            raw_run: JsonValue = await app.call(method='POST', path=f'{path}/stop')
            return self._describe_run(TaskRun.model_validate(raw_run))

        run: TaskRun = TaskRun.model_validate(await app.call(method='GET', path=path))
        if run.status is RunState.ASKING or run.status.is_working:
            run = await app.answer(run=run, text=arguments.text)
        else:
            run = await app.go_on(run=run, text=arguments.text or 'Go on')

        return self._describe_run(run)

    async def _warm_up(self, app: AppClient, arguments: WarmUpArguments) -> str:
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

        deeds: DeedCounts = DeedCounts(
            searches=run['search_count'],
            sites=run['site_count'],
            videos=run['video_count'],
        )
        parts: list[str] = [
            run['profile_name'],
            run['status'],
            deeds.describe(cookie_count=run['new_cookie_count']),
            run['reason'],
        ]

        return ' | '.join(filter(None, parts))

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
            async with self.generate_client() as app:
                answer: str | ToolAnswer = await handler(app, arguments)

        except ValidationError as error:
            return self._refuse(f'Wrong arguments: {self._describe_mistakes(error)}')

        except AiTaskError as error:
            text: str = str(error)
            if isinstance(error.__cause__, aiohttp.ClientConnectionError):
                text = CLOSED_APP_TEXT.format(
                    address=self.generate_client().address,
                    command=self.start_command,
                )

            return self._refuse(text)

        except (aiohttp.ClientError, TimeoutError) as error:
            return self._refuse(f'The app has not answered: {error or type(error).__name__}')

        if isinstance(answer, ToolAnswer):
            return answer

        return ToolAnswer(content=[{'type': 'text', 'text': answer}])
