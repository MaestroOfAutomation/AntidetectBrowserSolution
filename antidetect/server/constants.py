from antidetect.server.structures import ServerErrorCode

HEALTH_PATH = '/health'
# Playwright asks '/json/version/', Puppeteer '/json/version'.
HEALTH_METHODS: tuple[str, ...] = ('GET', 'HEAD')
VERSION_PATHS: tuple[str, ...] = ('/json/version', '/json/version/')
SERVER_TOKEN_TEXT = (
    'Token required: add token=<token> to the address or send the X-Token header'
)
# 'DOM.setFileInputFiles' takes ['/etc/hosts'] of the computer of the browser. Through the Target
# commands Chrome takes other commands in a string or from a page.
FILE_METHODS: frozenset[str] = frozenset({
    'DOM.setFileInputFiles',
    'Extensions.loadUnpacked',
    'PWA.install',
    'PWA.launchFilesInApp',
    'Target.exposeDevToolsProtocol',
    'Target.openDevTools',
    'Target.sendMessageToTarget',
})
DRAG_METHOD = 'Input.dispatchDragEvent'
DOWNLOAD_METHODS: frozenset[str] = frozenset({
    'Browser.setDownloadBehavior',
    'Page.setDownloadBehavior',
})
DOWNLOADS_DIR = 'downloads'
FILE_METHOD_TEXT = (
    '{method} is off on a server for other computers: it takes a path of the server. Send the '
    'contents of a file instead'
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
