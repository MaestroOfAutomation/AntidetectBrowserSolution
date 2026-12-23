import asyncio
import hashlib
import re
import time
from collections.abc import Callable
from fnmatch import fnmatch
from functools import lru_cache, partial
from ipaddress import ip_address
from string import ascii_lowercase, digits

from loguru import logger
from patchright.async_api import Error as PlaywrightError

from antidetect.constants import (
    EXIT_CLAIM_FIELDS,
    GIVEN_MARK_PATTERN,
    GIVEN_SESSION_PATTERN,
    PINNED_LOGIN_PATTERN,
    SESSION_REFUSALS,
    STICKY_BAD_LOGIN_TEXT,
    STICKY_DIGITS,
    STICKY_PORT_TEXT,
    STICKY_PROVIDERS,
    STICKY_TEMPLATE_FIELDS,
    STICKY_TEMPLATE_ID_LENGTH,
    STICKY_TEXT_BY_STATE,
)
from antidetect.geo import GeoLocator, GeoLookupError
from antidetect.launcher import BrowserSession
from antidetect.relay import SocksRelay
from antidetect.store import FreePorts, ProxyPortsTakenError, Store
from antidetect.structures import (
    BrowserKind,
    ExitFailure,
    ExitProbe,
    ExitReport,
    ExitState,
    FamilyKind,
    GeoInfo,
    GivenSession,
    LaunchPlan,
    Profile,
    Proxy,
    ProxyCheck,
    ProxyEntry,
    SessionTrial,
    StickyExit,
    StickyLogin,
    StickyProvider,
    StickyState,
    StickyStatus,
    generate_sticky_key,
    utc_now,
)


class StickyTemplateError(ValueError):
    """
    Session template that gives no login.
    """


class StickySessionError(RuntimeError):
    """
    Profile without a session that the app could renew.
    """


class ExitUnavailableError(StickySessionError):
    """
    New exit that a proxy does not give, the message says what to do.
    """

    def __init__(self, message: str, failure: ExitFailure):
        super().__init__(message)
        self.failure: ExitFailure = failure


