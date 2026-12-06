from antidetect.constants import TOKEN_COOKIE, TOKEN_ENV
from antidetect.gui.structures import ErrorBody
from antidetect.structures import BrowserKind, FingerprintPlatform, WebRtcPolicy

PRIMARY_COLOR = '#5b5bd6'
HEADER_STYLE = 'background: #15151f; border-bottom: 1px solid rgba(255, 255, 255, 0.06)'
REPOSITORY_URL = 'https://github.com/MaestroOfAutomation/AntidetectBrowserSolution'
API_GUIDE_URL = f'{REPOSITORY_URL}/blob/main/docs/api.md'
RELEASES_URL = f'{REPOSITORY_URL}/releases'
COMMUNITY_URL = 'https://t.me/maestroofautomation'
CHROME_DOWNLOAD_URL = 'https://www.google.com/chrome/'
REFRESH_INTERVAL_S = 0.5
BULK_START_CONCURRENCY = 3
LOG_LINES_LIMIT = 500
NATIVE_WINDOW_SIZE: tuple[int, int] = (1280, 860)
FOLDER_OPENER_BY_PLATFORM: dict[str, str] = {
    'darwin': 'open',
}

BROWSER_TITLE_BY_KIND: dict[BrowserKind, str] = {
    BrowserKind.CHROME: 'Google Chrome',
    BrowserKind.CHROMIUM: 'Chromium',
    BrowserKind.ABS: 'abs',
}
BROWSER_HINT_BY_KIND: dict[BrowserKind, str] = {
    BrowserKind.CHROME: 'Your installed Chrome with its real fingerprint. Best for most work.',
    BrowserKind.CHROMIUM: 'Chromium of patchright: for servers, Docker and unpacked extensions.',
    BrowserKind.ABS: (
        'Own Chromium: its device comes from the seed, location and WebRTC from the proxy, all '
        'set inside the browser.'
    ),
}
INSTALLING_FLAG_BY_BROWSER: dict[BrowserKind, str] = {
    BrowserKind.CHROMIUM: 'is_chromium_installing',
    BrowserKind.ABS: 'is_abs_installing',
}
BROWSER_MISSING_HINT_BY_KIND: dict[BrowserKind, str] = {
    BrowserKind.CHROME: 'Not found: install Google Chrome or set its binary below.',
    BrowserKind.CHROMIUM: 'Not downloaded yet: press Download.',
    BrowserKind.ABS: 'Not downloaded yet: get it in the abs card below.',
}
ABS_PATH_HINT = 'Found automatically: the downloaded build. Or a binary, abs.app or its folder'
ABS_MISSING_PATH_HINT = 'Not downloaded yet. Or a binary, abs.app or its folder'
CHROME_PATH_HINT = 'Found automatically: change it to use another Google Chrome'
CHROME_MISSING_PATH_HINT = 'Not found: the path of the Google Chrome binary'
ABS_PITCH = (
    'Own Chromium of the app: the device, location and WebRTC of each profile are set inside the '
    'browser, with no scripts on the pages.'
)
ABS_UNSUPPORTED_HINT = (
    'abs has builds for macOS on Apple silicon so far. On this computer set the path of your own '
    'build in Browsers.'
)
ABS_GOOGLE_PARTS_HINT = (
    'Google does not let others share them, so abs takes them from your Google Chrome. Without '
    'Widevine protected video does not play and sites see a browser unlike Chrome.'
)
FINGERPRINT_PLATFORM_TITLE_BY_NAME: dict[str, str] = {
    '': 'Same as this computer',
    FingerprintPlatform.WINDOWS: 'Windows',
    FingerprintPlatform.MACOS: 'macOS',
    FingerprintPlatform.LINUX: 'Linux',
}
FINGERPRINT_CONFIG_PLACEHOLDER = '{"fonts": "all", "battery": "0.82,charging"}'
FINGERPRINT_CONFIG_HINT = (
    'Other keys of the abs identity file, for example voices, fonts, battery, webgl_parameters. '
    'They win over the proxy and the seed, null drops a key.'
)
HOST_DEVICE_HINT = (
    'Real graphics card, CPU, memory and screen of this computer: its GPU draws the pixels, so '
    'they stay true.'
)
SEED_HINT = 'Draws the Auto device and the noise of canvas, audio and WebGL'
LEAN_HINT = (
    'Tabs of one site share a process, and a new profile starts without the payment app of '
    'Google: about a fifth less memory with several tabs of a site, pages see no difference.'
)
WEBRTC_TITLE_BY_POLICY: dict[WebRtcPolicy, str] = {
    WebRtcPolicy.PROXY_ONLY: 'Through the proxy only',
    WebRtcPolicy.REAL: 'As is',
    WebRtcPolicy.DISABLED: 'Off',
}
PROXY_FORMATS_HINT = (
    'socks5://user:pass@host:port · http://host:port · host:port:user:pass · '
    'user:pass@host:port · user:pass:host:port'
)

