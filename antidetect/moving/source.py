import asyncio
import contextlib
import json
import re
from time import monotonic
from types import TracebackType
from typing import ClassVar, Self, TypeVar

import aiohttp
from pydantic import JsonValue, ValidationError

from antidetect.constants import PACKAGE_NAME
from antidetect.moving.constants import (
    ACCESS_REFUSED_TEXT,
    APP_CLOSED_TEXT,
    BUSY_TEXT,
    EMPTY_PROXY_VALUES,
    ENTRY_ID_PATTERN,
    LANGUAGE_PATTERN,
    LOCAL_URL,
    NO_CONNECTION_TEXT,
    PHONE_NAMES,
    PLAN_TEXT,
    PLATFORM_BY_NAME,
    REQUEST_REFUSED_TEXT,
    SILENT_TEXT,
    SOURCE_INFO_BY_KIND,
    TOKEN_NEEDED_TEXT,
    TOKEN_REFUSED_TEXT,
    UNCLEAR_PROXY_TEXT,
    UNKNOWN_ANSWER_TEXT,
    UNKNOWN_FIELD_TEXT,
)
from antidetect.moving.structures import (
    SourceAccess,
    SourceAnswer,
    SourceInfo,
    SourceKind,
    SourceProfile,
    SourceProxy,
    SourceReply,
)
from antidetect.structures import FingerprintPlatform

Answer = TypeVar('Answer', bound=SourceAnswer)


class SourceError(RuntimeError):
    """
    End of a move, another browser gives nothing more.
    """


class SourceAccessError(SourceError):
    """
    Token that another browser does not accept.
    """


class SourcePlanError(SourceAccessError):
    """
    Plan of a person without access for programs.
    """


class SourceProfileError(SourceError):
    """
    Refusal of one profile or of its cookies, the others go on.
    """


class SourceSilentError(SourceError):
    """
    Failure of another browser at one profile, it can come later.
    """


class SourceFieldError(SourceError):
    """
    Answer without a field that the documents of another browser have.
    """

    def __init__(self, problem: str, missing_field: str):
        super().__init__(problem)
        self.missing_field: str = missing_field


class SourceStoppedError(SourceError):
    """
    Stop of a move by a person.
    """