class StickyLoginBuilder:
    """
    Builder of proxy logins with the session id of a profile.
    """

    @staticmethod
    def check_template(template: str):
        """
        Check the placeholders of a session template: '{user}-session-{session}'.
        """
        names: set[str] = set(re.findall(r'\{(.*?)\}', template))
        unknown_names: set[str] = names - STICKY_TEMPLATE_FIELDS
        if unknown_names:
            raise StickyTemplateError(
                f'Unknown placeholder {{{sorted(unknown_names)[0]}}}: '
                'use {user}, {password} and {session}',
            )

        if 'session' not in names:
            raise StickyTemplateError('The session template needs {session}')

    @staticmethod
    def _generate_digest(key: str, *login_parts: str | None) -> bytes:
        """
        Generate the number behind an id, without a way back to the key.
        """
        parts: list[str] = [key, *(part or '' for part in login_parts)]

        return hashlib.sha256('\n'.join(parts).encode()).digest()

    def _generate_session_id(
        self,
        proxy: Proxy,
        key: str,
        length: int,
        characters: str,
    ) -> str:
        """
        Generate the session id of a profile for a login: 'x7f3k9q2'.
        """
        digest: bytes = self._generate_digest(
            key,
            proxy.host,
            proxy.username,
            proxy.password,
        )
        number: int = int.from_bytes(digest)
        letters: list[str] = []
        for _ in range(length):
            number, index = divmod(number, len(characters))
            letters.append(characters[index])

        return ''.join(letters)

    @staticmethod
    def _find_host_providers(proxy: Proxy) -> list[StickyProvider]:
        """
        Return the providers with the host of a proxy, more than one for old and new formats.
        """
        host: str = proxy.host.lower()

        return [
            provider
            for provider in STICKY_PROVIDERS
            if any(fnmatch(host, pattern) for pattern in provider.hosts)
        ]

    def find_provider(self, proxy: Proxy) -> str | None:
        """
        Find the name of the provider of a proxy by its host.
        """
        providers: list[StickyProvider] = self._find_host_providers(proxy)

        return providers[0].name if providers else None

    @staticmethod
    def _has_own_session(provider: StickyProvider, proxy: Proxy) -> bool:
        """
        Check if a login has a session id of the user already.
        """
        return any(
            re.search(provider.own_pattern, text)
            for text in (proxy.username, proxy.password or '')
        )

    def find_given_session(self, proxy: Proxy) -> GivenSession | None:
        """
        Find the only session id that a login has already, None when another one cannot replace it.
        """
        text_by_field: dict[str, str] = {
            'username': proxy.username or '',
            'password': proxy.password or '',
        }
        if any(
                re.search(PINNED_LOGIN_PATTERN, text)
                for text in text_by_field.values()
        ):
            return None

        provider_by_pattern: dict[str, StickyProvider | None] = {
            GIVEN_SESSION_PATTERN: None,
        }
        for provider in self._find_host_providers(proxy):
            # '-' of Webshare: 'bob-3' is the number of a proxy in its list, not a session.
            if provider.session_mark.strip('-_') and self._has_own_session(
                    provider=provider,
                    proxy=proxy,
            ):
                marks: str = '|'.join([
                    re.escape(self._make_strict(provider).session_mark),
                    re.escape(provider.session_mark),
                    provider.weak_mark_pattern,
                ])
                provider_by_pattern[GIVEN_MARK_PATTERN % marks] = provider
        session_by_place: dict[tuple[str, int], GivenSession] = {}
        for pattern, provider in provider_by_pattern.items():
            for field_name, text in text_by_field.items():
                for found in re.finditer(pattern, text):
                    start, end = found.span('session_id')
                    session_by_place[field_name, start] = GivenSession(
                        field_name=field_name,
                        start=start,
                        end=end,
                        session_id=found['session_id'],
                        provider=provider,
                    )
        if len(session_by_place) != 1:
            return None

        return session_by_place.popitem()[1]

    @staticmethod
    def _make_strict(provider: StickyProvider) -> StickyProvider:
        """
        Return a provider with the login that never gets another IP.
        """
        options: dict[str, str] = dict(provider.options)

        return provider._replace(
            session_mark=provider.strict.session_mark or provider.session_mark,
            options=tuple((options | dict(provider.strict.options)).items()),
            ending=provider.strict.ending,
        )

    def _find_form(
        self,
        provider: StickyProvider,
        login_text: str,
        session_id: str,
    ) -> StickyProvider | None:
        """
        Find which form of a session a login has: '-sessid-a1b2' or '-sessid_oneip-a1b2'.
        """
        strict_provider: StickyProvider = self._make_strict(provider)
        if (
                strict_provider.session_mark != provider.session_mark
                and f'{strict_provider.session_mark}{session_id}' in login_text
        ):
            return strict_provider

        if f'{provider.session_mark}{session_id}' in login_text:
            return provider

        return None

    @staticmethod
    def _is_login_known(provider: StickyProvider, proxy: Proxy) -> bool:
        """
        Check if a proxy of a provider has the login and the port that take a session id.
        """
        if provider.ports and not any(
                proxy.port in ports
                for ports in provider.ports
        ):
            return False

        login_text: str = proxy.username
        if provider.is_in_password:
            login_text = proxy.password or ''

        return bool(re.search(provider.login_pattern, login_text))

    @staticmethod
    def _extend_session(
        provider: StickyProvider,
        login_text: str,
        session_id: str,
    ) -> str:
        """
        Ask for the longest session: 'user-sid-a1b2-ttl-30m' -> 'user-sid-a1b2'.
        """
        text: str = re.sub(provider.removed_pattern, '', login_text)
        options: str = ''.join(
            f'{mark}{value}'
            for mark, value in provider.options
            if mark not in text
        )
        session: str = f'{provider.session_mark}{session_id}'
        text = text.replace(session, f'{session}{options}', 1)

        return f'{text.removesuffix(provider.ending)}{provider.ending}'

    def _insert_session(
        self,
        provider: StickyProvider,
        login_text: str,
        session_id: str,
    ) -> str:
        """
        Insert a session id: 'user-udp-1' -> 'user-session-a1b2-rotation-0-udp-1'.
        """
        text: str = login_text
        if not text.startswith(provider.login_prefix):
            text = f'{provider.login_prefix}{text}'
        text = re.sub(provider.removed_pattern, '', text)
        first_separator: str = provider.first_separator
        if first_separator in text:
            first_separator = provider.separator
        session: str = f'{first_separator}{provider.session_mark}{session_id}'
        next_marks: list[str] = [
            *provider.later_marks,
            *(mark for mark, _ in provider.options),
        ]
        index: int = min(
            (text.index(mark) for mark in next_marks if mark in text),
            default=len(text),
        )

        return self._extend_session(
            provider=provider,
            login_text=f'{text[:index]}{session}{text[index:]}',
            session_id=session_id,
        )

    def _keep_longest(
        self,
        login: StickyLogin,
        session_id: str,
        is_strict: bool,
    ) -> StickyLogin:
        """
        Ask the provider of a complete login for its longest session.
        """
        for provider in self._find_host_providers(login.proxy):
            field_name: str = 'password' if provider.is_in_password else 'username'
            given_text: str = getattr(login.proxy, field_name) or ''
            login_text: str = re.sub(
                pattern=provider.weak_mark_pattern,
                repl=provider.session_mark,
                string=given_text,
            )
            form: StickyProvider | None = self._find_form(
                provider=provider,
                login_text=login_text,
                session_id=session_id,
            )
            if not form or not self._is_login_known(
                    provider=provider,
                    proxy=login.proxy,
            ):
                continue

            is_timed: bool = login_text != given_text or bool(
                re.search(provider.removed_pattern, given_text),
            )
            # Another form of a pasted login can be another session with another IP.
            if login.state is StickyState.OWN and not is_timed:
                return login

            new_form: StickyProvider = form
            if is_strict:
                new_form = self._make_strict(provider)
            changed_text: str = self._extend_session(
                provider=new_form,
                login_text=login_text.replace(
                    f'{form.session_mark}{session_id}',
                    f'{new_form.session_mark}{session_id}',
                    1,
                ),
                session_id=session_id,
            )

            return login._replace(
                proxy=login.proxy._replace(**{field_name: changed_text}),
                provider=provider.name,
                lifetime_s=provider.lifetime_s,
                idle_limit_s=provider.idle_limit_s,
            )

        return login

    def _fill_template(
        self,
        template: str,
        proxy: Proxy,
        session_id: str,
    ) -> Proxy:
        """
        Fill a session template: 'user' and '{user}-s-{session}' -> 'user-s-a1b2'.
        """
        value_by_name: dict[str, str] = {
            'user': proxy.username or '',
            'password': proxy.password or '',
            'session': session_id,
        }
        username, *passwords = [
            re.sub(
                pattern=r'\{(\w+)\}',
                repl=lambda found: value_by_name[found[1]],
                string=part,
            )
            for part in template.split(':', maxsplit=1)
        ]

        return proxy._replace(
            username=username,
            password=passwords[0] if passwords else proxy.password,
        )

    def _build_from_template(
        self,
        proxy: Proxy,
        template: str,
        key: str,
        is_strict: bool,
    ) -> StickyLogin:
        """
        Build a login from the session template of a proxy.
        """
        session_id: str = self._generate_session_id(
            proxy=proxy,
            key=key,
            length=STICKY_TEMPLATE_ID_LENGTH,
            characters=ascii_lowercase + digits,
        )
        filled_proxy: Proxy = self._fill_template(
            template=template,
            proxy=proxy,
            session_id=session_id,
        )

        return self._keep_longest(
            login=StickyLogin(
                state=StickyState.ACTIVE,
                proxy=filled_proxy,
                session_id=session_id,
            ),
            session_id=session_id,
            is_strict=is_strict,
        )

    def _build_from_provider(
        self,
        proxy: Proxy,
        provider: StickyProvider,
        key: str,
        is_strict: bool,
    ) -> StickyLogin:
        """
        Build a login in the format of a provider.
        """
        session_id: str = self._generate_session_id(
            proxy=proxy,
            key=key,
            length=provider.id_length,
            characters=provider.id_characters,
        )
        field_name: str = 'username'
        login_text: str = proxy.username
        if provider.is_in_password:
            field_name = 'password'
            login_text = proxy.password or ''
        changed_text: str = self._insert_session(
            provider=self._make_strict(provider) if is_strict else provider,
            login_text=login_text,
            session_id=session_id,
        )

        return StickyLogin(
            state=StickyState.ACTIVE,
            proxy=proxy._replace(**{field_name: changed_text}),
            session_id=session_id,
            provider=provider.name,
            lifetime_s=provider.lifetime_s,
            idle_limit_s=provider.idle_limit_s,
        )

    def _replace_session(
        self,
        proxy: Proxy,
        given_session: GivenSession,
        key: str,
        is_strict: bool,
    ) -> StickyLogin:
        """
        Build a login with another id in place of the given one, the rest of it stays.
        """
        provider: StickyProvider | None = given_session.provider
        length: int = len(given_session.session_id)
        characters: str = ascii_lowercase + digits
        if provider:
            length = provider.id_length
            characters = provider.id_characters
        elif given_session.session_id.isdigit():
            characters = STICKY_DIGITS
        session_id: str = self._generate_session_id(
            proxy=proxy,
            key=key,
            length=length,
            characters=characters,
        )
        login_text: str = getattr(proxy, given_session.field_name)
        changed_text: str = (
            login_text[:given_session.start]
            + session_id
            + login_text[given_session.end:]
        )

        return self._keep_longest(
            login=StickyLogin(
                state=StickyState.ACTIVE,
                proxy=proxy._replace(**{given_session.field_name: changed_text}),
                session_id=session_id,
                provider=provider.name if provider else None,
                idle_limit_s=provider.idle_limit_s if provider else None,
            ),
            session_id=session_id,
            is_strict=is_strict,
        )

    @staticmethod
    def build_on_port(proxy: Proxy, port: int) -> StickyLogin:
        """
        Build the login of a profile that has a port of a range for itself.
        """
        return StickyLogin(
            state=StickyState.ACTIVE,
            proxy=proxy.take_port(port),
            session_id=str(port),
            port=port,
        )

    @lru_cache(maxsize=4096)
    def build(
        self,
        proxy: Proxy,
        template: str | None,
        key: str,
        replaces_session: bool = False,
        is_strict: bool = True,
    ) -> StickyLogin:
        """
        Build the login of a proxy with the session id that the key gives.
        """
        if not proxy.has_auth:
            return StickyLogin(state=StickyState.NO_LOGIN, proxy=proxy)

        if template:
            return self._build_from_template(
                proxy=proxy,
                template=template,
                key=key,
                is_strict=is_strict,
            )

        given_session: GivenSession | None = self.find_given_session(proxy)
        if given_session and replaces_session:
            return self._replace_session(
                proxy=proxy,
                given_session=given_session,
                key=key,
                is_strict=is_strict,
            )

        providers: list[StickyProvider] = self._find_host_providers(proxy)
        for provider in providers:
            if self._has_own_session(provider=provider, proxy=proxy):
                own_login: StickyLogin = StickyLogin(
                    state=StickyState.OWN,
                    proxy=proxy,
                    provider=provider.name,
                    idle_limit_s=provider.idle_limit_s,
                )
                if not given_session:
                    return own_login

                return self._keep_longest(
                    login=own_login,
                    session_id=given_session.session_id,
                    is_strict=False,
                )

            if self._is_login_known(provider=provider, proxy=proxy):
                return self._build_from_provider(
                    proxy=proxy,
                    provider=provider,
                    key=key,
                    is_strict=is_strict,
                )

        return StickyLogin(
            state=StickyState.OWN if given_session else StickyState.UNKNOWN,
            proxy=proxy,
            provider=self.find_provider(proxy),
        )

    def takes_session(self, proxy: Proxy, template: str | None) -> bool:
        """
        Check if the app adds a session id to the login of a proxy.
        """
        login: StickyLogin = self.build(proxy=proxy, template=template, key='')

        return login.state is StickyState.ACTIVE

    def determine_kind(
        self,
        proxy: Proxy,
        template: str | None,
        rotate_url: str | None,
    ) -> FamilyKind:
        """
        Return how a proxy gives an exit to each of its profiles.
        """
        if proxy.last_port:
            return FamilyKind.PORTS

        if self.takes_session(proxy=proxy, template=template):
            return FamilyKind.SESSION

        if rotate_url:
            return FamilyKind.ROTATION

        return (
            FamilyKind.SESSION
            if self.find_given_session(proxy)
            else FamilyKind.SINGLE
        )

    def determine_login_id(self, proxy: Proxy, key: str) -> str:
        """
        Return the id of a complete login, another one for each session and password.
        """
        return self._generate_digest(key, proxy.url).hex()[:16]

    @staticmethod
    def describe_lifetime(lifetime_s: int | None) -> str:
        """
        Return the time of a session in words: 86400 -> 'up to 24 hours', empty when unknown.
        """
        if not lifetime_s:
            return ''

        minutes: int = lifetime_s // 60
        if minutes > 60 * 24 and minutes % (60 * 24) == 0:  # 1 day
            return f'up to {minutes // (60 * 24)} days'  # 1 day

        if minutes % 60 == 0 and minutes > 60:
            return f'up to {minutes // 60} hours'

        return f'up to {minutes} minutes'

    def describe(self, login: StickyLogin) -> str:
        """
        Return the state of a sticky login in words for the user.
        """
        if login.port:
            return STICKY_PORT_TEXT.format(
                port=login.port,
                host=login.proxy.host,
            )

        if login.state is StickyState.UNKNOWN and login.provider:
            providers: list[StickyProvider] = self._find_host_providers(
                login.proxy,
            )
            return STICKY_BAD_LOGIN_TEXT.format(
                provider=login.provider,
                docs_url=providers[-1].docs_url,
            )

        lifetime: str = self.describe_lifetime(login.lifetime_s)

        return STICKY_TEXT_BY_STATE[login.state].format(
            provider=login.provider or 'The proxy',
            host=login.proxy.host if login.proxy else None,
            lifetime=f', {lifetime}' if lifetime else '',
        )