PROFILE_COLUMNS: list[dict] = [
    {
        'name': 'status',
        'label': '',
        'field': 'status',
        'align': 'center',
        'style': 'width: 44px',
    },
    {
        'name': 'name',
        'label': 'Profile',
        'field': 'name',
        'align': 'left',
        'sortable': True,
    },
    {
        'name': 'proxy',
        'label': 'Proxy and location',
        'field': 'proxy_sort',
        'align': 'left',
        'sortable': True,
    },
    {
        'name': 'browser',
        'label': 'Browser',
        'field': 'browser_title',
        'align': 'left',
        'sortable': True,
    },
    {
        'name': 'last_started',
        'label': 'Last start',
        'field': 'last_started_sort',
        'align': 'left',
        'sortable': True,
    },
    {
        'name': 'actions',
        'label': '',
        'field': 'profile_id',
        'align': 'right',
    },
]

PROXY_COLUMNS: list[dict] = [
    {
        'name': 'status',
        'label': '',
        'field': 'status',
        'align': 'center',
        'style': 'width: 44px',
    },
    {
        'name': 'location',
        'label': 'Exit IP and location',
        'field': 'location_sort',
        'align': 'left',
        'sortable': True,
    },
    {
        'name': 'address',
        'label': 'Proxy',
        'field': 'address',
        'align': 'left',
        'sortable': True,
    },
    {
        'name': 'latency',
        'label': 'Latency',
        'field': 'latency_sort',
        'align': 'right',
        'sortable': True,
    },
    {
        'name': 'used_by',
        'label': 'Used by',
        'field': 'used_by_count',
        'align': 'left',
        'sortable': True,
    },
    {
        'name': 'checked',
        'label': 'Checked',
        'field': 'checked_sort',
        'align': 'left',
        'sortable': True,
    },
    {
        'name': 'actions',
        'label': '',
        'field': 'proxy_id',
        'align': 'right',
    },
]

# With 'virtual-scroll' the $parent of a body slot is QVirtualScroll: row events miss the table.
TABLE_PROPS = 'flat bordered hide-selected-banner :rows-per-page-options=[100]'
TABLE_PAGE_SIZE = 100
BULK_BAR_CLASSES = 'w-full items-center q-py-xs q-px-md rounded-borders bg-primary text-white'

NO_MATCHES_SLOT = """
<div class="full-width text-center q-pa-lg text-grey-6">Nothing matches the filter</div>
"""

NO_PROXIES_SLOT = """
<div class="full-width text-center q-pa-xl text-grey-6">
  No proxies yet. Press «Add proxies» and paste a list in any format.
</div>
"""

STATUS_SLOT = """
<q-td :props="props">
  <q-spinner-dots v-if="props.row.status === 'starting'" color="warning" size="20px">
  </q-spinner-dots>
  <q-icon v-else :name="props.row.status_icon" :color="props.row.status_color" size="14px">
    <q-tooltip>{{ props.row.status_text }}</q-tooltip>
  </q-icon>
</q-td>
"""

PROFILE_NAME_SLOT = """
<q-td :props="props">
  <div class="row items-center no-wrap q-gutter-x-xs">
    <a class="profile-name" @click="() => $parent.$emit('edit', props.row)">{{ props.row.name }}</a>
    <q-chip v-for="tag in props.row.tags" :key="tag" dense square outline color="primary"
            class="text-caption">{{ tag }}</q-chip>
  </div>
  <div v-if="props.row.error" class="text-caption text-negative cell-line">
    {{ props.row.error }}
    <q-tooltip max-width="480px">{{ props.row.error }}</q-tooltip>
  </div>
  <div v-else-if="props.row.notes" class="text-caption text-grey-6 cell-line">
    {{ props.row.notes }}
  </div>
</q-td>
"""

