from typing import Annotated

from fastapi import APIRouter, Query, Request, Response
from pydantic import JsonValue

from antidetect.browser import ChromeSetup
from antidetect.cookie_files import CookieFileParser, CookieFileWriter
from antidetect.gui.api_constants import (
    API_TITLE_BY_LINE,
    COMMON_ERROR_CODES,
    COOKIE_ERROR_CODES,
    FONT_TABLE_KEYS,
    HISTORY_ERROR_CODES,
    HISTORY_FILE_BODY,
    HISTORY_FORM_TEXT,
    MEDIA_TYPE_BY_COOKIE_FORMAT,
    NO_STORE_HEADERS,
    START_DESCRIPTION,
    START_ERROR_CODES,
    WRITE_ERROR_CODES,
)
from antidetect.gui.api_errors import ApiError, ApiRoute, ErrorTranslator
from antidetect.gui.api_structures import (
    CloneProfileRequest,
    CreateProfileRequest,
    DeletedProfile,
    ErrorCode,
    IdentityLine,
    IdentityNote,
    NewProfileName,
    ProfileIdentity,
    ProfileReference,
    ProfileSettings,
    ProfileSummary,
    PutProfileRequest,
    SaveCookiesRequest,
    SiteName,
    UpdateProfileRequest,
)
from antidetect.gui.fingerprint import FingerprintSummarizer
from antidetect.gui.language import LANGUAGE
from antidetect.gui.structures import FingerprintSummary
from antidetect.launcher import BrowserSession
from antidetect.manager import ProfileManager, RuntimeState
from antidetect.profile_color import ProfileColors
from antidetect.profile_writer import ProfileWriter
from antidetect.store import Store
from antidetect.structures import (
    CookieFormat,
    ExitChange,
    HeadlessMode,
    HistoryEvent,
    LaunchPlan,
    ParsedCookies,
    ParsedVisits,
    Profile,
    ProfileCheck,
    ProfileCookies,
    ProfileStatus,
    ProxyEntry,
    SavedCookies,
    SavedVisits,
    StickyStatus,
    StickyUpdate,
    StorageState,
    WindowSize,
)
from antidetect.visit_files import VisitFileParser
from antidetect.warm_up.service import WarmUpService