class ExitWatcher:
    """
    Watch of the exit IP of one running browser through the login of its proxy.
    """

    def __init__(
        self,
        session: BrowserSession,
        login: StickyLogin,
        locator: GeoLocator,
        previous_geo: GeoInfo | None,
    ):
        self.session: BrowserSession = session
        self.locator: GeoLocator = locator
        self.is_replaceable: bool = login.state is StickyState.ACTIVE
        self.interval_s: float = 120.0
        if login.idle_limit_s:
            self.interval_s = min(self.interval_s, login.idle_limit_s * 2 / 3)
        self.first_interval_s: float = 10.0
        self.retry_interval_s: float = 30.0
        self.silent_after: int = 2
        self.failure_count: int = 0
        self.confirm_pauses_s: tuple[float, ...] = (0.5, 2.0)
        self.fresh_s: float = 20.0
        self.stale_s: float = 45.0
        self.doubt_s: float = 5.0
        self.hold_s: float = 10.0
        # The monotonic clock of macOS stands still while the computer sleeps.
        self.looked_at: float = time.time()
        self.is_look_wanted: asyncio.Event = asyncio.Event()
        self.is_exit_known: asyncio.Event = asyncio.Event()
        self.is_exit_known.set()
        self.on_stop: Callable[[], None] | None = None
        self.new_ip: str = ''
        self.geo: GeoInfo = session.proxy_check.geo
        self.known_geo: GeoInfo = self.geo
        version: int = ip_address(self.geo.ip).version
        self.ip_by_version: dict[int, str] = {version: self.geo.ip}
        self.last_report: ExitReport = self._generate_report(
            previous_geo or self.geo,
        )

    @property
    def plan(self) -> LaunchPlan:
        """
        Return what the browser started with.
        """
        return self.session.plan

    @property
    def pages_stopped(self) -> bool:
        """
        Check if the pages wait until a person takes the new IP.
        """
        return bool(self.new_ip)

    @property
    def report(self) -> ExitReport:
        """
        Return the report about the exit, silent after failed checks in a row.
        """
        if self.pages_stopped or self.failure_count < self.silent_after:
            return self.last_report

        text: str = f'The exit {self.geo.ip} does not answer.'
        if self.is_replaceable:
            text += ' Wait for it or take a new IP.'

        return self.last_report.model_copy(
            update={'state': ExitState.SILENT, 'text': text},
        )

    @staticmethod
    def describe_exit(geo: GeoInfo) -> ExitReport:
        """
        Describe an exit without a change.
        """
        return ExitReport(
            state=ExitState.SAME,
            ip=geo.ip,
            country_code=geo.country_code,
            timezone=geo.timezone,
            city=geo.city,
            checked_at=geo.checked_at,
            text=f'Exit IP {geo.ip} ({geo.country_code}).',
        )

    def _generate_warnings(self) -> list[str]:
        """
        Generate the warnings about what the browser took from its exit at the start.
        """
        warnings: list[str] = []
        profile: Profile = self.plan.profile
        if not profile.timezone and self.plan.timezone != self.geo.timezone:
            warnings.append(
                f'Sites still see the timezone {self.plan.timezone}, '
                f'the new IP is in {self.geo.timezone}.',
            )
        languages: list[str] = GeoLocator.determine_languages(
            country_code=self.geo.country_code,
            language=profile.language,
        )
        if self.plan.languages != languages:
            warnings.append(
                f'Sites still see the language {self.plan.languages[0]}, '
                f'the usual one of the new IP is {languages[0]}.',
            )
        is_webrtc_fixed: bool = (
            profile.browser is BrowserKind.ABS
            and self.plan.webrtc_ip is not None
            and not self.plan.proxied_udp
        )
        if is_webrtc_fixed and self.plan.webrtc_ip != self.geo.ip:
            warnings.append(f'WebRTC still shows the old IP {self.plan.webrtc_ip}.')

        return warnings

    def _generate_report(self, previous_geo: GeoInfo) -> ExitReport:
        """
        Generate the report about the current exit and the one before it.
        """
        report: ExitReport = self.describe_exit(self.geo)
        if previous_geo.ip == self.geo.ip:
            return report

        warnings: list[str] = self._generate_warnings()
        stop_text: str = ' Pages are stopped.' if self.pages_stopped else ''
        changes: dict[str, object] = {
            'state': ExitState.CHANGED,
            'previous_ip': previous_geo.ip,
            'previous_country_code': previous_geo.country_code,
            'changed_at': utc_now(),
            'text': (
                f'The exit IP changed: {previous_geo.ip} ({previous_geo.country_code}) → '
                f'{self.geo.ip} ({self.geo.country_code}).{stop_text}'
            ),
            'warnings': warnings,
            'needs_restart': bool(warnings),
            'pages_stopped': self.pages_stopped,
        }

        return report.model_copy(update=changes)

    async def _move_position(self):
        """
        Give sites the position of the new exit when nothing else in the browser contradicts it.
        """
        is_movable: bool = (
            self.plan.geolocation is not None
            and self.plan.profile.browser is not BrowserKind.ABS
            and self.geo.latitude is not None
            and self.geo.longitude is not None
        )
        if not is_movable or self.last_report.needs_restart:
            return

        try:
            await self.session.context.set_geolocation(
                {
                    'latitude': self.geo.latitude,
                    'longitude': self.geo.longitude,
                },
            )

        except PlaywrightError as error:
            logger.warning(
                'Position of the browser not changed',
                profile=self.plan.profile.name,
                error=str(error),
            )

    async def _request_exit_ip(self) -> str:
        """
        Fetch the exit IP in turn with the pages, which can keep a slow home busy.
        """
        relay: SocksRelay | None = self.session.relay
        if not relay or not relay.queue:
            return await self.locator.get_exit_ip(self.plan.proxy)

        async with relay.queue.places:
            return await self.locator.get_exit_ip(self.plan.proxy)

    def _is_known(self, exit_ip: str) -> bool:
        """
        Check if an IP is the one that pages use.
        """
        # An exit with both shows its IPv4 to one site and its IPv6 to another.
        version: int = ip_address(exit_ip).version

        return self.ip_by_version.setdefault(version, exit_ip) == exit_ip

    async def _is_moved(self) -> bool:
        """
        Check with more looks that the exit is another one.
        """
        # A gateway sends single connections of a busy home through another home.
        for pause_s in self.confirm_pauses_s:
            await asyncio.sleep(pause_s)
            if self._is_known(await self._request_exit_ip()):
                return False

        return True

    async def _use_exit(self, exit_ip: str):
        """
        Give the pages a new exit.
        """
        previous_geo: GeoInfo = self.known_geo
        self.new_ip = ''
        self.known_geo = self.geo
        self.ip_by_version = {ip_address(exit_ip).version: exit_ip}
        self.last_report = self._generate_report(previous_geo)
        await self._move_position()

    async def accept_exit(self):
        """
        Let the pages go on with the new exit IP.
        """
        if self.pages_stopped:
            await self._use_exit(self.new_ip)

    async def _compare_exit(self, exit_ip: str) -> bool:
        """
        Compare an exit IP with the known one and return True when there is news.
        """
        if self._is_known(exit_ip):
            is_back: bool = self.pages_stopped
            if is_back:
                self.new_ip = ''
                self.geo = self.known_geo
                self.last_report = self.describe_exit(self.geo)

            return is_back

        self.is_exit_known.clear()
        if exit_ip == self.new_ip or not await self._is_moved():
            return False

        geo: GeoInfo = await self.locator.get_geo(self.plan.proxy)
        if geo.ip == self.known_geo.ip:
            return False

        self.geo = geo
        if not self.on_stop:
            await self._use_exit(exit_ip)
            return True

        self.new_ip = exit_ip
        self.last_report = self._generate_report(self.known_geo)
        self.session.relay.close_tunnels()
        self.on_stop()

        return True

    async def check(self) -> bool:
        """
        Check the exit IP once and return True when there is news for the user.
        """
        was_silent: bool = self.failure_count >= self.silent_after
        try:
            exit_ip: str = await self._request_exit_ip()
            is_changed: bool = await self._compare_exit(exit_ip)

        except GeoLookupError:
            self.failure_count += 1
            return self.failure_count == self.silent_after

        finally:
            self.looked_at = time.time()
            self.is_look_wanted.clear()
            self.is_exit_known.set()

        self.failure_count = 0
        self.last_report = self.last_report.model_copy(
            update={'checked_at': utc_now()},
        )

        return is_changed or was_silent

    async def _allow_tunnel(self) -> bool:
        """
        Check that a new connection of the browser goes out through the known exit.
        """
        age_s: float = time.time() - self.looked_at
        if age_s > self.fresh_s:
            self.is_look_wanted.set()
        if age_s > self.stale_s and not self.failure_count:
            self.is_exit_known.clear()
        if not self.pages_stopped:
            try:
                async with asyncio.timeout(self.hold_s):
                    await self.is_exit_known.wait()

            except TimeoutError:
                logger.debug('Exit IP not known in time', profile=self.plan.profile.name)

        return not self.pages_stopped

    def _raise_doubt(self):
        """
        Look at the exit soon after the proxy has refused a connection of the browser.
        """
        if time.time() - self.looked_at > self.doubt_s:
            self.is_look_wanted.set()

    def guard_pages(self, on_stop: Callable[[], None]):
        """
        Stop the pages when the provider gives another IP, until a person takes it.
        """
        self.on_stop = on_stop
        self.session.relay.allow_tunnel = self._allow_tunnel
        self.session.relay.on_doubt = self._raise_doubt

    async def watch_worker(self, on_news: Callable[['ExitWatcher'], None]):
        """
        Check the exit IP until the browser closes.
        """
        interval_s: float = min(self.interval_s, self.first_interval_s)
        while not self.session.closed.is_set():
            try:
                async with asyncio.timeout(interval_s):
                    await self.is_look_wanted.wait()

            except TimeoutError:
                pass

            interval_s = self.interval_s
            try:
                if await self.check():
                    on_news(self)

            except Exception:
                logger.exception('Exit IP check failed', profile=self.plan.profile.name)
                continue

            if self.failure_count or self.pages_stopped:
                interval_s = min(self.interval_s, self.retry_interval_s)