PROFILE_PROXY_SLOT = """
<q-td :props="props">
  <div class="proxy-cell row inline items-center no-wrap"
       @click="() => $parent.$emit('proxy', props.row)">
    <template v-if="props.row.proxy_title">
      <span class="text-h6" style="line-height: 1">{{ props.row.flag }}</span>
      <div class="cell-wrap">
        <div>{{ props.row.proxy_title }}</div>
        <div class="text-caption text-grey-6">{{ props.row.proxy_caption }}</div>
      </div>
      <q-icon v-if="props.row.proxy_stale" name="warning" color="warning" size="16px" />
    </template>
    <span v-else class="text-grey-6">Direct connection</span>
    <q-icon name="edit" size="14px" class="proxy-cell-edit text-grey-6" />
    <q-tooltip max-width="420px">{{ props.row.proxy_error || 'Change the proxy' }}</q-tooltip>
  </div>
</q-td>
"""

LAST_STARTED_SLOT = """
<q-td :props="props">
  <div v-if="props.row.running_for">
    <div class="text-positive">Running</div>
    <div class="text-caption text-grey-6">{{ props.row.running_for }}</div>
  </div>
  <span v-else class="text-grey-7">{{ props.row.last_started }}</span>
</q-td>
"""

PROFILE_ACTIONS_SLOT = """
<q-td :props="props" class="text-right no-wrap">
  <q-btn v-if="props.row.status === 'running'" unelevated dense no-caps icon="stop" label="Stop"
         class="btn-soft-negative q-px-sm" @click="() => $parent.$emit('stop', props.row)">
  </q-btn>
  <q-btn v-else unelevated dense no-caps icon="play_arrow" label="Start"
         class="btn-soft q-px-sm" :loading="props.row.status === 'starting'"
         @click="() => $parent.$emit('start', props.row)">
  </q-btn>
  <q-btn flat round dense icon="more_vert" class="q-ml-xs">
    <q-menu auto-close>
      <q-list dense style="min-width: 190px">
        <q-item clickable @click="() => $parent.$emit('edit', props.row)">
          <q-item-section avatar><q-icon name="edit"></q-icon></q-item-section>
          <q-item-section>Edit</q-item-section>
        </q-item>
        <q-item clickable @click="() => $parent.$emit('clone', props.row)">
          <q-item-section avatar><q-icon name="content_copy"></q-icon></q-item-section>
          <q-item-section>Clone</q-item-section>
        </q-item>
        <q-item v-if="props.row.cdp_path" clickable @click="() => $parent.$emit('cdp', props.row)">
          <q-item-section avatar><q-icon name="lan"></q-icon></q-item-section>
          <q-item-section>Copy CDP address</q-item-section>
        </q-item>
        <q-separator></q-separator>
        <q-item clickable class="text-negative" @click="() => $parent.$emit('delete', props.row)">
          <q-item-section avatar><q-icon name="delete_outline"></q-icon></q-item-section>
          <q-item-section>Delete</q-item-section>
        </q-item>
      </q-list>
    </q-menu>
  </q-btn>
</q-td>
"""

PROXY_LOCATION_SLOT = """
<q-td :props="props">
  <div v-if="props.row.ip" class="row items-center no-wrap q-gutter-x-sm">
    <span class="text-h6" style="line-height: 1">{{ props.row.flag }}</span>
    <div>
      <div>{{ props.row.place }}</div>
      <div class="text-caption text-grey-6">{{ props.row.ip }} · {{ props.row.timezone }}</div>
    </div>
  </div>
  <div v-else>
    <div class="text-grey-6">{{ props.row.location_hint }}</div>
    <div v-if="props.row.error" class="text-caption text-negative ellipsis error-line">
      {{ props.row.error }}
      <q-tooltip max-width="420px">{{ props.row.error }}</q-tooltip>
    </div>
  </div>
</q-td>
"""

PROXY_ADDRESS_SLOT = """
<q-td :props="props">
  <div class="text-mono">{{ props.row.address }}</div>
  <div v-if="props.row.label || props.row.tags.length" class="row items-center q-gutter-x-xs">
    <span v-if="props.row.label" class="text-caption text-grey-7">{{ props.row.label }}</span>
    <q-chip v-for="tag in props.row.tags" :key="tag" dense square outline color="primary"
            class="text-caption">{{ tag }}</q-chip>
  </div>
</q-td>
"""