class ProfileRoutes:
    """
    REST routes of profiles.
    """

    def __init__(self, manager: ProfileManager, warm_up: WarmUpService):
        self.manager: ProfileManager = manager
        self.warm_up: WarmUpService = warm_up
        self.store: Store = manager.store
        self.writer: ProfileWriter = manager.writer
        self.summarizer: FingerprintSummarizer = FingerprintSummarizer(manager)

    @staticmethod
    def _generate_connect_url(request: Request, profile: Profile) -> str:
        """
        Generate the relay address on the host that the caller has reached.
        """
        scheme: str = 'wss' if request.url.scheme == 'https' else 'ws'

        return f'{scheme}://{request.url.netloc}/cdp/{profile.profile_id}'

    def _generate_settings(self, profile: Profile) -> ProfileSettings:
        """
        Generate the saved settings of a profile under the names that PATCH takes.
        """
        window: WindowSize | None = None
        if profile.window_width and profile.window_height:
            window = WindowSize.model_construct(
                width=profile.window_width,
                height=profile.window_height,
            )

        fields: dict[str, object] = profile.model_dump(
            include=set(ProfileSettings.model_fields),
        )
        if profile.extensions_left_out is not None:
            fields['extension_names'] = [
                folder.name
                for folder in self.store.list_loaded_folders(profile)
            ]

        return ProfileSettings.model_construct(**fields, window=window)

    def _find_proxy_address(self, profile: Profile) -> str | None:
        """
        Return the address of the proxy of a profile without its password.
        """
        entry: ProxyEntry | None = self.store.proxy_by_id.get(
            profile.proxy_id or '',
        )

        return self.store.parse_proxy(entry).masked if entry else None

    def generate_summary(
        self,
        profile: Profile,
        request: Request,
    ) -> ProfileSummary:
        """
        Generate the API view of a profile.
        """
        state: RuntimeState = self.manager.determine_state(profile.profile_id)
        session: BrowserSession | None = state.session
        headless: HeadlessMode | None = None
        exit_ip: str | None = None
        cdp_url: str | None = None
        if session:
            headless = 'virtual' if session.display else session.plan.headless
            cdp_url = session.cdp_url
        if session and session.proxy_check and session.proxy_check.geo:
            exit_ip = session.proxy_check.geo.ip
        connect_url: str = self._generate_connect_url(
            request=request,
            profile=profile,
        )

        return ProfileSummary(
            profile_id=profile.profile_id,
            name=profile.name,
            browser=profile.browser,
            tags=profile.tags,
            color=ProfileColors().determine_name(profile),
            os=profile.fingerprint_platform,
            device=profile.device,
            seed=profile.seed,
            status=state.status,
            error=state.error or None,
            connect_url=connect_url if cdp_url else None,
            cdp_path=f'/cdp/{profile.profile_id}' if cdp_url else None,
            cdp_url=cdp_url,
            headless=headless,
            warnings=session.warnings if session else [],
            needs_restart=self.manager.is_restart_needed(profile),
            exit_ip=exit_ip,
            timezone=session.plan.timezone if session else None,
            proxy=self._find_proxy_address(profile),
            proxy_id=profile.proxy_id,
            settings=self._generate_settings(profile),
            throwaway=profile.throwaway,
            created_at=profile.created_at,
            last_started_at=profile.last_started_at,
        )

    async def list_profiles(
        self,
        request: Request,
        status: Annotated[
            list[ProfileStatus],
            Query(description='Only profiles in this state, or in one of several.'),
        ] = [],
        tag: Annotated[
            list[str],
            Query(description='Only profiles with this tag, or with all of several.'),
        ] = [],
    ) -> list[ProfileSummary]:
        """
        Return all profiles, or those with a state and tags: ?status=running&tag=shop&tag=paid.
        """
        return [
            self.generate_summary(profile=profile, request=request)
            for profile in self.store.list_profiles()
            if set(tag) <= set(profile.tags)
            and (
                not status
                or self.manager.determine_status(profile.profile_id) in status
            )
        ]

    async def create_profile(
        self,
        body: CreateProfileRequest,
        request: Request,
    ) -> ProfileSummary:
        """
        Create a profile. A name that is taken is an error: PUT creates a profile only once.
        """
        profile: Profile = self.writer.create_profile(
            name=body.name,
            fields=body,
            is_throwaway=body.throwaway,
        )

        return self.generate_summary(profile=profile, request=request)

    async def get_profile(
        self,
        reference: ProfileReference,
        request: Request,
    ) -> ProfileSummary:
        """
        Return one profile.
        """
        return self.generate_summary(
            profile=self.store.get_profile(reference),
            request=request,
        )

    async def put_profile(
        self,
        name: NewProfileName,
        request: Request,
        response: Response,
        body: PutProfileRequest = PutProfileRequest(),
    ) -> ProfileSummary:
        """
        Create a profile, or give an existing one the fields of the body. Repeat it as you like.
        """
        profile: Profile | None = (
            self.store.profile_by_id.get(name) or self.store.find_profile(name)
        )
        if profile:
            profile = self.writer.change_profile(
                profile=profile,
                fields=body,
                is_kept=True,
            )
        else:
            profile = self.writer.create_profile(name=name, fields=body)
            response.status_code = 201

        return self.generate_summary(profile=profile, request=request)

    async def update_profile(
        self,
        reference: ProfileReference,
        body: UpdateProfileRequest,
        request: Request,
    ) -> ProfileSummary:
        """
        Change the given fields of a profile.
        """
        profile: Profile = self.writer.change_profile(
            profile=self.store.get_profile(reference),
            fields=body,
            name=body.name,
        )

        return self.generate_summary(profile=profile, request=request)

    async def start_profile(
        self,
        reference: ProfileReference,
        request: Request,
        headless: Annotated[
            HeadlessMode,
            Query(description='true: no window. virtual: a window on Xvfb, Linux only.'),
        ] = False,
        allow_own_ip: Annotated[
            bool,
            Query(
                description=(
                    'Start also when the profile has lost its proxy: sites see the IP of the '
                    'computer then.'
                ),
            ),
        ] = False,
        allow_older_browser: Annotated[
            bool,
            Query(
                description=(
                    'Start also when a newer browser has written the data of the profile. An older '
                    'one can delete its cookies and logins.'
                ),
            ),
        ] = False,
    ) -> ProfileSummary:
        """
        Start a profile with CDP on, or return it running already.
        """
        profile: Profile = self.store.get_profile(reference)
        await self.manager.open_session(
            profile_id=profile.profile_id,
            headless=headless,
            restore_tabs=True,
            allow_own_ip=allow_own_ip,
            allow_older_browser=allow_older_browser,
        )

        return self.generate_summary(
            profile=self.store.get_profile(profile.profile_id),
            request=request,
        )

    async def stop_profile(
        self,
        reference: ProfileReference,
        request: Request,
    ) -> ProfileSummary:
        """
        Close the browser of a profile, save its cookies and end its warm-up, also a waiting one.
        """
        profile: Profile = self.store.get_profile(reference)
        await self.warm_up.stop(profile.profile_id)
        await self.manager.stop(profile.profile_id)

        return self.generate_summary(
            profile=self.store.profile_by_id.get(profile.profile_id, profile),
            request=request,
        )

    async def clone_profile(
        self,
        reference: ProfileReference,
        request: Request,
        body: CloneProfileRequest = CloneProfileRequest(),
    ) -> ProfileSummary:
        """
        Copy the settings of a profile without its browser data. The copy shows another device.
        """
        clone: Profile = self.writer.clone_profile(
            profile=self.store.get_profile(reference),
            name=body.name,
        )

        return self.generate_summary(profile=clone, request=request)

    async def renew_fingerprint(
        self,
        reference: ProfileReference,
        request: Request,
    ) -> ProfileSummary:
        """
        Give an abs profile a new seed and another device. Cookies stay, the OS stays.
        """
        profile: Profile = self.store.get_profile(reference)
        profile = self.store.renew_fingerprint(
            profile_id=profile.profile_id,
            seed=self.writer.draw_seed(profile),
        )

        return self.generate_summary(profile=profile, request=request)

    async def reset_profile(
        self,
        reference: ProfileReference,
        keep_exit: Annotated[
            bool,
            Query(description='Keep the session id or port of the proxy, and with it the IP.'),
        ] = False,
        new_fingerprint: Annotated[
            bool,
            Query(description='Give the profile a new seed and another device too, ABS only.'),
        ] = False,
    ) -> ExitChange:
        """
        Close the browser of a profile, delete its data and give it a new exit.
        """
        profile: Profile = self.store.get_profile(reference)

        return await self.manager.reset_browser_data(
            profile_id=profile.profile_id,
            seed=self.writer.draw_seed(profile) if new_fingerprint else None,
            keep_exit=keep_exit,
        )

    async def wait_profile(
        self,
        reference: ProfileReference,
        request: Request,
        status: Annotated[
            list[ProfileStatus],
            Query(description='State to wait for, or several of them.'),
        ] = [ProfileStatus.STOPPED, ProfileStatus.FAILED],
        timeout_s: Annotated[
            float,
            Query(ge=0.0, le=3600.0, description='How long to wait, at most an hour.'),
        ] = 60.0,
    ) -> ProfileSummary:
        """
        Answer when a profile gets into a state, by default when its browser closes.
        """
        profile: Profile = self.store.get_profile(reference)
        is_reached: bool = await self.manager.wait_status(
            profile_id=profile.profile_id,
            statuses=set(status),
            timeout_s=timeout_s,
        )
        if not is_reached:
            # A profile that is deleted meanwhile has no state, the answer is 'profile_not_found'.
            self.store.get_profile(profile.profile_id)
            current: ProfileStatus = self.manager.determine_status(
                profile.profile_id,
            )
            raise ApiError(
                code=ErrorCode.WAIT_TIMEOUT,
                detail=(
                    f'{profile.name} is {current.value} after {timeout_s:g} seconds, not '
                    f'{" or ".join(item.value for item in status)}'
                ),
            )

        return self.generate_summary(
            profile=self.store.profile_by_id.get(profile.profile_id, profile),
            request=request,
        )

    async def get_history(
        self,
        reference: ProfileReference,
    ) -> list[HistoryEvent]:
        """
        Return the starts and resets of a profile with what sites saw, newest first.
        """
        profile: Profile = self.store.get_profile(reference)

        return self.manager.history.list_events(profile.profile_id)

    async def get_identity(
        self,
        reference: ProfileReference,
    ) -> ProfileIdentity:
        """
        Return what sites see at the next start of a profile.
        """
        profile: Profile = self.store.get_profile(reference)
        proxy, geo = self.manager.determine_proxy(profile)
        setup: ChromeSetup = ChromeSetup(self.store.settings)
        plan: LaunchPlan = setup.generate_plan(
            profile=profile,
            user_data_dir=self.store.determine_browser_path(profile),
            proxy=proxy,
            browser_proxy=None,
            geo=geo,
            headless=False,
            cdp=False,
            extension_paths=[],
        )
        fingerprint: dict[str, JsonValue] = {}
        if setup.is_identity_enabled(profile):
            fingerprint = {
                key: value
                for key, value in setup.generate_fingerprint(plan).items()
                if key not in FONT_TABLE_KEYS
            }
        with LANGUAGE.speak_english():
            summary: FingerprintSummary = self.summarizer.summarize(profile)

        return ProfileIdentity(
            fingerprint=fingerprint,
            timezone=plan.timezone,
            languages=plan.languages,
            exit=geo,
            summary=[
                IdentityLine(
                    title=API_TITLE_BY_LINE.get(line.title, line.title),
                    value=line.value,
                )
                for line in summary.lines
            ],
            notes=[
                IdentityNote(text=note.text, is_warning=note.tone == 'warn')
                for note in summary.notes
            ],
        )

    async def check_profile(self, reference: ProfileReference) -> ProfileCheck:
        """
        Check what a page sees of a profile on a copy of it without a window.
        """
        profile: Profile = self.store.get_profile(reference)

        return await self.manager.check_profile(profile.profile_id)

    async def delete_profile(
        self,
        reference: ProfileReference,
        forever: Annotated[
            bool,
            Query(description='Delete it at once with its data, past the trash.'),
        ] = False,
    ) -> DeletedProfile:
        """
        Close the browser of a profile and move the profile into the trash.
        """
        profile: Profile = self.store.get_profile(reference)
        await self.manager.delete_profile(
            profile_id=profile.profile_id,
            is_forever=forever,
        )

        return DeletedProfile(deleted=profile.profile_id)

    async def get_sticky(self, reference: ProfileReference) -> StickyStatus:
        """
        Return the sticky session of a profile.
        """
        return self.manager.sticky.describe(self.store.get_profile(reference))

    async def update_sticky(
        self,
        reference: ProfileReference,
        body: StickyUpdate,
    ) -> StickyStatus:
        """
        Switch the sticky session of a profile or set the session template of its proxy.
        """
        profile: Profile = self.store.get_profile(reference)
        if 'template' in body.model_fields_set:
            self.manager.sticky.save_template(
                profile=profile,
                template=body.template,
            )
        if body.enabled is not None:
            profile = self.store.update_profile(
                profile_id=profile.profile_id,
                changes={'sticky_session': body.enabled},
            )

        return self.manager.sticky.describe(profile)

    async def renew_sticky(self, reference: ProfileReference) -> StickyStatus:
        """
        Give a profile another exit of its proxy.
        """
        profile: Profile = self.store.get_profile(reference)

        return await self.manager.renew_exit(profile.profile_id)

    async def get_cookies(
        self,
        reference: ProfileReference,
        response: Response,
        site: Annotated[
            SiteName | None,
            Query(
                description=(
                    'Only the cookies that this site and its subdomains get. Without it: all.'
                ),
                examples=['shop.example'],
            ),
        ] = None,
        cookie_format: Annotated[
            CookieFormat,
            Query(
                alias='format',
                description=(
                    'playwright: storage_state. json: the list of Cookie-Editor and most other '
                    'extensions. netscape: the text of cookies.txt, without partitioned cookies.'
                ),
            ),
        ] = CookieFormat.PLAYWRIGHT,
    ) -> StorageState | Response:
        """
        Return the cookies of a profile, a closed one stays closed.
        """
        profile: Profile = self.store.get_profile(reference)
        read_cookies: ProfileCookies = await self.manager.read_cookies(
            profile_id=profile.profile_id,
            site=site,
        )
        writer: CookieFileWriter = CookieFileWriter()
        if cookie_format is CookieFormat.PLAYWRIGHT:
            response.headers.update(NO_STORE_HEADERS)
            return writer.generate_state(read_cookies)

        return Response(
            content=writer.write(
                cookies=read_cookies.cookies,
                cookie_format=cookie_format,
            ),
            media_type=MEDIA_TYPE_BY_COOKIE_FORMAT[cookie_format],
            headers=NO_STORE_HEADERS,
        )

    async def save_cookies(
        self,
        reference: ProfileReference,
        body: SaveCookiesRequest,
    ) -> SavedCookies:
        """
        Add cookies to a profile, a closed one stays closed.
        """
        profile: Profile = self.store.get_profile(reference)
        parser: CookieFileParser = CookieFileParser()
        parsed: ParsedCookies = (
            parser.parse_text(body.cookies)
            if isinstance(body.cookies, str)
            else parser.parse_items(body.cookies)
        )

        return await self.manager.save_cookies(
            profile_id=profile.profile_id,
            parsed=parsed,
            replace=body.replace,
        )

    async def import_history(
        self,
        reference: ProfileReference,
        request: Request,
    ) -> SavedVisits:
        """
        Add the browsing history of another browser to a closed profile.
        """
        # 'requests.put(url, files=...)' and 'curl -F' wrap a file into a form.
        content_type: str = request.headers.get('content-type', '')
        if content_type.lower().startswith('multipart/'):
            raise ApiError(
                code=ErrorCode.BAD_HISTORY,
                detail=HISTORY_FORM_TEXT,
            )

        profile: Profile = self.store.get_profile(reference)
        parsed: ParsedVisits = await VisitFileParser().parse_chunks(
            request.stream(),
        )

        return await self.manager.save_visits(
            profile_id=profile.profile_id,
            parsed=parsed,
        )

    def _add_profile_routes(self, router: APIRouter):
        """
        Add the routes that read and write profiles.
        """
        responses = ErrorTranslator.generate_responses
        router.add_api_route(
            '',
            self.list_profiles,
            methods=['GET'],
            summary='List profiles',
            response_description='The profiles.',
            operation_id='listProfiles',
        )
        router.add_api_route(
            '',
            self.create_profile,
            methods=['POST'],
            summary='Create a profile',
            description=(
                'Create a profile, a name that is taken is an error. To run a script twice use '
                'PUT /api/profiles/{name}. With throwaway=true the profile vanishes with its '
                'browser and needs no name.'
            ),
            response_description='The new profile.',
            operation_id='createProfile',
            responses=responses(*WRITE_ERROR_CODES),
        )
        router.add_api_route(
            '/{reference}',
            self.get_profile,
            methods=['GET'],
            summary='Show a profile',
            response_description='The profile.',
            operation_id='getProfile',
            responses=responses(ErrorCode.PROFILE_NOT_FOUND),
        )
        router.add_api_route(
            '/{name}',
            self.put_profile,
            methods=['PUT'],
            summary='Create a profile or change it',
            description=(
                'Create the profile, or give an existing one the fields of the body and keep the '
                'others. A script can send the same request on every run. The first line of most '
                'scripts.'
            ),
            response_description='The profile was there, it has the fields of the body now.',
            operation_id='putProfile',
            responses={
                201: {
                    'model': ProfileSummary,
                    'description': 'The new profile.',
                },
                **responses(ErrorCode.BAD_PROXY, ErrorCode.BAD_IDENTITY),
            },
        )
        router.add_api_route(
            '/{reference}',
            self.update_profile,
            methods=['PATCH'],
            summary='Change a profile',
            description=(
                'Change the given fields of a profile, the others stay. Null takes proxy, os, '
                'device, timezone, language and window back to automatic. A running browser takes '
                'a change at its next start: needs_restart tells.'
            ),
            response_description='The changed profile.',
            operation_id='updateProfile',
            responses=responses(
                *WRITE_ERROR_CODES,
                ErrorCode.PROFILE_NOT_FOUND,
            ),
        )
        router.add_api_route(
            '/{reference}',
            self.delete_profile,
            methods=['DELETE'],
            summary='Delete a profile',
            description=(
                'Close the browser of a profile and move the profile into the trash. POST '
                '/api/trash/{reference}/restore takes it back with its cookies, logins and '
                'settings, 30 days later it is gone for good.'
            ),
            response_description='Id of the deleted profile.',
            operation_id='deleteProfile',
            responses=responses(
                ErrorCode.PROFILE_NOT_FOUND,
                ErrorCode.OPEN_ELSEWHERE,
            ),
        )
        router.add_api_route(
            '/{reference}/clone',
            self.clone_profile,
            methods=['POST'],
            summary='Copy a profile',
            description=(
                'Copy the settings of a profile without its cookies, tabs, device and own identity '
                'keys. The copy has a seed of its own, so sites see another device. The body can '
                'be left out.'
            ),
            response_description='The copy.',
            operation_id='cloneProfile',
            responses=responses(
                ErrorCode.NAME_TAKEN,
                ErrorCode.PROFILE_NOT_FOUND,
            ),
        )

    def _add_browser_routes(self, router: APIRouter):
        """
        Add the routes that start and close browsers and change what they show.
        """
        responses = ErrorTranslator.generate_responses
        router.add_api_route(
            '/{reference}/start',
            self.start_profile,
            methods=['POST'],
            summary='Start a profile',
            description=START_DESCRIPTION,
            response_description='The running profile.',
            operation_id='startProfile',
            responses=responses(
                ErrorCode.PROFILE_NOT_FOUND,
                *START_ERROR_CODES,
            ),
        )
        router.add_api_route(
            '/{reference}/stop',
            self.stop_profile,
            methods=['POST'],
            summary='Stop a profile',
            description=(
                'Close the browser of a profile, cancel a start that still runs and end its '
                'warm-up, also one that waits for its turn. Its cookies and tabs are saved. A '
                'profile without a browser is no error.'
            ),
            response_description='The stopped profile.',
            operation_id='stopProfile',
            responses=responses(ErrorCode.PROFILE_NOT_FOUND),
        )
        router.add_api_route(
            '/{reference}/wait',
            self.wait_profile,
            methods=['GET'],
            summary='Wait for a state of a profile',
            description=(
                'Answer as soon as the profile is in one of the states, without polling. By '
                'default it waits until the browser closes, also when a person closes the window. '
                'Give the HTTP client a longer timeout than timeout_s.'
            ),
            response_description='The profile in its new state.',
            operation_id='waitProfile',
            responses=responses(
                ErrorCode.PROFILE_NOT_FOUND,
                ErrorCode.WAIT_TIMEOUT,
            ),
        )
        router.add_api_route(
            '/{reference}/identity',
            self.get_identity,
            methods=['GET'],
            summary='Show what sites see',
            description=(
                'The device, the time zone, the languages and the exit IP that sites see at the '
                'next start of a profile. Nothing starts: the exit is the one of the last check.'
            ),
            response_description='The identity of the profile.',
            operation_id='getIdentity',
            responses=responses(
                ErrorCode.BAD_IDENTITY,
                ErrorCode.PROFILE_NOT_FOUND,
                ErrorCode.PROXY_GONE,
                ErrorCode.PROXY_PORTS_TAKEN,
            ),
        )
        router.add_api_route(
            '/{reference}/history',
            self.get_history,
            methods=['GET'],
            summary='Show what sites saw',
            description=(
                'The exit IP, the device and the browser of each start, newest first. `changes` '
                'names what was different at the start before: sites often ask to confirm a login '
                'then. The last 200 events of 90 days, without addresses of tabs and logins of '
                'proxies.'
            ),
            response_description='The events, empty before the first start.',
            operation_id='getHistory',
            responses=responses(ErrorCode.PROFILE_NOT_FOUND),
        )
        router.add_api_route(
            '/{reference}/check',
            self.check_profile,
            methods=['POST'],
            summary='Check what a page sees',
            description=(
                'Open a page in a copy of a profile, without a window, cookies and a network, and '
                'tell what does not fit: a dead proxy, another time zone, the real IP in WebRTC, a '
                'device that another profile shows. A problem of the profile is a finding and no '
                'error. The profile stays as it is, it can be open. Takes about 2 seconds, up to '
                '25 with a silent proxy.'
            ),
            response_description='What the page saw, and what to repair.',
            operation_id='checkProfile',
            responses=responses(
                ErrorCode.BAD_IDENTITY,
                ErrorCode.PROFILE_NOT_FOUND,
                ErrorCode.PROXY_GONE,
                ErrorCode.BROWSER_MISSING,
                ErrorCode.LAUNCH_FAILED,
                ErrorCode.DISK_ERROR,
            ),
        )
        router.add_api_route(
            '/{reference}/fingerprint/renew',
            self.renew_fingerprint,
            methods=['POST'],
            summary='Take a new fingerprint',
            description=(
                'Give an ABS profile a new seed and a device that no other profile shows. The OS, '
                'the cookies and the proxy stay. A running browser takes it at its next start.'
            ),
            response_description='The profile with its new seed.',
            operation_id='renewFingerprint',
            responses=responses(
                ErrorCode.BAD_IDENTITY,
                ErrorCode.PROFILE_NOT_FOUND,
            ),
        )
        router.add_api_route(
            '/{reference}/reset',
            self.reset_profile,
            methods=['POST'],
            summary='Delete the browser data of a profile',
            description=(
                'Close the browser of a profile, delete its cookies, logins and tabs and give it '
                'another session id or port of its proxy, so its next start has a new exit IP. '
                'keep_exit=true keeps the exit. Nothing waits for the proxy: the next start '
                'checks the new exit. The name, the settings and the fingerprint stay, '
                'new_fingerprint=true changes the fingerprint too: a new visitor.'
            ),
            response_description='What happened to the exit IP.',
            operation_id='resetProfile',
            responses=responses(
                ErrorCode.BAD_IDENTITY,
                ErrorCode.PROFILE_NOT_FOUND,
                ErrorCode.OPEN_ELSEWHERE,
                ErrorCode.DISK_ERROR,
            ),
        )

    def _add_cookie_routes(self, router: APIRouter):
        """
        Add the routes that move cookies and history between a profile and other browsers.
        """
        responses = ErrorTranslator.generate_responses
        router.add_api_route(
            '/{reference}/cookies',
            self.get_cookies,
            methods=['GET'],
            summary='Read the cookies of a profile',
            description=(
                'The cookies of an open or a closed profile, by default as storage_state of '
                'Playwright. The browser of a closed profile starts for 1 to 3 seconds in a copy '
                'of its cookies, without a window and a network: sites see nothing, the profile '
                'stays as it is. The answer is a login: whoever has it is in these accounts.'
            ),
            response_model=StorageState,
            response_model_exclude_none=True,
            response_description='The cookies, format=json and format=netscape answer with a file.',
            operation_id='getCookies',
            responses=responses(*COOKIE_ERROR_CODES),
        )
        router.add_api_route(
            '/{reference}/cookies',
            self.save_cookies,
            methods=['PUT'],
            summary='Add cookies to a profile',
            description=(
                'Save the cookies of another browser in an open or a closed profile, also in one '
                'that has never run. The same cookies are replaced, the others stay. '
                'replace=true deletes the old cookies of the sites in the body first. The cookies '
                'that the browser does not take are in `skipped` with the reason, the others are '
                'saved. An open tab uses the new cookies after a reload.'
            ),
            response_description='How many cookies the profile has got.',
            operation_id='saveCookies',
            responses=responses(ErrorCode.BAD_COOKIES, *COOKIE_ERROR_CODES),
        )
        router.add_api_route(
            '/{reference}/browsing-history',
            self.import_history,
            methods=['PUT'],
            summary='Import browsing history into a profile',
            description=(
                'Add the pages of another browser to a closed profile, also to one that has never '
                'run. The body is the file itself: `History` of Chrome, Edge, Brave or Opera, '
                '`places.sqlite` of Firefox, or the export of Google Takeout or Safari. The same '
                'visits are not added twice, and those older than 90 days are left out, the '
                'browser keeps nothing older. Sites cannot read the history, only the address bar '
                'and the history page use it. Logins move with the cookies.'
            ),
            response_description='How many visits the profile has got.',
            operation_id='importBrowsingHistory',
            openapi_extra=HISTORY_FILE_BODY,
            responses=responses(*HISTORY_ERROR_CODES),
        )

    def _add_sticky_routes(self, router: APIRouter):
        """
        Add the routes of the exit IP of a profile.
        """
        responses = ErrorTranslator.generate_responses
        router.add_api_route(
            '/{reference}/sticky',
            self.get_sticky,
            methods=['GET'],
            summary='Show the sticky session (experimental)',
            response_description='The sticky session of the profile.',
            operation_id='getSticky',
            responses=responses(ErrorCode.PROFILE_NOT_FOUND),
        )
        router.add_api_route(
            '/{reference}/sticky',
            self.update_sticky,
            methods=['PATCH'],
            summary='Change the sticky session (experimental)',
            description=(
                'Switch the sticky session of a profile or set the session template of its proxy. '
                'A running browser keeps its login until its next start.'
            ),
            response_description='The changed sticky session.',
            operation_id='updateSticky',
            responses=responses(
                ErrorCode.BAD_TEMPLATE,
                ErrorCode.NO_OTHER_EXIT,
                ErrorCode.PROFILE_NOT_FOUND,
            ),
        )
        router.add_api_route(
            '/{reference}/sticky/renew',
            self.renew_sticky,
            methods=['POST'],
            summary='Take a new exit IP (experimental)',
            description=(
                'Give a profile a new session id or port and with it a new exit IP. A running '
                'browser keeps the old one until its next start. Answers after the check of the '
                'new exit, up to 45 seconds for a slow proxy and longer when the provider repeats '
                'an IP. Until then and after an error the profile keeps its old exit. For a mobile '
                'proxy the app opens its rotation link, unless other profiles are open through it.'
            ),
            response_description='The sticky session with its new exit IP.',
            operation_id='renewSticky',
            responses=responses(
                ErrorCode.NO_OTHER_EXIT,
                ErrorCode.PROFILE_NOT_FOUND,
                ErrorCode.PROXY_BUSY,
                ErrorCode.EXIT_NOT_CHANGED,
                ErrorCode.PROXY_FAILED,
                ErrorCode.PROXY_GONE,
                ErrorCode.PROXY_PORTS_TAKEN,
            ),
        )

    def generate_router(self) -> APIRouter:
        """
        Generate the router of the profiles with its OpenAPI metadata.
        """
        router: APIRouter = APIRouter(
            prefix='/api/profiles',
            tags=['profiles'],
            responses=ErrorTranslator.generate_responses(*COMMON_ERROR_CODES),
            route_class=ApiRoute,
        )
        self._add_profile_routes(router)
        self._add_browser_routes(router)
        self._add_cookie_routes(router)
        self._add_sticky_routes(router)

        return router