class SteadySearch:
    """
    Search for a session whose home opens several connections before its gateway gives them away.
    """

    def __init__(self, locator: GeoLocator):
        self.locator: GeoLocator = locator
        self.max_probed: int = 5
        self.found_logins: set[Proxy] = set()

    async def _count_flaws(
        self,
        login: Proxy,
        timeout_s: float,
        is_taken: Callable[[str], bool],
    ) -> tuple[int, int]:
        """
        Count the other and the taken exit IPs of a session, then its slow connections.
        """
        probe: ExitProbe = await self.locator.probe_exit(
            proxy=login,
            timeout_s=timeout_s,
        )
        taken_count: int = sum(map(is_taken, probe.ips))

        return abs(len(probe.ips) - 1) + taken_count, probe.missing_count

    async def find_key(
        self,
        sticky_key: str,
        draw_key: Callable[[], str],
        generate_login: Callable[[str], Proxy],
        is_taken: Callable[[str], bool],
    ) -> str:
        """
        Return the first key without flaws, else the best one of five.
        """
        login: Proxy = generate_login(sticky_key)
        reroute_after_s: float | None = SocksRelay.find_reroute_time(login.host)
        if not reroute_after_s or login in self.found_logins:
            return sticky_key

        key_by_flaws: dict[tuple[int, int], str] = {}
        drawn_key: str = sticky_key
        for _ in range(self.max_probed):
            try:
                flaws: tuple[int, int] = await self._count_flaws(
                    login=generate_login(drawn_key),
                    timeout_s=reroute_after_s,
                    is_taken=is_taken,
                )

            except GeoLookupError as error:
                logger.debug('New session not probed', error=str(error))
                return sticky_key

            key_by_flaws.setdefault(flaws, drawn_key)
            if not any(flaws):
                break

            drawn_key = draw_key()

        best_key: str = key_by_flaws[min(key_by_flaws)]
        self.found_logins.add(generate_login(best_key))

        return best_key


