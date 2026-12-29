from antidetect.server.structures import ServerErrorCode

HEALTH_PATH = '/health'
# Playwright asks '/json/version/', Puppeteer '/json/version'.
VERSION_PATHS: tuple[str, ...] = ('/json/version', '/json/version/')
SERVER_TOKEN_TEXT = (
    'Token required: add token=<token> to the address or send the X-Token header'
)
STATUS_CODE_BY_ERROR: dict[ServerErrorCode, int] = {
    ServerErrorCode.TOO_MANY_SESSIONS: 429,
    ServerErrorCode.SESSION_NOT_FOUND: 404,
    ServerErrorCode.SESSION_OPEN: 409,
}
UNKNOWN_PATH_TEXT = (
    'No path {path}: a script connects to /cdp, POST /api/sessions opens a browser, '
    'GET /api/sessions lists them, GET /health tells that the server lives'
)
