import re
from urllib.parse import unquote

from starlette.types import ASGIApp, Receive, Scope, Send

from antidetect.agents.agent_book import AgentBook
from antidetect.agents.constants import AGENT_HEADER, AGENT_NAME_HEADER
from antidetect.gui.api_errors import ApiError
from antidetect.gui.api_structures import ErrorCode
from antidetect.store import Store
from antidetect.structures import Profile

WORK_PATH_PATTERN: re.Pattern[str] = re.compile(r'/api/profiles/([^/]+)/(?:start|page)(?:/|$)')


class AgentGate:
    """
    ASGI middleware that refuses a disconnected agent and notes where the others work.
    """

    def __init__(self, app: ASGIApp, agents: AgentBook, store: Store):
        self.app: ASGIApp = app
        self.agents: AgentBook = agents
        self.store: Store = store
        self.name_limit: int = 40

    def _find_profile(self, scope: Scope) -> Profile | None:
        """
        Return the profile that a request opens or uses.
        """
        # A name can have a slash: '/api/profiles/Shop%201%2F2/page'.
        path: str = scope.get('raw_path', b'').decode('latin-1')
        place: re.Match[str] | None = WORK_PATH_PATTERN.match(path)

        if not place:
            return None

        return self.store.find_profile(unquote(place.group(1)))

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        """
        Serve a request of a connected agent and of everybody who is none.
        """
        header_by_name: dict[bytes, bytes] = dict(scope.get('headers', ()))
        key: str = header_by_name.get(AGENT_HEADER.lower().encode(), b'').decode('latin-1')
        raw_name: bytes = header_by_name.get(AGENT_NAME_HEADER.lower().encode(), b'')
        title: str = unquote(raw_name.decode('latin-1'))[:self.name_limit]
        if key:
            program: str | None = self.agents.find_program(key)
            if not program:
                refusal: ApiError = ApiError(
                    code=ErrorCode.AGENT_DISCONNECTED,
                    detail='The person has disconnected this program in the app',
                )
                await refusal.generate_response()(scope, receive, send)
                return

            title = self.agents.get_title(program)
        profile: Profile | None = self._find_profile(scope) if title else None
        if not profile:
            await self.app(scope, receive, send)
            return

        self.agents.note_work(profile_id=profile.profile_id, title=title)
        await self.app(scope, receive, send)
        self.agents.note_work(profile_id=profile.profile_id, title=title)