PROXY_LATENCY_SLOT = """
<q-td :props="props">
  <span :class="props.row.latency_class">{{ props.row.latency }}</span>
</q-td>
"""

PROXY_USED_BY_SLOT = """
<q-td :props="props">
  <q-chip v-for="name in props.row.used_by" :key="name" dense square class="text-caption">
    {{ name }}
  </q-chip>
  <span v-if="!props.row.used_by.length" class="text-grey-6">Free</span>
</q-td>
"""

PROXY_CHECKED_SLOT = """
<q-td :props="props">
  <span class="text-grey-7">{{ props.row.checked }}</span>
</q-td>
"""

PROXY_ACTIONS_SLOT = """
<q-td :props="props" class="text-right no-wrap">
  <q-btn flat dense no-caps icon="travel_explore" label="Check" :loading="props.row.checking"
         @click="() => $parent.$emit('check', props.row)">
  </q-btn>
  <q-btn flat round dense icon="more_vert">
    <q-menu auto-close>
      <q-list dense style="min-width: 190px">
        <q-item v-if="props.row.rotate_url" clickable
                @click="() => $parent.$emit('rotate', props.row)">
          <q-item-section avatar><q-icon name="autorenew"></q-icon></q-item-section>
          <q-item-section>Rotate IP</q-item-section>
        </q-item>
        <q-item clickable @click="() => $parent.$emit('edit', props.row)">
          <q-item-section avatar><q-icon name="edit"></q-icon></q-item-section>
          <q-item-section>Edit</q-item-section>
        </q-item>
        <q-item clickable @click="() => $parent.$emit('copy', props.row)">
          <q-item-section avatar><q-icon name="content_copy"></q-icon></q-item-section>
          <q-item-section>Copy address</q-item-section>
        </q-item>
        <q-separator></q-separator>
        <q-item clickable class="text-negative" @click="() => $parent.$emit('delete', props.row)">
          <q-item-section avatar><q-icon name="delete_outline"></q-icon></q-item-section>
          <q-item-section>Delete</q-item-section>
        </q-item>
      </q-list>
    </q-menu>
  </q-btn>
</q-td>
"""

GLOBAL_CSS = """
.profile-name { cursor: pointer; font-weight: 500; color: inherit; text-decoration: none; }
.profile-name:hover { color: var(--q-primary); text-decoration: underline; }
.text-mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12.5px; }
.page-title { font-size: 22px; font-weight: 600; letter-spacing: -0.01em; }
.section-title { font-size: 13px; font-weight: 600; text-transform: uppercase;
                 letter-spacing: 0.06em; opacity: 0.6; }
.q-table th { font-weight: 600; }
.q-select .q-field__input { text-overflow: ellipsis; }
.legacy-banner { background: #eef0ff; color: #2b2b8f; }
.error-line { max-width: 280px; }
.cell-wrap { white-space: normal; }
.cell-line { max-width: 260px; white-space: normal; display: -webkit-box;
             -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.btn-soft { background: rgba(91, 91, 214, 0.12); color: #4646c0; }
.btn-soft-negative { background: rgba(193, 0, 21, 0.09); color: #b00014; }
.body--dark .btn-soft { background: rgba(132, 132, 255, 0.18); color: #c9c9ff; }
.body--dark .btn-soft-negative { background: rgba(255, 99, 99, 0.16); color: #ffb4b4; }
.proxy-cell { cursor: pointer; gap: 8px; border-radius: 8px; padding: 4px 8px; margin: -4px -8px; }
.proxy-cell:hover { background: rgba(91, 91, 214, 0.08); }
.proxy-cell-edit { opacity: 0; transition: opacity 0.15s; }
.proxy-cell:hover .proxy-cell-edit { opacity: 1; }
.sticky-table { max-height: calc(100vh - 190px); }
.sticky-table thead tr th { position: sticky; top: 0; z-index: 2; background: #fff; }
.body--dark .sticky-table thead tr th { background: var(--q-dark); }
.sticky-table tbody { scroll-margin-top: 48px; }
kbd { font: 11px ui-monospace, SFMono-Regular, Menlo, monospace; padding: 1px 6px;
      border: 1px solid rgba(127, 127, 127, 0.4); border-radius: 4px; opacity: 0.75; }
.body--dark .legacy-banner { background: rgba(91, 91, 214, 0.18); color: #d6d6ff; }
.nav-tabs .q-tab { justify-content: flex-start; border-radius: 8px; min-height: 44px; }
.nav-tabs .q-tab__content { justify-content: flex-start; width: 100%; }
.nav-tabs .q-tab--active { background: rgba(91, 91, 214, 0.12); color: var(--q-primary); }
.q-dialog__inner--right { padding: 0 !important; }
.q-dialog__inner--right > .q-card { border-radius: 0 !important; max-height: 100vh !important;
                                    padding: 0 !important; gap: 0 !important; }
"""