class StickySessions:
    """
    Sticky sessions of profiles with their logins, last exits and watchers.
    """

    def __init__(self, store: Store, locator: GeoLocator):
        self.store: Store = store
        self.locator: GeoLocator = locator
        self.builder: StickyLoginBuilder = StickyLoginBuilder()
        self.watcher_by_id: dict[str, ExitWatcher] = {}
        self.task_by_id: dict[str, asyncio.Task] = {}
        self.search: SteadySearch = SteadySearch(locator)

    def check_template(self, template: str):
        """
        Check a session template before it is saved.
        """
        self.builder.check_template(template)

    def describe_proxy(self, entry: ProxyEntry) -> str:
        """
        Return the label of a proxy, else its address without the login.
        """
        return entry.label or self.store.parse_proxy(entry).server

    def determine_kind(self, entry: ProxyEntry) -> FamilyKind:
        """
        Return how a saved proxy gives an exit to each of its profiles.
        """
        return self.builder.determine_kind(
            proxy=self.store.parse_proxy(entry),
            template=entry.sticky_template,
            rotate_url=entry.rotate_url,
        )

    def takes_session(self, entry: ProxyEntry) -> bool:
        """
        Check if the app adds a session id to the login of a saved proxy, else it has no choice.
        """
        proxy: Proxy = self.store.parse_proxy(entry)
        if proxy.last_port:
            return False

        return self.builder.takes_session(
            proxy=proxy,
            template=entry.sticky_template,
        )

    def find_provider(self, entry: ProxyEntry) -> str | None:
        """
        Find the name of the provider of a saved proxy by its host.
        """
        return self.builder.find_provider(self.store.parse_proxy(entry))

    def _list_neighbours(self, profile: Profile) -> list[Profile]:
        """
        Return the other profiles of the proxy of a profile.
        """
        return [
            other
            for other in self.store.list_profiles()
            if other.proxy_id == profile.proxy_id
            and other.profile_id != profile.profile_id
        ]

    def _find_next_port(
        self,
        profile: Profile,
        spent_ports: set[int],
    ) -> int | None:
        """
        Find the port that a profile would get now, without a look at other processes.
        """
        entry: ProxyEntry = self.store.get_proxy(profile.proxy_id)
        free_ports: FreePorts = FreePorts(
            entry=entry,
            ports=self.store.parse_proxy(entry).ports,
            port_by_profile={
                other.profile_id: other.proxy_port
                for other in self._list_neighbours(profile)
                if other.proxy_port
            },
        )

        return free_ports.find_next(spent_ports)

    def has_other_port(self, profile: Profile) -> bool:
        """
        Check that a range has a free port besides the one of a profile.
        """
        port: int | None = self._find_next_port(
            profile=profile,
            spent_ports={profile.proxy_port or 0},
        )

        return port is not None

    def _determine_port_login(
        self,
        profile: Profile,
        proxy: Proxy,
    ) -> StickyLogin:
        """
        Return the login on the port of a profile, or on the one that it would get.
        """
        port: int | None = profile.proxy_port
        if port not in proxy.ports:
            port = self._find_next_port(profile=profile, spent_ports=set())
        if port is None:
            return StickyLogin(
                state=StickyState.FULL,
                proxy=proxy.take_port(proxy.port),
            )

        return self.builder.build_on_port(proxy=proxy, port=port)

    def determine_login(self, profile: Profile) -> StickyLogin:
        """
        Return the proxy login that a profile starts with.
        """
        entry: ProxyEntry | None = self.store.proxy_by_id.get(
            profile.proxy_id or '',
        )
        if not entry:
            return StickyLogin(state=StickyState.NO_PROXY)

        proxy: Proxy = self.store.parse_proxy(entry)
        if proxy.last_port:
            return self._determine_port_login(profile=profile, proxy=proxy)

        if not profile.sticky_session:
            return StickyLogin(state=StickyState.OFF, proxy=proxy)

        login: StickyLogin = self.builder.build(
            proxy=proxy,
            template=entry.sticky_template,
            key=profile.sticky_key,
            replaces_session=profile.replaces_session,
            is_strict=False,
        )
        # Another form of a login can be another session: the profile keeps the one with its IP.
        if self.find_exit(profile=profile, login=login):
            return login

        return self.builder.build(
            proxy=proxy,
            template=entry.sticky_template,
            key=profile.sticky_key,
            replaces_session=profile.replaces_session,
        )

    def is_login_given(self, profile: Profile) -> bool:
        """
        Check if a profile goes out with the session id that the login of its proxy had already.
        """
        entry: ProxyEntry = self.store.get_proxy(profile.proxy_id)
        login: StickyLogin = self.builder.build(
            proxy=self.store.parse_proxy(entry),
            template=entry.sticky_template,
            key=profile.sticky_key,
            replaces_session=profile.replaces_session,
        )

        return login.state is StickyState.OWN

    def keeps_ip(self, profile: Profile) -> bool:
        """
        Check if a profile goes out with a session id or a port that keeps its exit IP.
        """
        login: StickyLogin = self.determine_login(profile)
        if login.state is StickyState.NO_PROXY:
            return False

        return login.state is StickyState.ACTIVE or self.is_login_given(profile)

    def is_login_taken(self, profile: Profile) -> bool:
        """
        Check if another profile goes out with the login of the proxy as it is saved.
        """
        return any(
            self.determine_login(other).state is not StickyState.ACTIVE
            for other in self._list_neighbours(profile)
        )

    def determine_switches(
        self,
        profile: Profile,
        keep_one_ip: bool,
    ) -> dict[str, bool]:
        """
        Return the switches of a profile that gets its proxy in the window of the app.
        """
        entry: ProxyEntry = self.store.get_proxy(profile.proxy_id)
        if self.takes_session(entry):
            return {'sticky_session': keep_one_ip, 'replaces_session': False}

        is_given: bool = self.determine_kind(entry) is FamilyKind.SESSION

        return {
            'sticky_session': is_given,
            'replaces_session': is_given and self.is_login_taken(profile),
        }

    def save_template(self, profile: Profile, template: str | None):
        """
        Save the session template of the proxy of a profile, None takes it away.
        """
        if template:
            self.check_template(template)
        if self.determine_login(profile).state is StickyState.NO_PROXY:
            raise StickySessionError('The profile has no proxy for a template')

        self.store.update_proxy(
            proxy_id=profile.proxy_id,
            changes={'sticky_template': template or None},
        )

    def find_exit(
        self,
        profile: Profile,
        login: StickyLogin,
    ) -> StickyExit | None:
        """
        Return the last exit of a profile when it came from the same login.
        """
        if not login.proxy or not profile.sticky_exit:
            return None

        login_id: str = self.builder.determine_login_id(
            proxy=login.proxy,
            key=profile.sticky_key,
        )
        if profile.sticky_exit.login_id != login_id:
            return None

        return profile.sticky_exit

    def _find_last_geo(
        self,
        profile: Profile,
        login: StickyLogin,
    ) -> GeoInfo | None:
        """
        Return the last exit of a sticky profile when it came from the same login.
        """
        last_exit: StickyExit | None = self.find_exit(
            profile=profile,
            login=login,
        )
        if login.state is StickyState.OFF or not last_exit:
            return None

        return last_exit.geo

    def find_holder(self, profile: Profile, exit_ip: str) -> Profile | None:
        """
        Return another profile of the same proxy whose last exit has this IP.
        """
        for other in self._list_neighbours(profile):
            last_exit: StickyExit | None = other.sticky_exit
            if (
                    not last_exit
                    or not last_exit.geo
                    or last_exit.geo.ip != exit_ip
            ):
                continue

            if self.find_exit(profile=other, login=self.determine_login(other)):
                return other

        return None

    def determine_proxy(
        self,
        profile: Profile,
    ) -> tuple[Proxy | None, GeoInfo | None]:
        """
        Return the proxy that a profile starts with and the last known location of its exit.
        """
        if not profile.proxy_id:
            return None, None

        entry: ProxyEntry = self.store.get_proxy(profile.proxy_id)
        login: StickyLogin = self.determine_login(profile)
        last_geo: GeoInfo | None = self._find_last_geo(
            profile=profile,
            login=login,
        )
        is_shared: bool = login.state is not StickyState.ACTIVE
        if not last_geo and is_shared and entry.check:
            last_geo = entry.check.geo

        return login.proxy, last_geo

    def _save_claim(self, profile: Profile) -> Profile:
        """
        Save the proxy, the switch, the session key and the port of a profile when they changed.
        """
        saved_profile: Profile = self.store.get_profile(profile.profile_id)
        saved_claim: dict[str, object] = saved_profile.model_dump(
            include=EXIT_CLAIM_FIELDS,
        )
        claim: dict[str, object] = {
            field_name: value
            for field_name, value in profile.model_dump(
                include=EXIT_CLAIM_FIELDS,
            ).items()
            if value != saved_claim[field_name]
        }
        if not claim:
            return saved_profile

        return self.store.update_profile(
            profile_id=profile.profile_id,
            changes=claim,
        )

    def _is_exit_own(self, profile: Profile, login: StickyLogin) -> bool:
        """
        Check that no other profile has the session id or the port, or that only this one used it.
        """
        sharers: list[Profile] = [
            other
            for other in self._list_neighbours(profile)
            if (
                other.proxy_port == login.port
                if login.port
                else self.determine_login(other).session_id == login.session_id
            )
        ]
        if not sharers:
            return True

        if not self._find_last_geo(profile=profile, login=login):
            return False

        return not any(
            self._find_last_geo(
                profile=other,
                login=self.determine_login(other),
            )
            for other in sharers
        )

    def draw_key(self, profile: Profile) -> str:
        """
        Return a new key that gives a session id no other profile of the proxy has.
        """
        session_ids: set[str] = {
            self.determine_login(other).session_id
            for other in self._list_neighbours(profile)
        }
        # A proxy of Webshare has 6561 session ids: a new key gives a taken one now and then.
        for _ in range(100):
            sticky_key: str = generate_sticky_key()
            login: StickyLogin = self.determine_login(
                profile.model_copy(update={'sticky_key': sticky_key}),
            )
            if login.session_id not in session_ids:
                break

        return sticky_key

    def _find_last_port(
        self,
        profile: Profile,
        proxy: Proxy,
        free_ports: FreePorts,
    ) -> int | None:
        """
        Find the port that a profile had before it left the proxy, when it is still free.
        """
        if not profile.sticky_exit:
            return None

        for port in proxy.ports:
            last_exit: StickyExit | None = self.find_exit(
                profile=profile,
                login=self.builder.build_on_port(proxy=proxy, port=port),
            )
            if last_exit and free_ports.is_free(
                    port=port,
                    profile_id=profile.profile_id,
            ):
                return port

        return None

    def _take_port(
        self,
        profile: Profile,
        proxy: Proxy,
        free_ports: FreePorts,
    ) -> Profile:
        """
        Save a profile with the port that it had, else with the next free one.
        """
        port: int | None = None
        if not profile.proxy_port:
            port = self._find_last_port(
                profile=profile,
                proxy=proxy,
                free_ports=free_ports,
            )
        port = port or free_ports.draw(spent_ports=set())
        if port is None:
            raise ProxyPortsTakenError(
                STICKY_TEXT_BY_STATE[StickyState.FULL].format(host=proxy.host),
            )

        free_ports.port_by_profile[profile.profile_id] = port

        return self._save_claim(profile.model_copy(update={'proxy_port': port}))

    def claim_ports(self, profiles: list[Profile]) -> list[Profile]:
        """
        Save profiles of one range with a port for each.
        """
        proxy_id: str = profiles[0].proxy_id
        proxy: Proxy = self.store.parse_proxy(self.store.get_proxy(proxy_id))
        with self.store.lock_ports(proxy_id) as free_ports:
            return [
                self._take_port(
                    profile=profile,
                    proxy=proxy,
                    free_ports=free_ports,
                )
                for profile in profiles
            ]

    def claim_session(self, profile: Profile) -> Profile:
        """
        Save a profile with a session id or a port that no other profile of its proxy has.
        """
        login: StickyLogin = self.determine_login(profile)
        is_port_missing: bool = login.state is StickyState.FULL or (
            login.port is not None
            and login.port != profile.proxy_port
        )
        if is_port_missing:
            return self.claim_ports([profile])[0]

        is_kept: bool = (
            login.state is not StickyState.ACTIVE
            or self._is_exit_own(profile=profile, login=login)
        )
        if is_kept:
            return self._save_claim(profile)

        if login.port:
            return self.claim_ports([profile])[0]

        return self._save_claim(
            profile.model_copy(update={'sticky_key': self.draw_key(profile)}),
        )

    def is_new_session(self, profile: Profile) -> bool:
        """
        Check that a profile has a session id of the app and has not seen its exit yet.
        """
        login: StickyLogin = self.determine_login(profile)

        return (
            login.state is StickyState.ACTIVE
            and login.port is None
            and not self.find_exit(profile=profile, login=login)
        )

    async def find_steady_session(self, profile: Profile) -> Profile:
        """
        Return a profile whose new session has a home that is faster than the gateway.
        """
        if not self.is_new_session(profile):
            return profile

        sticky_key: str = await self.search.find_key(
            sticky_key=profile.sticky_key,
            draw_key=partial(self.draw_key, profile),
            generate_login=lambda key: self.determine_login(
                profile.model_copy(update={'sticky_key': key}),
            ).proxy,
            is_taken=lambda exit_ip: bool(
                self.find_holder(profile=profile, exit_ip=exit_ip),
            ),
        )
        if sticky_key == profile.sticky_key:
            return profile

        return profile.model_copy(update={'sticky_key': sticky_key})

    def generate_exit(
        self,
        profile: Profile,
        login: StickyLogin,
        check: ProxyCheck,
    ) -> StickyExit:
        """
        Generate the exit that a login of a profile has after a check, or why it does not answer.
        """
        last_exit: StickyExit = profile.sticky_exit or StickyExit(login_id='')
        new_exit: StickyExit = StickyExit(
            login_id=self.builder.determine_login_id(
                proxy=login.proxy,
                key=profile.sticky_key,
            ),
            geo=check.geo,
            ip_changes=check.ip_changes,
            changed_at=last_exit.changed_at,
        )
        if not check.is_ok:
            known_exit: StickyExit | None = self.find_exit(
                profile=profile,
                login=login,
            )
            new_exit.geo = known_exit.geo if known_exit else None
            new_exit.failed_at = check.checked_at
            new_exit.error = check.error
        elif last_exit.geo and last_exit.geo.ip != check.geo.ip:
            new_exit.changed_at = utc_now()

        return new_exit

    def save_check(self, profile_id: str, proxy: Proxy, check: ProxyCheck):
        """
        Save a check of a login, to the proxy too when other profiles share the login.
        """
        profile: Profile | None = self.store.profile_by_id.get(profile_id)
        if not profile:
            return

        login: StickyLogin = self.determine_login(profile)
        # Workaround: a new IP during the check, the result is of the login before it.
        if login.proxy != proxy:
            return

        known_exit: StickyExit | None = self.find_exit(
            profile=profile,
            login=login,
        )
        if login.state is not StickyState.ACTIVE:
            check = self.store.save_proxy_check(
                proxy_id=profile.proxy_id,
                check=check,
            ).check
        elif check.ip_changes is None and known_exit:
            check = check.model_copy(
                update={'ip_changes': known_exit.ip_changes},
            )
        new_exit: StickyExit = self.generate_exit(
            profile=profile,
            login=login,
            check=check,
        )
        self.store.update_profile(
            profile_id=profile_id,
            changes={'sticky_exit': new_exit},
        )

    def _save_trial(
        self,
        profile: Profile,
        login: StickyLogin,
        changes: dict[str, object],
    ) -> bool:
        """
        Save what a trial changed, False when the profile got another login meanwhile.
        """
        saved_profile: Profile | None = self.store.profile_by_id.get(
            profile.profile_id,
        )
        if not saved_profile or self.determine_login(saved_profile) != login:
            return False

        self.store.update_profile(
            profile_id=profile.profile_id,
            changes=changes,
        )

        return True

    async def claim_steady_session(self, profile: Profile) -> Profile:
        """
        Save a profile with a session of its own, a new one after a probe of its home.
        """
        profile = self.claim_session(profile)
        draft: Profile = await self.find_steady_session(profile)
        if draft is not profile:
            self._save_trial(
                profile=profile,
                login=self.determine_login(profile),
                changes={'sticky_key': draft.sticky_key},
            )

        return self.store.profile_by_id.get(profile.profile_id, draft)

    async def check(self, profile: Profile) -> ProxyCheck:
        """
        Check the proxy through the login of a profile and save the result of a saved one.
        """
        login: StickyLogin = self.determine_login(profile)
        saved_profile: Profile | None = self.store.profile_by_id.get(
            profile.profile_id,
        )
        if saved_profile and self.determine_login(saved_profile) == login:
            try:
                login = self.determine_login(
                    await self.claim_steady_session(saved_profile),
                )

            except ProxyPortsTakenError as error:
                return ProxyCheck(is_ok=False, error=str(error))

        if login.state in (StickyState.NO_PROXY, StickyState.FULL):
            return ProxyCheck(is_ok=False, error=self.builder.describe(login))

        check: ProxyCheck = await self.locator.watch_proxy(login.proxy)
        self.save_check(
            profile_id=profile.profile_id,
            proxy=login.proxy,
            check=check,
        )

        return check

    async def try_session(self, profile: Profile) -> SessionTrial:
        """
        Check a login with a session id, then the pasted one when the provider refuses it.
        """
        is_saved: bool = profile.profile_id in self.store.profile_by_id
        changes: dict[str, object] = {}
        steady: Profile = await self.find_steady_session(profile)
        if steady is not profile:
            changes = {'sticky_key': steady.sticky_key}
            if is_saved and not self._save_trial(
                    profile=profile,
                    login=self.determine_login(profile),
                    changes=changes,
            ):
                steady, changes = profile, {}
        profile = steady
        first_login: StickyLogin = self.determine_login(profile)
        check: ProxyCheck = await self.check(profile)
        is_session: bool = (
            first_login.state is StickyState.ACTIVE
            and first_login.port is None
        )
        if not is_session or check.failure not in SESSION_REFUSALS:
            if changes:
                changes['sticky_exit'] = self.generate_exit(
                    profile=profile,
                    login=first_login,
                    check=check,
                )

            return SessionTrial(check=check, changes=changes, is_refused=False)

        plain_switches: dict[str, bool] = {
            'sticky_session': not self.takes_session(
                self.store.get_proxy(profile.proxy_id),
            ),
            'replaces_session': False,
        }
        drafts: list[dict[str, object]] = [plain_switches]
        # ProxyEmpire: a wrong id and a session whose device is gone give the same SOCKS error.
        if check.failure is ExitFailure.DEAD:
            drafts.insert(0, {'sticky_key': self.draw_key(profile)})
        for draft_changes in drafts:
            draft: Profile = profile.model_copy(update=draft_changes)
            login: StickyLogin = self.determine_login(draft)
            next_check: ProxyCheck = await self.locator.watch_proxy(login.proxy)
            if not next_check.is_ok:
                continue

            changes |= draft_changes
            changes['sticky_exit'] = self.generate_exit(
                profile=draft,
                login=login,
                check=next_check,
            )
            if is_saved and not self._save_trial(
                    profile=profile,
                    login=first_login,
                    changes=changes,
            ):
                break

            return SessionTrial(
                check=next_check,
                changes=changes,
                is_refused='sticky_session' in changes,
            )

        return SessionTrial(check=check, changes={}, is_refused=False)

    def describe(self, profile: Profile) -> StickyStatus:
        """
        Describe the sticky session of a profile without a request.
        """
        login: StickyLogin = self.determine_login(profile)
        last_geo: GeoInfo | None = self._find_last_geo(
            profile=profile,
            login=login,
        )
        last_exit: ExitReport | None = None
        if last_geo:
            last_exit = ExitWatcher.describe_exit(last_geo)
        current_exit: ExitReport | None = last_exit
        is_pending: bool = False
        watcher: ExitWatcher | None = self.watcher_by_id.get(profile.profile_id)
        if watcher:
            current_exit = watcher.report
            is_pending = watcher.plan.proxy != login.proxy

        return StickyStatus(
            enabled=profile.sticky_session,
            state=login.state,
            provider=login.provider,
            lifetime_s=login.lifetime_s,
            text=self.builder.describe(login),
            current_exit=current_exit,
            is_pending=is_pending,
            next_exit=last_exit if is_pending else None,
        )

    def _tell_news(
        self,
        on_news: Callable[[str, str], None],
        watcher: ExitWatcher,
    ):
        """
        Save the exit of a running browser after a change and tell the listener.
        """
        profile: Profile = watcher.plan.profile
        report: ExitReport = watcher.report
        logger.warning('Exit IP news', profile=profile.name, news=report.text)
        if report.state is not ExitState.SILENT and not report.pages_stopped:
            self.save_check(
                profile_id=profile.profile_id,
                proxy=watcher.plan.proxy,
                check=watcher.session.proxy_check.model_copy(
                    update={'geo': watcher.geo, 'checked_at': utc_now()},
                ),
            )
        on_news(profile.profile_id, report.text)

    def start_watch(
        self,
        session: BrowserSession,
        on_news: Callable[[str, str], None],
    ):
        """
        Watch the exit IP of a started profile and call on_news(profile_id, text) on a change.
        """
        profile: Profile = session.profile
        if not session.proxy_check:
            return

        login: StickyLogin = self.determine_login(profile)
        watcher: ExitWatcher = ExitWatcher(
            session=session,
            login=login,
            locator=self.locator,
            previous_geo=self._find_last_geo(profile=profile, login=login),
        )
        self.watcher_by_id[profile.profile_id] = watcher
        if login.state is StickyState.OFF:
            return

        if login.state in (StickyState.UNKNOWN, StickyState.NO_LOGIN):
            logger.warning(
                'No sticky session',
                profile=profile.name,
                reason=self.builder.describe(login),
            )
        if watcher.report.state is ExitState.CHANGED:
            logger.warning(
                'Exit IP news',
                profile=profile.name,
                news=watcher.report.text,
            )
        self.task_by_id[profile.profile_id] = asyncio.create_task(
            watcher.watch_worker(partial(self._tell_news, on_news)),
        )

    def guard_pages(self, session: BrowserSession, on_stop: Callable[[], None]):
        """
        Stop the pages of a profile that keeps one IP when the provider changes it.
        """
        profile: Profile = session.profile
        is_own: bool = profile.sticky_session or bool(profile.proxy_port)
        if is_own and session.relay and self.keeps_ip(profile):
            self.watcher_by_id[profile.profile_id].guard_pages(on_stop)

    async def accept_exit(self, profile_id: str, on_news: Callable[[str, str], None]):
        """
        Let the stopped pages of a running profile go on with its new exit IP.
        """
        watcher: ExitWatcher | None = self.watcher_by_id.get(profile_id)
        if watcher and watcher.pages_stopped:
            await watcher.accept_exit()
            self._tell_news(on_news=on_news, watcher=watcher)

    def stop_watch(self, profile_id: str):
        """
        Stop the watch of a profile whose browser closes.
        """
        self.watcher_by_id.pop(profile_id, None)
        task: asyncio.Task | None = self.task_by_id.pop(profile_id, None)
        if task:
            task.cancel()
