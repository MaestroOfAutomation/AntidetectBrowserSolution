from antidetect.server.structures import ServerErrorCode

HEALTH_PATH = '/health'
# Playwright asks '/json/version/', Puppeteer '/json/version'. A refusal there reaches a person as
# 'This does not look like a DevTools server', the websocket that comes next gives the reason.
VERSION_PATHS: tuple[str, ...] = ('/json/version', '/json/version/')
OPEN_PATHS: frozenset[str] = frozenset({HEALTH_PATH, *VERSION_PATHS})
STATUS_CODE_BY_ERROR: dict[ServerErrorCode, int] = {
    ServerErrorCode.TOO_MANY_SESSIONS: 429,
    ServerErrorCode.SESSION_NOT_FOUND: 404,
    ServerErrorCode.SESSION_OPEN: 409,
}
UNKNOWN_PATH_TEXT = (
    'No path {path}: a script connects to /cdp, POST /api/sessions opens a browser, '
    'GET /api/sessions lists them, GET /health tells that the server lives'
)