class ProfileSource:
    """
    Account of another antidetect browser: its profiles and their cookies over its own API.
    """
    kind: ClassVar[SourceKind]

    def __init__(self, access: SourceAccess):
        self.token: str = ''.join(access.token.get_secret_value().split())
        self.info: SourceInfo = SOURCE_INFO_BY_KIND[self.kind]
        self.title: str = self.info.title
        self.port: int | None = access.port or self.info.port
        self.app_url: str = LOCAL_URL.format(port=self.port)
        self.interval_s: float = 0.0
        self.timeout_s: float = 60.0
        self.retry_pauses_s: tuple[float, ...] = (3.0, 10.0, 30.0)
        self.max_pause_s: float = 120.0
        self.next_request_at: float = 0.0
        self.waits_until: float = 0.0
        self.pace_lock: asyncio.Lock = asyncio.Lock()
        self.stopped: asyncio.Event = asyncio.Event()
        self.last_path: str = ''
        self.session: aiohttp.ClientSession | None = None

    async def __aenter__(self) -> Self:
        if self.info.needs_token and not self.token:
            raise SourceAccessError(TOKEN_NEEDED_TEXT.format(title=self.title))

        self.session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=self.timeout_s),
            headers={
                'Accept': 'application/json',
                'User-Agent': PACKAGE_NAME,
            },
        )

        return self

    async def __aexit__(
        self,
        error_type: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ):
        await self.session.close()

    @property
    def wait_s(self) -> int:
        """
        Return the seconds until the next request that the browser has asked to wait for.
        """
        return max(0, round(self.waits_until - monotonic()))

    def _generate_headers(self) -> dict[str, str]:
        """
        Generate the headers that carry the token.
        """
        return {'Authorization': f'Bearer {self.token}'} if self.token else {}

    def _generate_problem(self, text: str, reason: str = '') -> str:
        """
        Generate the text of a problem without the token that an answer can repeat.
        """
        shown: str = ' '.join(reason.split())[:200]
        if self.token:
            shown = shown.replace(self.token, '***')

        return text.format(title=self.title, port=self.port, reason=shown)

    def _generate_field_error(
        self,
        field_name: str,
        place: str,
    ) -> SourceFieldError:
        """
        Generate the error of an answer that has no place for a value: 'data.list of /folders'.
        """
        missing_field: str = f'{field_name} of {place}'

        return SourceFieldError(
            problem=self._generate_problem(UNKNOWN_FIELD_TEXT, missing_field),
            missing_field=missing_field,
        )

    def _find_proxy_doubt(
        self,
        answer: SourceAnswer,
        field_names: tuple[str, ...] = ('proxy',),
    ) -> SourceProxy | None:
        """
        Return a proxy that cannot come when a field is absent or has an unknown form.
        """
        # Trap: a renamed field is a default in the model, sites would see the IP of the person.
        for field_name in field_names:
            is_known: bool = field_name in answer.content
            if is_known and answer.content[field_name] in EMPTY_PROXY_VALUES:
                continue

            return SourceProxy(
                problem=self._generate_problem(UNCLEAR_PROXY_TEXT, field_name),
                missing_field=f'{field_name} of {type(answer).__name__}',
            )

        return None

    @staticmethod
    def _generate_language(language: str) -> str:
        """
        Return a language as Chrome writes it: 'en_US,en' -> 'en-US'.
        """
        name: str = re.split(r'[,;]', language)[0].strip().replace('_', '-')

        return name if LANGUAGE_PATTERN.fullmatch(name) else ''

    @staticmethod
    def _generate_folder(folder: str, name_by_id: dict[str, str]) -> str:
        """
        Return the name of a folder or a tag, '' for one that has only an id.
        """
        name: str = name_by_id.get(folder, folder)

        return '' if ENTRY_ID_PATTERN.fullmatch(name) else name

    @staticmethod
    def _find_platform(system: str) -> FingerprintPlatform | None:
        """
        Return the system of a profile: 'win' -> windows.
        """
        return PLATFORM_BY_NAME.get(system.lower())

    @staticmethod
    def _is_phone(system: str) -> bool:
        """
        Check if a profile shows a phone.
        """
        return system.lower() in PHONE_NAMES

    @staticmethod
    def _mask_path(path: str) -> str:
        """
        Return a path without the ids of a person: '/browser/64f1c0a2' -> '/browser/…'.
        """
        return re.sub(r'(?<=/)(?!v\d(?:/|$))[^/]*\d[^/]*', '…', path)

    def _parse(self, model: type[Answer], content: JsonValue) -> Answer:
        """
        Parse a part of an answer.
        """
        try:
            return model.model_validate(content)

        except ValidationError as error:
            path: tuple[int | str, ...] = error.errors()[0]['loc']
            raise self._generate_field_error(
                field_name='.'.join(map(str, path)) or 'id',
                place=model.__name__,
            ) from error

    def _extract(self, content: JsonValue, *keys: str) -> JsonValue:
        """
        Extract a part of an answer: {"data": {"list": [...]}} -> [...].
        """
        found: JsonValue = content
        for index, key in enumerate(keys, start=1):
            if not isinstance(found, dict) or key not in found:
                raise self._generate_field_error(
                    field_name='.'.join(keys[:index]),
                    place=self.last_path,
                )

            found = found[key]

        return found

    def _extract_items(self, content: JsonValue, *keys: str) -> list[JsonValue]:
        """
        Extract the list of an answer, null is an empty one.
        """
        items: JsonValue = self._extract(content, *keys)
        if items is None:
            return []

        if not isinstance(items, list):
            raise self._generate_field_error(
                field_name='.'.join(keys) or 'list',
                place=self.last_path,
            )

        return items

    def _is_busy(self, reply: SourceReply) -> bool:
        """
        Check if a browser asks to come later.
        """
        return reply.status in (429, 502, 503, 504)

    @staticmethod
    def _extract_reason(content: JsonValue) -> str:
        """
        Extract the words of a refusal: {"msg": "No permission"}.
        """
        if not isinstance(content, dict):
            return ''

        for key in ('msg', 'message', 'errorMessage', 'error', 'status'):
            reason: JsonValue = content.get(key)
            if isinstance(reason, dict):
                reason = reason.get('message')
            if isinstance(reason, str) and reason:
                return reason

        return ''

    def _check(self, reply: SourceReply):
        """
        Raise the problem of an answer that has no data.
        """
        if reply.status == 401:
            raise SourceAccessError(self._generate_problem(TOKEN_REFUSED_TEXT))

        if reply.status == 402:
            raise SourcePlanError(self._generate_problem(PLAN_TEXT))

        reason: str = (
            self._extract_reason(reply.content) or f'HTTP {reply.status}'
        )
        if reply.status == 403:
            raise SourceProfileError(
                self._generate_problem(ACCESS_REFUSED_TEXT, reason),
            )

        if reply.status >= 500:
            raise SourceSilentError(
                self._generate_problem(REQUEST_REFUSED_TEXT, reason),
            )

        if not 200 <= reply.status < 300:
            raise SourceProfileError(
                self._generate_problem(REQUEST_REFUSED_TEXT, reason),
            )

        if reply.content is None:
            raise SourceError(self._generate_problem(UNKNOWN_ANSWER_TEXT))

    async def _wait(self, pause_s: float):
        """
        Wait before a request, a stop ends it at once.
        """
        if pause_s > 0:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.stopped.wait(), timeout=pause_s)
        if self.stopped.is_set():
            raise SourceStoppedError

    async def _keep_pace(self):
        """
        Wait until the pause after the last request is over.
        """
        async with self.pace_lock:
            await self._wait(
                max(self.next_request_at, self.waits_until) - monotonic(),
            )
            self.next_request_at = monotonic() + self.interval_s

    async def _request_once(
        self,
        method: str,
        url: str,
        params: dict[str, str] | None,
        body: JsonValue,
    ) -> SourceReply:
        """
        Send a request after the pause.
        """
        is_app: bool = url.startswith(self.app_url)
        await self._keep_pace()
        try:
            async with self.session.request(
                method,
                url,
                params=params,
                json=body,
                headers=self._generate_headers(),
                # aiohttp takes the header 'X-Token' to the address of a redirect too.
                allow_redirects=False,
            ) as response:
                text: str = await response.text(errors='replace')
                status: int = response.status
                self.last_path = self._mask_path(response.url.path)
                retry_after: str = response.headers.get('Retry-After', '')

        except aiohttp.ClientConnectorError as error:
            problem: str = APP_CLOSED_TEXT if is_app else NO_CONNECTION_TEXT
            raise SourceError(self._generate_problem(problem)) from error

        except (aiohttp.ClientError, TimeoutError):
            return SourceReply(status=504, content=None, is_app=is_app)

        try:
            content: JsonValue = json.loads(text)

        except ValueError:
            content = None

        return SourceReply(
            status=status,
            content=content,
            retry_after_s=min(float(retry_after), 86400.0)  # 1 day
            if retry_after.isdecimal()
            else 0.0,
            is_app=is_app,
        )

    async def request(
        self,
        method: str,
        url: str,
        params: dict[str, str] | None = None,
        body: JsonValue = None,
    ) -> JsonValue:
        """
        Request an address, again after a pause when the browser is busy or silent.
        """
        for pause_s in (*self.retry_pauses_s, None):
            reply: SourceReply = await self._request_once(
                method=method,
                url=url,
                params=params,
                body=body,
            )
            if not self._is_busy(reply):
                self._check(reply)
                return reply.content

            if reply.retry_after_s > self.max_pause_s:
                raise SourceError(
                    BUSY_TEXT.format(
                        title=self.title,
                        minutes=round(reply.retry_after_s / 60) + 1,
                    ),
                )

            if pause_s is not None:
                self.waits_until = monotonic() + (
                    reply.retry_after_s or pause_s
                )

        if reply.status in (200, 429):
            raise SourceError(BUSY_TEXT.format(title=self.title, minutes=1))

        raise SourceError(self._generate_problem(SILENT_TEXT))

    async def fetch_profiles(self) -> list[SourceProfile]:
        """
        Fetch the profiles with what a person chooses them by.
        """
        raise NotImplementedError

    async def check_cookies(self, profile: SourceProfile):
        """
        Raise when neither this profile nor the others can give their cookies now.
        """

    async def fetch_rest(self, profile: SourceProfile) -> SourceProfile:
        """
        Fetch what the list of profiles does not have.
        """
        return profile

    async def fetch_cookies(self, profile: SourceProfile) -> JsonValue:
        """
        Fetch the cookies of a profile, a list or its text.
        """
        raise NotImplementedError

    def stop(self):
        """
        End the pauses and send no more requests.
        """
        self.stopped.set()