# event.key depends on the keyboard layout, event.code finds "/" and "N" in any of them.
SHORTCUTS_SCRIPT = """
<script>
document.addEventListener('keydown', (event) => {
  if (event.ctrlKey || event.metaKey || event.altKey || event.repeat) return;
  if (event.target.closest('input, textarea, select, [contenteditable="true"]')) return;
  if (document.querySelector('.q-dialog')) return;
  if (event.code === 'Slash') {
    const search = document.querySelector('.page-search input');
    if (search) { event.preventDefault(); search.focus(); }
  } else if (event.code === 'KeyN') {
    const button = document.querySelector('.page-main-action');
    if (button) { event.preventDefault(); button.click(); }
  }
});
</script>
"""

API_DESCRIPTION = (
    'Profiles of AntidetectBrowserSolution over HTTP and their browsers over CDP.\n\n'
    'The API listens on the GUI port, by default http://127.0.0.1:8188. Without a token it '
    'serves only requests addressed to localhost and refuses web pages of other sites. With '
    '`--token` or `ANTIDETECT_TOKEN` every request needs the token.\n\n'
    'A running profile has a CDP relay: the websocket `/cdp/{reference}` with the same access '
    'check. OpenAPI does not describe websockets. The handshake fails with HTTP 403 when access '
    'is refused, the profile does not exist or it does not run with CDP.\n\n'
    'An error answer is `{"detail": "<text>"}`. A 422 answer has a list of field errors in '
    '`detail`.'
)
API_CONTACT: dict[str, str] = {
    'name': 'GitHub issues',
    'url': f'{REPOSITORY_URL}/issues',
}
API_TAGS: list[dict[str, str]] = [
    {
        'name': 'profiles',
        'description': 'Create, start, stop and delete profiles.',
    },
]
API_SERVERS: list[dict[str, str]] = [
    {
        'url': 'http://127.0.0.1:8188',
        'description': 'Default address of the app',
    },
]
API_SECURITY_SCHEMES: dict[str, dict[str, str]] = {
    'token_header': {
        'type': 'apiKey',
        'in': 'header',
        'name': 'X-Token',
        'description': f'Token of --token or {TOKEN_ENV}.',
    },
    'token_query': {
        'type': 'apiKey',
        'in': 'query',
        'name': 'token',
        'description': 'The same token in the address. The answer sets the token cookie.',
    },
    'token_cookie': {
        'type': 'apiKey',
        'in': 'cookie',
        'name': TOKEN_COOKIE,
        'description': 'Cookie that the answer to a request with ?token= sets.',
    },
}
API_SECURITY: list[dict[str, list[str]]] = [
    {},
    {'token_header': []},
    {'token_query': []},
    {'token_cookie': []},
]
ACCESS_RESPONSES: dict[int | str, dict] = {
    401: {
        'model': ErrorBody,
        'description': 'The app runs with a token and the request has no valid token.',
    },
    403: {
        'model': ErrorBody,
        'description': (
            'The app runs without a token and the request is not addressed to localhost '
            'or comes from a page of another site.'
        ),
    },
}
CREATE_RESPONSES: dict[int | str, dict] = {
    400: {
        'model': ErrorBody,
        'description': 'The proxy has an unknown form or the name is taken.',
    },
}
PROFILE_RESPONSES: dict[int | str, dict] = {
    404: {
        'model': ErrorBody,
        'description': 'No profile with this id or name.',
    },
}
START_RESPONSES: dict[int | str, dict] = {
    404: {
        'model': ErrorBody,
        'description': 'No profile with this id or name.',
    },
    500: {
        'model': ErrorBody,
        'description': (
            'Chrome did not start: no browser binary, a proxy that does not work and has no '
            'known location, or a failed launch.'
        ),
    },
}
START_DESCRIPTION = (
    'Start the browser of a profile with CDP on and answer when it runs. '
    'A running profile is returned as it is. Connect to its cdp_path over a websocket.'
)
