import json
import re
import sys
from pathlib import Path
from string import ascii_uppercase, digits

import aiohttp
from aiohttp_socks import ProxyConnectionError, ProxyError, ProxyTimeoutError

from antidetect.structures import (
    AbsArchive,
    BrowserKind,
    CpuShare,
    DeviceBase,
    DevicePreset,
    DisplayShare,
    EngineFile,
    ExitFailure,
    ExitOutcome,
    FamilyKind,
    FieldTrial,
    FindingCode,
    FindingFix,
    FingerprintPlatform,
    HandPause,
    HandTrait,
    InstallKind,
    LoginColumn,
    MacBase,
    MediaNames,
    ModifierKey,
    PartKind,
    ProfileColor,
    Proxy,
    SchemeProbe,
    StickyProvider,
    StickyState,
    StrictSession,
    TypedPart,
)

APP_TITLE = 'AntidetectBrowserSolution'
APP_DESCRIPTION = 'Antidetect Chrome profiles with their own proxy, location and storage'
APP_BUNDLE_ID = 'com.maestroofautomation.antidetect'
# Workaround: macOS 15 and 26 without Rosetta do not open the app of 3.0.1, 'error -10669', and
# after that no other app at the same path. The same app opens under another name.
RENAMED_APP_TITLE = 'Antidetect Browser Solution'
ROSETTA_PATH: Path = Path('/Library/Apple/usr/libexec/oah/libRosettaRuntime')
PACKAGE_NAME = 'antidetect'
GUI_SCRIPT = 'antidetect-gui'
# Trap: 'https://pypi.org/pypi/antidetect/json' and the index that uv and pip install from get a
# new version at different moments.
PYPI_INDEX_URL = f'https://pypi.org/simple/{PACKAGE_NAME}/'
PYPI_INDEX_TYPE = 'application/vnd.pypi.simple.v1+json'
UPDATE_COMMAND_BY_INSTALL_KIND: dict[InstallKind, str] = {
    InstallKind.CHECKOUT: 'git pull',
    InstallKind.DOCKER: 'docker pull ghcr.io/maestroofautomation/antidetect-browser-solution',
    InstallKind.UV_TOOL: f'uv tool upgrade {PACKAGE_NAME}',
    InstallKind.UVX: f'uvx {PACKAGE_NAME}@latest',
    InstallKind.PIPX: f'pipx upgrade {PACKAGE_NAME}',
    InstallKind.PIP: f'pip install -U {PACKAGE_NAME}',
}
# uv and pipx leave a file in the environment of a tool: '.../uv/tools/antidetect/uv-receipt.toml'.
UV_RECEIPT_FILE = 'uv-receipt.toml'
INSTALL_KIND_BY_MARKER_FILE: dict[str, InstallKind] = {
    UV_RECEIPT_FILE: InstallKind.UV_TOOL,
    'pipx_metadata.json': InstallKind.PIPX,
}
ARM_PYTHON = 'cpython-3.13-macos-aarch64-none'
# Trap: 'uv tool upgrade --python' deletes the old environment first, a network that breaks then
# leaves no app. The new one is downloaded and started apart, the move itself needs no network.
# Trap: 'uv tool run' takes the list of versions from its cache for 10 minutes, 'uv tool upgrade'
# asks PyPI each time and knows no --refresh-package.
MOVE_TO_ARM_SCRIPT = (
    '{ "$1" tool run --isolated --refresh-package antidetect --python "$2" --from "$3"'
    ' antidetect --version'
    ' && "$1" tool upgrade --offline --python "$2" antidetect; }'
    ' || "$1" tool upgrade antidetect'
)
DOCKER_MARKER_PATH: Path = Path('/.dockerenv')
# The folder of the uv installer, out of PATH of an app started from a shortcut.
UV_INSTALL_PATH: Path = Path.home() / '.local' / 'bin'
UPDATER_PATH: Path = Path(__file__).resolve().parent / 'updater.py'
UPDATED_TO_ENV = 'ANTIDETECT_UPDATED_TO'
REOPEN_ENV = 'ANTIDETECT_REOPEN'
PAGE_ENV = 'ANTIDETECT_PAGE'
UPDATE_LOG_FILE = 'update.log'
ICONS_PATH: Path = Path(__file__).resolve().parent / 'icons'
PASSKEY_EXTENSION_PATH: Path = Path(__file__).resolve().parent / 'passkey_extension'
SIGN_IN_PASSWORD_FIELD = 'input[type="password"]:not([autocomplete="new-password"])'
SIGN_IN_NAMED_FIELD = 'input[autocomplete~="username"]'
SIGN_IN_ADDRESS_PATTERN = r'log-?in|sign-?in|auth|account|session|sso'
SIGN_IN_HTTP_TEXT = 'The site opened without encryption (http://), so nothing is typed.'
SIGN_IN_CHANGED_TEXT = (
    'The page has changed, nothing else is typed. Look at it and press Sign in again.'
)
SIGN_IN_LOCKED_TEXTS: dict[TypedPart, str] = {
    TypedPart.LOGIN: 'The site does not let the app type the login. Copy it from its card.',
    TypedPart.PASSWORD: 'The site does not let the app type the password. Copy it from its card.',
    TypedPart.CODE: 'The site does not let the app type the 2FA code. Copy it from its card.',
}
SIGN_IN_FIELDS: dict[TypedPart, str] = {
    TypedPart.LOGIN: ', '.join((
        SIGN_IN_NAMED_FIELD,
        'input[autocomplete~="email"]',
        'input[type="email"]',
        'input[type="tel"][autocomplete~="tel"]',
        *(
            f'input:is([type="text"], :not([type]))[{attribute}*="{word}" i]'
            for attribute in ('name', 'id')
            for word in ('user', 'login', 'email')
        ),
    )),
    TypedPart.PASSWORD: SIGN_IN_PASSWORD_FIELD,
    TypedPart.CODE: ', '.join((
        'input[autocomplete~="one-time-code"]',
        *(
            f'input:is([type="text"], [type="tel"], [type="number"], :not([type]))'
            f'[{attribute}*="{word}" i]'
            for attribute in ('name', 'id')
            for word in ('otp', '2fa', 'mfa', 'twofactor', 'two_factor', 'verificationcode')
        ),
    )),
}
PASSKEY_WORKER_NAME = '/passkeys.js'
# This abs answers sites about passkeys in the login field as a browser without the vault.
PASSKEY_FEATURE = 'passkey_store'
# This abs tells the program that has started it about each password that a person saves.
SAVED_PASSWORDS_FEATURE = 'saved_passwords'
# ES256, the only algorithm that every site takes.
PASSKEY_ALGORITHM = -7
# Zeros: a site does not learn what keeps the passkey.
PASSKEY_MODEL_ID = bytes(16)
# 'UP', 'UV', 'BE' and 'BS' of WebAuthn: a person has agreed, the key moves and has a copy.
PASSKEY_SIGN_FLAGS = 0b0001_1101
# 'AT' of WebAuthn: the new key is in the answer.
PASSKEY_CREATE_FLAGS = 0b0101_1101
PASSKEY_CREATE_TITLE = 'Create a passkey for {site}?'
PASSKEY_CREATE_TEXT = (
    'Account: {login}. The app keeps the passkey on its page Logins, and all your profiles can '
    'sign in with it.'
)
PASSKEY_KNOWN_TEXT = 'Logins already has a passkey for this account.'
PASSKEY_KNOWN_CONFIRM = 'OK'
PASSKEY_CREATE = 'Create'
# Sites ask for a new passkey by themselves too, right after a sign-in with a password.
PASSKEY_CREATE_NOTE = 'You did not ask for it? Not now changes nothing: you sign in as before.'
PASSKEY_REFUSE = 'Not now'
PASSKEY_SIGN_IN_TITLE = 'Sign in to {site}'
PASSKEY_PICK_TEXT = 'Pick an account.'
PASSKEY_NONE_TEXT = 'Logins has no passkey that this site takes.'
PASSKEY_OTHER_TEXT = 'This site takes only a phone or a security key.'
PASSKEY_OTHER = 'Use a phone or a security key'
# Chromium turns Bluetooth off when the app that starts it has no text about it for macOS.
PASSKEY_KEY_TEXT = 'Here this site takes only a security key.'
PASSKEY_KEY = 'Use a security key'
PASSKEY_AGAIN_TEXT = 'Press the button on the site once more: now the browser itself asks for it.'
PASSKEY_AGAIN_CONFIRM = 'OK'
PASSKEY_CANCEL = 'Cancel'
PASSKEY_USED_IN = 'Used in: {names}'
PASSKEY_UNUSED = 'Not used yet'
PASSKEY_LINK_NOTE = (
    'You use this account in another profile. After the sign-in the site knows that both are yours.'
)
# Texts of Chrome itself: a site reads them in 'error.message'.
PASSKEY_REFUSED_ERROR: dict[str, str] = {
    'name': 'NotAllowedError',
    'message': (
        'The operation either timed out or was not allowed. See: '
        'https://www.w3.org/TR/webauthn-2/#sctn-privacy-considerations-client.'
    ),
}
PASSKEY_KNOWN_ERROR: dict[str, str] = {
    'name': 'InvalidStateError',
    'message': (
        'The user attempted to register an authenticator that contains one of the credentials '
        'already registered with the relying party.'
    ),
}
PASSKEY_ALGORITHM_ERROR: dict[str, str] = {
    'name': 'NotSupportedError',
    'message': (
        'None of the algorithms specified in `pubKeyCredParams` are supported by this device.'
    ),
}
DESKTOP_ENTRY_FILE = 'antidetect-browser-solution.desktop'

ROOT_PATH: Path = Path(__file__).resolve().parent.parent
CHECKOUT_DATA_PATH: Path = ROOT_PATH / 'user_data'
CHECKOUT_EXTENSIONS_PATH: Path = ROOT_PATH / 'extensions'
HOME_DATA_DIR = '.antidetect-browser-solution'
COMMANDS_WITHOUT_DATA: frozenset[str] = frozenset({'fetch', 'doctor'})
SERVER_PORT = 9222
DATA_PATH_ENV = 'ANTIDETECT_HOME'
# Docker on Linux makes the missing './docker-data' of compose.yaml for root.
CLOSED_DATA_TEXT = (
    'The data folder does not open: {error}. The user of the app must own it, in Docker that is '
    '1000: sudo chown 1000 docker-data'
)
NO_SANDBOX_ENV = 'ANTIDETECT_NO_SANDBOX'
DISPLAY_ENVS: tuple[str, ...] = ('DISPLAY', 'WAYLAND_DISPLAY')
VIRTUAL_SCREEN = '1920x1080x24'
# :0, :1 and the next ones belong to the desktop and the VNC servers of the machine.
DISPLAY_NUMBERS: range = range(100, 1000)
TOKEN_ENV = 'ANTIDETECT_TOKEN'
IMPORT_TOKEN_ENV = 'ANTIDETECT_IMPORT_TOKEN'
LOGS_DIR = 'logs'
GUI_LOG_FILE = 'app.log'
# Version 2.10 wrote 'Proxy-Authorization: Basic ...' of proxies there.
OLD_GUI_LOGS = 'gui*.log'
NATIVE_WINDOW_PLATFORMS: frozenset[str] = frozenset({
    'win32',
    'darwin',
})

PROFILES_DIR = 'profiles'
FOLDER_LOCK_FILE = 'folder.lock'
APP_LOCK_FILE = 'app.lock'
AGENT_FILES_DIR = 'files'
SCHEDULE_LOCK_FILE = 'schedule.lock'
WARM_UP_SCHEDULES_FILE = 'warm-up-schedules.json'
PROFILE_FILE = 'profile.json'
PROFILE_ID_PATTERN = r'[0-9a-f]{8}'
HISTORY_FILE = 'history.jsonl'
# The copies of 'backups/' take '*.json' of the data folder: the vault has a folder of its own.
LOGINS_DIR = 'logins'
LOGINS_FILE = 'vault.json'
LOGINS_FILE_FORMAT = 1
LOGINS_KEY_SUFFIX = '.key'
# 'CRYPTPROTECT_UI_FORBIDDEN': a service without a desktop gets an error, not a window.
DPAPI_FLAGS = 1
LOGINS_HALF_PREFIX = '.tmp-'
LOGINS_COPIES_DIR = 'copies'
COPY_TIME_FORMAT = '%Y-%m-%d %H-%M-%S'
CLOSED_COPY_ENDING = ' closed'
LOGINS_LOCK_FILE = 'logins.lock'
LOGINS_PASSWORD_ENV = 'ANTIDETECT_LOGINS_PASSWORD'
LOGINS_KEY_SERVICE = 'AntidetectBrowserSolution logins'
LOGIN_SEPARATORS: tuple[str, ...] = ('\t', ';', '|', ':', ',')
# Headers of Chrome, Firefox, Safari, Bitwarden, 1Password, KeePass, Proton Pass and AdsPower.
LOGIN_COLUMN_NAMES: dict[LoginColumn, tuple[str, ...]] = {
    LoginColumn.SITE: (
        'url',
        'login uri',
        'website',
        'web site',
        'site',
        'domain name',
        'domain',
        'platform',
        'address',
        'сайт',
    ),
    LoginColumn.LOGIN: (
        'username',
        'login username',
        'user name',
        'login name',
        'login',
        'user',
        'email',
        'e-mail',
        'логин',
        'почта',
    ),
    LoginColumn.PASSWORD: ('password', 'login password', 'pass', 'пароль'),
    LoginColumn.TWO_FACTOR: (
        'totp',
        'login totp',
        'otpauth',
        'otp',
        '2fa',
        '2fa key',
        'fakey',
        'ключ 2fa',
    ),
    LoginColumn.BACKUP_CODES: ('backup codes', 'recovery codes', 'запасные коды'),
    LoginColumn.NOTE: ('note', 'notes', 'comments', 'remark', 'заметка'),
}
CLOSED_LOGINS_TEXT = 'The file has logins. Open the page Logins first: {problem}'
# Numbers of 'otpauth-migration://' of Google Authenticator, it knows MD5 too.
MIGRATION_ALGORITHMS: dict[int, str] = {0: 'SHA1', 1: 'SHA1', 2: 'SHA256', 3: 'SHA512'}
MIGRATION_DIGIT_COUNTS: dict[int, int] = {1: 6, 2: 8}
# Names that sites give themselves in a QR code instead of an address.
SITE_BY_ISSUER: dict[str, str] = {
    'adobe': 'adobe.com',
    'adobe id': 'adobe.com',
    'airbnb': 'airbnb.com',
    'amazon': 'amazon.com',
    'amazon web services': 'aws.amazon.com',
    'binance': 'binance.com',
    'bitwarden': 'bitwarden.com',
    'coinbase': 'coinbase.com',
    'discord': 'discord.com',
    'dropbox': 'dropbox.com',
    'ebay': 'ebay.com',
    'epic games': 'epicgames.com',
    'etsy': 'etsy.com',
    'facebook': 'facebook.com',
    'github': 'github.com',
    'gitlab': 'gitlab.com',
    'google': 'google.com',
    'instagram': 'instagram.com',
    'kraken': 'kraken.com',
    'linkedin': 'linkedin.com',
    'microsoft': 'microsoft.com',
    'openai': 'openai.com',
    'paypal': 'paypal.com',
    'pinterest': 'pinterest.com',
    'reddit': 'reddit.com',
    'shopify': 'shopify.com',
    'snapchat': 'snapchat.com',
    'stripe': 'stripe.com',
    'tiktok': 'tiktok.com',
    'twitch': 'twitch.tv',
    'twitter': 'x.com',
    'x': 'x.com',
    'yahoo': 'yahoo.com',
}
# {"kind": "abs-profiles", "format_number": 1, "version": "6.0.0", "salt": "pB1...", ...}
SEALED_FILE_KIND = 'abs-profiles'
SEALED_FILE_FORMAT = 1
# Trap: 6.0 and 6.1 answer to number 2 'The file is from version 6.2.0: update the app…'.
SEALED_CONFIG_FORMAT = 2
SEALED_COMPUTER_FORMAT = 3
SEALED_FILE_SUFFIX = '.absprofiles'
SEALED_CONFIG_SUFFIX = '.absconfig'
PASSWORDS_DIFFER_TEXT = 'The two passwords are not the same.'
TRANSFER_PASSWORD_ENV = 'ANTIDETECT_FILE_PASSWORD'
TRANSFERS_DIR = 'transfers'
NEWER_FILE_TEXT = (
    'The file is from version {version}: update the app on this computer first.'
)
NEWER_BROWSER_TEXT = (
    '{profile} comes from {browser} {version}, and this computer has {version_here}: update '
    '{browser} here first.'
)
PROFILE_PART_KINDS: frozenset[PartKind] = frozenset({
    PartKind.PROFILE,
    PartKind.EXTENSION,
    PartKind.FILE,
})
PREVIOUS_KINDS_BY_KIND: dict[PartKind, frozenset[PartKind]] = {
    PartKind.CONTENTS: frozenset(),
    PartKind.CONFIG: frozenset({PartKind.CONTENTS}),
    PartKind.PROFILE: PROFILE_PART_KINDS | {PartKind.CONTENTS, PartKind.CONFIG},
    PartKind.EXTENSION: PROFILE_PART_KINDS,
    PartKind.FILE: PROFILE_PART_KINDS,
    PartKind.RUN: frozenset(PartKind),
    PartKind.RUN_FILE: frozenset({PartKind.RUN, PartKind.RUN_FILE}),
}
IMPORT_MARK_FILE = 'importing'
CUT_IMPORT_PREFIX = 'cut-'
PROFILES_LOCK_FILE = 'profiles.lock'
EXTENSIONS_LOCK_FILE = 'extensions.lock'
EXTENSIONS_FILE = 'extensions.json'
PROXIES_FILE = 'proxies.json'
PROXIES_LOCK_FILE = 'proxies.lock'
SETTINGS_LOCK_FILE = 'settings.lock'
SETTINGS_FILE = 'settings.json'
WINDOW_PLACE_FILE = 'window-place.json'
TEMPLATES_FILE = 'templates.json'
TEMPLATES_LOCK_FILE = 'templates.lock'
BOOKMARKS_FILE = 'bookmarks.json'
EXTRA_FILE_SUFFIX = '-extra.json'
VERSION_FILE = 'version.json'
LOCAL_SETTINGS_FIELDS: frozenset[str] = frozenset({
    'chrome_path',
    'abs_path',
    'gui_port',
    'legacy_converted',
    'is_chromium_automatic',
    'has_passkeys',
    'one_time',
    'webhook_url',
    'agent_folders',
    'agents_open_network',
})
BACKUPS_DIR = 'backups'
BACKUP_README_FILE = 'README.txt'
BACKUP_PATTERNS: tuple[str, ...] = (
    '*.json',
    'profiles/*/*.json',
    'ai/*.json',
    'ai/*/task.json',
    'ai/lists/*.txt',
)
BACKUP_README = """\
Profiles, proxies, settings and tasks as they were before the first start of version {version}.

The version that you had opens the data folder as it is. Take this copy only when something is
wrong with the profiles after the update:

1. Quit the app.
2. Copy everything from this folder into {data_path}, over the files there.
3. Install the version that you had, such as: uv tool install "antidetect[native]=={old_version}"

Cookies and other data of the browsers and the runs of tasks are not in this copy. They stay in
their folders. The lists in ai/lists have the lines again that tasks took after the update.

This copy has the passwords of your proxies, the keys of your AIs, the values of your tasks and
the 2FA keys of your profiles.
The app does not need this folder: delete it when everything works.
"""
# Version 2.10 writes 'profile.json' and the other files again with only these fields.
FIELDS_OF_2_10_BY_FILE: dict[str, frozenset[str]] = {
    PROFILE_FILE: frozenset({
        'browser',
        'cdp',
        'created_at',
        'data_dir',
        'device',
        'device_table',
        'extensions',
        'fingerprint_config',
        'fingerprint_platform',
        'geolocation',
        'language',
        'last_started_at',
        'lean',
        'legacy',
        'name',
        'notes',
        'profile_id',
        'proxy_id',
        'seed',
        'start_urls',
        'tabs',
        'tags',
        'timezone',
        'webrtc',
        'window_height',
        'window_width',
    }),
    PROXIES_FILE: frozenset({
        'check',
        'created_at',
        'label',
        'proxy_id',
        'rotate_url',
        'tags',
        'url',
    }),
    SETTINGS_FILE: frozenset({
        'abs_path',
        'check_updates',
        'chrome_path',
        'default_browser',
        'gui_port',
        'legacy_converted',
        'restore_tabs',
    }),
}
# 'profile-extra.json' has a copy of them: another value in 'profile.json' is of version 2.10.
FINGERPRINT_FIELDS: frozenset[str] = frozenset({
    'device',
    'device_table',
    'fingerprint_config',
    'seed',
})
# Version 2.10 shows a 'throwaway' profile as any other one: the user can have logged in there.
FIELDS_LOST_IN_2_10: frozenset[str] = frozenset({'throwaway'})
BROWSER_DIR = 'browser'
OLD_BROWSER_DIR_PREFIX = 'browser.old-'
COOKIES_COPY_DIR = 'cookies-copy'
# 'profiles' can be a disk of its own, a folder moves in one step only inside one disk. Version 5.4
# looks for 'profiles/trash/profile.json' and goes on without it.
TRASH_DIR = 'trash'
TRASH_FILE = 'trash.json'
TRASH_DAYS = 30
# Trap: a deletion of thousands of files can stop halfway, the rest is no profile any more.
DELETED_DIR_PREFIX = 'deleted-'
# What a browser makes again by itself. 'Service Worker' and 'IndexedDB' keep logins of sites.
BROWSER_CACHE_DIRS: tuple[str, ...] = (
    'Cache',
    'Code Cache',
    'DawnCache',
    'DawnGraphiteCache',
    'DawnWebGPUCache',
    'GPUCache',
    'GrShaderCache',
    'GraphiteDawnCache',
    'Media Cache',
    'ShaderCache',
    'component_crx_cache',
    'extensions_crx_cache',
)
TRASHED_PROFILE_HINT = (
    'It stays in the trash for {days} days. Take it back: antidetect trash restore {trash_id}'
)
RESTORED_NAME_TEXT = 'Another profile is called {name} now, so this one is {new_name}.'
RESTORED_PORT_TEXT = (
    'Another profile has taken its port of the proxy, so its IP changes at the next start.'
)
RESTORED_PROXY_TEXT = 'Its proxy is deleted: choose another one before you open the profile.'
RESTORED_EXTENSIONS_TEXT = 'It opens without extensions that are deleted: {names}.'
UNREADABLE_TRASH_TEXT = (
    'The file profile.json of {name} is damaged, the profile cannot come back.'
)
TRASHED_FOLDER_BUSY_TEXT = (
    'Another program holds files of {profile}, so it stays as it is. Close that program and try '
    'again.'
)
OLDER_BROWSER_TEXT = (
    '{profile} was open in version {data_version} of its browser, here is {browser} {version}. An '
    'older browser can delete the cookies and logins of a newer one for good: update {browser} or '
    'give the profile the browser that it had'
)
SPREADSHEET_SIGN = b'PK\x03\x04'
OLD_SPREADSHEET_SIGN = b'\xd0\xcf\x11\xe0'
# Excel writes signs that XML cannot have by their number: '_x000D_', '_x005F_' is '_'.
EXCEL_ESCAPE_PATTERN: re.Pattern = re.compile(r'_x(00[01][0-9A-Fa-f]|005F)_')
DAMAGED_SPREADSHEET_TEXT = (
    'This Excel file is damaged: open it, save it again, or copy its cells and paste them here'
)
LARGE_SPREADSHEET_TEXT = 'This Excel file is too large: split it into smaller ones'
OLD_SPREADSHEET_TEXT = (
    'This Excel file has a password or the old format .xls: save it as .xlsx without a password'
)
UNKNOWN_SPREADSHEET_TEXT = 'This is no table: save it as .xlsx or CSV'

EXTENSION_PAGE_URL = 'https://chromewebstore.google.com/detail/{extension_id}'
IMPORT_PROFILE_LIMIT = 2_000
# Trap: 'Login', 'Password', 'IP', 'Port' is an account and its proxy, 'IP', 'Port', 'Login',
# 'Password' is one proxy.
IMPORT_TITLES_PATH: Path = Path(__file__).resolve().parent / 'import_titles.json'
# Trap: 'Ad' is a name in Turkish and 'Pasta' a folder in Portuguese, and a list without titles can
# have such a profile in its first line.
DOUBTFUL_TITLES: frozenset[str] = frozenset({'ad', 'ten', 'not', 'pasta', 'porta'})
# Unicode has no accent in the Turkish 'ı' and the Vietnamese 'đ'.
LETTER_BY_ODD_LETTER: dict[int, str] = str.maketrans({'ı': 'i', 'đ': 'd'})
# AdsPower: 'acc_id=7', a line for each field, a line of stars after each profile.
IMPORT_BLOCK_KEYS: frozenset[str] = frozenset({
    'acc_id',
    'id',
    'group',
    'name',
    'remark',
    'tag',
    'tab',
    'platform',
    'username',
    'password',
    'fakey',
    'cookie',
    'proxytype',
    'ipchecker',
    'proxy',
    'proxyurl',
    'proxyid',
    'ip',
    'countrycode',
    'regioncode',
    'citycode',
    'ua',
    'resolution',
})
IMPORT_BLOCK_PATTERN: re.Pattern = re.compile(
    r'^[ \t]*(?P<key>[a-z_]+)[ \t]*=(?P<text>.*)$|^[ \t]*(?P<end>\*{5,})[ \t]*$',
)
# Without '(?<![,;])' a cell of 100 000 commas takes minutes.
IMPORT_PAGE_PATTERN: re.Pattern = re.compile(
    r'[\s|]+|(?<![,;])[,;]+(?=\s|https?://|www\.)',
)
IMPORT_HOST_PATTERN: re.Pattern = re.compile(r'(?:https?://)?[\w-]+(?:\.[\w-]+)+(?:[:/?#]\S*)?')
# AdsPower: 'Cookie is too long' in a table for cookies over the 32,767 letters of a cell.
IMPORT_LONG_COOKIES_PATTERN: re.Pattern = re.compile(r'cookie is too long', re.IGNORECASE)
# A line of a seller: 'ann:pass:1.2.3.4:80:bob:pw', 'ann|pass|2FA|ann@mail.example|pass'. Its login
# is not 'ann pass', 'pass#1' or the 'https' of 'https://shop.example/ann:pass'.
PACKED_LOGIN_PATTERN = r'(?!https?$)[\w.@+-]+'
# An email and a year of birth, 'ann@mail.example:1990'.
PACKED_BIRTH_PATTERN = r'@[^:@]*[a-z][^:@]*:(?:19|20)\d\d$'
PACKED_SITE_PATTERN = r'(?:https?://)?[\w-]+(?:\.[\w-]+)+(?:/\S*)?'
# '1.2.3.4', 'gateway:99999', 'gw.example' behind a login and a password, '[2001:db8::1]' and
# 'socks4://'.
PACKED_PROXY_PATTERN = (
    r'(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?![\d.])'
    r'|[a-z][\w-]*[:|;]\d{2,5}(?!\w)'
    r'|[:|;][^:|;]*[:|;][\w-]+(?:\.[\w-]+)*\.[a-z]{2,}(?:$|[:|;])'
    r'|\[[0-9a-f.]*:[0-9a-f:.]*\]'
    r'|\w://'
)
# '[{"name": "sid"', 'sid=1&lang=de' with any sign between them and '.shop.example|TRUE|/|FALSE'.
PACKED_COOKIES_PATTERN = (
    r'[\[{]\s*[\[{"]'
    r'|=[^;|]*[;|]\s*[\w.-]+='
    r'|\|(?:TRUE|FALSE)\|/'
)
# '1.2.3.4:108000:bob:pw', 'gateway:8000', 'gateway:80:bob:pw', 'bob:pw@gateway:8000',
# '[2001:db8::1]:99999' and 'vless://'. '2026-12-29T10:30:00' and 'a4:83:e7:11:22:33' are none.
PROXY_LIKE_PATTERN = (
    r'(?:(?:[\w-]+\.)+[\w-]+|\[[0-9a-f:.]+\]):\d{2,6}(?:-\d+)?(?::\S+)?'
    r'|[a-z][\w-]*:(?:\d{4,5}(?:-\d+)?|(?:80|\d{3,5}(?:-\d+)?):[^\s:]+:[^\s:]+)'
    r'|[^\s:@]+:[^\s:@]+@[\w.-]+:\d{2,6}'
    r'|(?:socks\w*|ssh|ssr?|vless|vmess|trojan|hysteria2?|hy2|tuic|wireguard|wg)://\S+'
)
# 'https://shop.example:8443/login', the password of 'http://bob:p/w@1.2.3.4:80' can have a '/' too.
SITE_PAGE_PATTERN = r'https?://[^/@]+/[^@]+'
# '1.2.3.4' or 'gw.example' in a cell and its port in the next one. '120.0.6099.109' and '1920' are
# a version and a width.
PROXY_HOST_CELL_PATTERN = r'\d{1,3}(?:\.\d{1,3}){3}|(?:[\w-]+\.)+[a-z]{2,}'
PROXY_PORT_CELL_PATTERN = r'80|\d{3,6}(?:-\d{3,5})?'
PROXY_SCHEME_PATTERN = r'(.*)[:|;,\s]+((?:https?|socks[45]h?)://.+)'
PACKED_LINE_TEXT = (
    'It is not clear what the name is here. Put the values into columns with the titles Name and '
    'Proxy'
)
PACKED_WORDS_PATTERN = r'[^\W\d_]+(?: (?:[^\W\d_]+|\d+))+'
PACKED_WORDS_TEXT = 'Are these names? Write Name in the first line'
PROXY_FORMAT_ERROR = (
    'This is not a proxy address. Use host:port, host:port:user:pass or '
    'socks5://user:pass@host:port.'
)
UNTITLED_PROXY_TEXT = 'There is a proxy in "{title}". Give this column the title Proxy'
PACKED_REST_TEXT = 'The password and the rest of this line are not taken'
UNREADABLE_LINE_COOKIES_TEXT = 'Its cookies cannot be read. {reason}'
NO_PROXY_TYPES: frozenset[str] = frozenset({'noproxy', 'no', 'none', 'direct', 'local', 'off'})
PROXY_TITLE_PATTERN = r'proxy|прокси|проксі|代理|プロキシ|프록시'
IMPORT_LOST_PROXY_TEXT = (
    'The app does not understand its proxy, and without one sites see your own IP'
)
PROXY_PART_FIELDS: frozenset[str] = frozenset({
    'proxy_type',
    'proxy_port',
    'proxy_username',
    'proxy_password',
})
EMPTY_IMPORT_TEXT = 'There are no profiles here'
LARGE_IMPORT_TEXT = (
    'These are {count} profiles, at most {limit} fit into one import: split the file'
)
IMPORT_TAKEN_TEXT = 'You have a profile with this name'
SEALED_FILE_TEXT = 'It has its own password: choose this file alone'
UNKNOWN_FILE_TEXT = (
    'The app does not know this file: it takes Excel, CSV, the text file of AdsPower and files '
    'with cookies'
)
SETTINGS_FILE_TEXT = 'This file has the settings of a computer: import it in Settings'
BAD_COOKIES_FILE_TEXT = 'No cookie of this file is good. The first one: {reason}'
LONELY_COOKIES_TEXT = (
    'No line of the tables fits it, so its proxy is not known. Without a proxy sites see your own '
    'IP: choose this file alone if this is right'
)
BARE_LIST_TEXT = 'The app finds no proxies and no cookies in it: choose this file alone'
IMPORT_SAVED_PROXY_TEXT = (
    'Its proxy is saved in the other program and the file has only its number: put the address '
    'into the column proxy'
)
IMPORT_HIDDEN_PASSWORD_TEXT = 'The file has no password of its proxy, and it is not saved here'
IMPORT_NUMBERED_TEXT = 'The name is taken, the profile is called {name}'
IMPORT_PAGES_TEXT = 'Not a web address: {pages}'
IMPORT_COOKIES_TEXT = 'Without cookies. {reason}'
IMPORT_LONG_COOKIES_TEXT = (
    'AdsPower puts no long cookies into a table: export the profiles as a text file there'
)
LOST_RUNS_TEXT = 'Results whose tasks are not on this computer are left out: {count}.'
CHECK_COPY_PREFIX = 'antidetect-check-'
SCRIPT_BROWSER_PREFIX = 'antidetect-script-'
# chrome://downloads opens a file with the program of the computer, chrome://policy/test takes the
# blocklist away, and the scripts of devtools:// can ask the browser for any file. Chrome lets a
# page of 'http://127.0.0.1:52114/json/version' connect to the CDP port there, those of other hosts
# not. The same port answers to 'http://0.0.0.0:52114' and 'http://[::ffff:127.0.0.1]:52114', which
# Chrome writes as '[::ffff:7f00:1]'.
FILE_PAGE_PATTERNS: tuple[str, ...] = (
    'file://*',
    'chrome://*',
    'chrome-untrusted://*',
    'devtools://*',
    '127.0.0.1',
    'localhost',
    '[::1]',
    '0.0.0.0',
    '[::]',
    '[::ffff:7f00:1]',
    '[::ffff:0:0]',
)
# Chrome shows the list of its address bar with 'chrome://omnibox-popup.top-chrome/'. Blocked, it is
# one more tab for a client, in front of the first one.
SAFE_PAGE_PATTERNS: tuple[str, ...] = (
    'chrome://newtab',
    'chrome://new-tab-page',
    'chrome://top-chrome',
)
# Chrome on macOS and Linux links it to 'host-pid' while it runs in the folder.
CHROME_LOCK_FILE = 'SingletonLock'
# Docker names a container by its id. Chrome takes the lock of another container,
# 'fa5f29ff77cc-42', for another computer and quits with exit code 21, or for its own when it has
# the process id 42 here: then two browsers write to one folder.
CONTAINER_HOST_PATTERN = r'[0-9a-f]{12}'
# A running Chrome holds fcntl locks on five of these files: other containers of the computer see
# them, and they go away with the process.
DATABASE_LOCKS_PATTERN = 'Default/*/LOCK'
# Chrome on Windows holds it open while it runs, and it disappears with the process.
WINDOWS_CHROME_LOCK_FILE = 'lockfile'
# Chrome writes {"user_experience_metrics.stability.exited_cleanly":false,…} into this file when it
# starts and true when it quits. 'exit_type' in Preferences turns 'Crashed' 10 s after a start.
CLEAN_EXIT_FILE = 'Variations'
CLEAN_EXIT_KEY = 'user_experience_metrics.stability.exited_cleanly'
BROWSER_CRASHED_TEXT = 'The browser has crashed'
DEVTOOLS_PORT_FILE = 'DevToolsActivePort'
# Chrome on macOS encrypts cookies and passwords. The switch --use-mock-keychain of patchright makes
# the password of the keychain a constant. Since Chrome 158 a folder other than its default one has
# its own salt and the tag 'v11': a browser deletes the cookies with the tag of the other key.
COOKIE_KEY_PASSWORD = b'mock_password'
COOKIE_KEY_ITERATIONS = 1003
COOKIE_KEY_SALT_BY_TAG: dict[str, bytes] = {'v10': b'saltysalt', 'v11': b'pepper'}
FOLDER_KEY_MAJOR_VERSION = 158
ENCRYPTED_COLUMNS: dict[str, tuple[str, str]] = {
    'Cookies': ('cookies', 'encrypted_value'),
    'Login Data': ('logins', 'password_value'),
}
# Chrome stores a cookie with one of these prefixes only with the fields that the prefix promises.
HOST_COOKIE_PREFIX = '__host-'
SECURE_COOKIE_PREFIXES: tuple[str, ...] = ('__host-', '__secure-', '__http-')
HTTP_ONLY_COOKIE_PREFIXES: tuple[str, ...] = ('__http-', '__host-http-')
COOKIE_HOST_PATTERN = r'[a-z0-9_-]+(\.[a-z0-9_-]+)*'
COOKIE_REFUSED_PATTERN = r'[\x00-\x1f\x7f;\ud800-\udfff]'
# '[{"name": "sid", ...', '.shop.example' with TRUE after a tab. A path has no such thing.
COOKIE_TEXT_PATTERN = r'^\s*([\[{]|$)|[\n\t;]'
COOKIE_HEADER_PATTERN = r'(cookie:\s*)?[^\s=;<>]+=[^;]*(;|$)'
COOKIE_SIZE_LIMIT = 4096
COOKIE_PATH_SIZE_LIMIT = 1024
# Chrome on Windows moves the files of its network into 'Default/Network' and leaves an empty mark
# there. With the mark Chrome of macOS and Linux takes this folder too, without it 'Default'.
NETWORK_FOLDER_MARK = 'Default/Network/NetworkDataMigrated'
COOKIE_FILES: tuple[str, ...] = ('Default/Network/Cookies', 'Default/Cookies')
BOUND_LOGIN_FILES: tuple[str, ...] = (
    'Default/Network/Device Bound Sessions',
    'Default/Device Bound Sessions',
)
VISITS_FILE = 'Default/History'
PASSWORDS_FILE = 'Default/Login Data'
PASSWORD_COUNT_QUERY = 'SELECT COUNT(*) FROM logins WHERE blacklisted_by_user = 0'
# Chrome encrypts 'Cookies' and 'Login Data' with a key of the computer, and on Windows and macOS it
# resets 'Secure Preferences' with the signature of another one.
MOVED_BROWSER_FILES: tuple[str, ...] = (
    'Last Version',
    'Default/Bookmarks',
    'Default/Favicons',
    'Default/History',
    'Default/MediaDeviceSalts',
    'Default/Top Sites',
)
MOVED_BROWSER_FOLDERS: tuple[str, ...] = (
    'Default/File System',
    'Default/IndexedDB',
    'Default/Local Extension Settings',
    'Default/Local Storage',
    'Default/Sync Extension Settings',
    'Default/WebStorage',
)
# 'WebStorage/1/CacheStorage' has what a service worker has loaded: it loads that again.
CACHE_FOLDER_NAMES: frozenset[str] = frozenset({'CacheStorage'})
# LevelDB makes 'LOCK' and 'LOG' again at every start.
LEVELDB_SERVICE_FILES: frozenset[str] = frozenset({'LOCK', 'LOG', 'LOG.old'})
SQLITE_FILE_SUFFIXES: tuple[str, ...] = ('', '-journal', '-wal')
MOVED_PREFERENCES: tuple[tuple[str, ...], ...] = (
    ('bookmark_bar',),
    ('extensions', 'block_external_extensions'),
    ('partition',),
    ('profile', 'content_settings'),
    ('profile', 'default_content_setting_values'),
)
# Windows cannot have the file 'a:b', 'con' or 'a.'.
MOVED_NAME_PATTERN: re.Pattern[str] = re.compile(
    r'(?!(?:con|prn|aux|nul|com\d|lpt\d)(?:\.|$))[^\\/:*?"<>|\x00-\x1f]{0,254}[^\\/:*?"<>|\x00-\x20.]',
    re.IGNORECASE,
)
# chrome://settings/content/automaticDownloads, 'profile.default_content_setting_values'.
SEVERAL_FILES_SETTING = 'automatic_downloads'
CONTENT_SETTING_ALLOW = 1
SHORT_ID_PATTERN: re.Pattern[str] = re.compile(r'[0-9a-f]{8}')
OPEN_PROFILE_EXPORT_TEXT = '{profile} is open: close it before the export'
THROWAWAY_EXPORT_TEXT = (
    '{profile} vanishes when it closes: press Keep beside its name before the export'
)
# Chrome deletes visits older than 90 days a moment after its start.
VISIT_AGE_LIMIT_US = 90 * 24 * 60 * 60 * 1_000_000  # 90 days
VISIT_FILE_SIZE_LIMIT = 500_000_000
DATABASE_MARK = b'SQLite format 3\x00'
ARCHIVE_MARK = b'PK\x03\x04'
# The low byte of 'transition' of Chrome: 0 a link, 1 a typed address, 2 a bookmark, 3 and 4 frames,
# 10 the word of a search engine. 0x10000000 and 0x20000000 mark the first and the last page of a
# redirect: a click on a link is 805306368.
LINK_VISIT = 0x30000000
TYPED_VISIT = 0x30000001
BOOKMARK_VISIT = 0x30000002
VISIT_KIND_MASK = 0xFF
CHROME_VISITS_QUERY = """
SELECT urls.url, urls.title, visits.visit_time, visits.transition
FROM visits JOIN urls ON urls.id = visits.url
WHERE visits.transition & 536870912 AND visits.transition & 255 NOT IN (3, 4, 10)
"""
# Firefox hides the first page of a redirect. 'visit_type': 1 a link, 2 a typed address, 3 a
# bookmark, 4 and 8 frames, 5 and 6 the last page of a redirect, 7 a download, 9 a reload.
FIREFOX_VISITS_QUERY = """
SELECT moz_places.url, moz_places.title, moz_historyvisits.visit_date, moz_historyvisits.visit_type
FROM moz_historyvisits JOIN moz_places ON moz_places.id = moz_historyvisits.place_id
WHERE moz_places.hidden = 0 AND moz_historyvisits.visit_type NOT IN (4, 7, 8, 9)
"""
VISIT_BY_FIREFOX_TYPE: dict[int, int] = {2: TYPED_VISIT, 3: BOOKMARK_VISIT}
PROFILE_BOOKMARKS_FILE = 'Default/Bookmarks'
# Chrome writes both files, 159 reads the open one and 160 the encrypted one. Without the encrypted
# file it takes the open one and encrypts it again.
ENCRYPTED_BOOKMARKS_FILE = 'Default/EncryptedBookmarks2'
BOOKMARK_ROOTS: tuple[tuple[str, str, str], ...] = (
    ('bookmark_bar', 'Bookmarks bar', '0bc5d13f-2cba-5d74-951f-3f233fe6c908'),
    ('other', 'Other bookmarks', '82b081ec-3dd3-529c-8475-ab6c344590dd'),
    ('synced', 'Mobile bookmarks', '4cf2e351-0e85-532b-bb37-df045d8f8d0f'),
)
BOOKMARK_LIMIT = 1000
# 'Amazon https://amazon.example/' or 'amazon.example'.
BOOKMARK_LINE_PATTERN = r'(?:(?P<title>.*?)[\s—–|-]+)?(?P<url>(?:https?|chrome)://\S+)'
BOOKMARK_HOST_PATTERN = (
    r'(?:(?P<title>.*?)[\s—–|-]+)?(?P<url>(?:[\w-]+\.)+[a-z]{2,}(?:[:/?#]\S*)?)'
)
BOOKMARK_FOLDER_SEPARATOR = ' / '
# 'https://shop.example/item?id=7': the scheme, the host with its port, the rest. Half of an emoji,
# '\ud83d' in JSON, goes into no database.
WEB_ADDRESS_PATTERN = r'(https?)://([^\s/?#\ud800-\udfff]+)([/?#][^\s\ud800-\udfff]*)?'
VISIT_FILES_TEXT = (
    'Choose the file History of Chrome, Edge, Brave or Opera, places.sqlite of Firefox, or the '
    'export of Google Takeout or Safari.'
)
NO_VISITS_TEXT = f'There is no browsing history in this file. {VISIT_FILES_TEXT}'
VISIT_FOLDER_TEXT = 'This is a folder. Choose the file with the history in it.'
VISIT_ARCHIVE_TEXT = 'This archive does not open. Unpack it and choose the file with the history.'
CLOSED_VISITS_TEXT = (
    'This file cannot be read: {reason}. Close its browser and try again, or choose a copy of the '
    'file.'
)
ENCRYPTED_VISITS_TEXT = (
    'Google has no pages in this file: "Your data is encrypted and cannot be exported". Take the '
    'file History of the browser itself.'
)
DAMAGED_VISITS_TEXT = (
    'This history file is damaged, or its browser was writing it. Close the browser and try again.'
)
DAMAGED_OWN_VISITS_TEXT = (
    'The history file of {profile} is damaged. Delete it and try again: {path}'
)
NO_VISITS_MADE_TEXT = (
    'The browser of {profile} has made no history file. Start the profile, stop it and try again.'
)
OPEN_PROFILE_VISITS_TEXT = (
    '{profile} is open, and an open browser keeps its history file to itself: close it first'
)
# Folders of browsers with a folder for each person inside: 'Google/Chrome/Profile 1/History'.
CHROMIUM_FOLDERS_BY_PLATFORM: dict[str, dict[str, str]] = {
    'darwin': {
        'Google Chrome': '~/Library/Application Support/Google/Chrome',
        'Microsoft Edge': '~/Library/Application Support/Microsoft Edge',
        'Brave': '~/Library/Application Support/BraveSoftware/Brave-Browser',
        'Opera': '~/Library/Application Support/com.operasoftware.Opera',
        'Vivaldi': '~/Library/Application Support/Vivaldi',
        'Yandex Browser': '~/Library/Application Support/Yandex/YandexBrowser',
        'Chromium': '~/Library/Application Support/Chromium',
    },
    'linux': {
        'Google Chrome': '~/.config/google-chrome',
        'Microsoft Edge': '~/.config/microsoft-edge',
        'Brave': '~/.config/BraveSoftware/Brave-Browser',
        'Opera': '~/.config/opera',
        'Vivaldi': '~/.config/vivaldi',
        'Yandex Browser': '~/.config/yandex-browser',
        'Chromium': '~/.config/chromium',
        'Chromium (snap)': '~/snap/chromium/common/chromium',
    },
    'win32': {
        'Google Chrome': '${LOCALAPPDATA}/Google/Chrome/User Data',
        'Microsoft Edge': '${LOCALAPPDATA}/Microsoft/Edge/User Data',
        'Brave': '${LOCALAPPDATA}/BraveSoftware/Brave-Browser/User Data',
        'Opera': '${APPDATA}/Opera Software/Opera Stable',
        'Vivaldi': '${LOCALAPPDATA}/Vivaldi/User Data',
        'Yandex Browser': '${LOCALAPPDATA}/Yandex/YandexBrowser/User Data',
        'Chromium': '${LOCALAPPDATA}/Chromium/User Data',
    },
}
PROFILES_OF_NOBODY: frozenset[str] = frozenset({'Guest Profile', 'System Profile'})
# Ubuntu gives Firefox as a snap with a home of its own, '~/snap/firefox/common'.
FIREFOX_FOLDERS_BY_PLATFORM: dict[str, tuple[str, ...]] = {
    'darwin': ('~/Library/Application Support/Firefox/Profiles',),
    'linux': (
        '~/.mozilla/firefox',
        '~/.config/mozilla/firefox',
        '~/snap/firefox/common/.mozilla/firefox',
    ),
    'win32': ('${APPDATA}/Mozilla/Firefox/Profiles',),
}
# Chrome 159 deletes a file of version 22 (March 2024) or older with every cookie in it.
COOKIE_DOMAINS_QUERY = """
SELECT host_key FROM cookies
JOIN meta ON meta.key = 'version' AND CAST(meta.value AS INTEGER) > 22
WHERE has_expires = 0 OR expires_utc > ?
"""
COOKIE_COUNT_QUERY = 'SELECT count(*) FROM cookies WHERE last_update_utc >= ?'
# '.shop.example' and 'shop.example' are one site.
COOKIE_SITES_QUERY = "SELECT count(*), count(DISTINCT ltrim(host_key, '.')) FROM cookies"
# A visitor who is not signed in has 'NID' and 'AEC' there, a sign-out deletes 'SID'.
GOOGLE_LOGIN_QUERY = """
SELECT 1 FROM cookies WHERE host_key = '.google.com' AND name = 'SID'
"""
# 'Storage.setCookies' leaves 0 here, and Chrome deletes such cookies first when it has over 3300.
COOKIE_ACCESS_QUERY = """
UPDATE cookies SET last_access_utc = creation_utc WHERE last_access_utc = 0
"""
COOKIES_REFUSED_ERROR = 'Invalid cookie fields'
REFUSED_COOKIE_REASON = 'the browser refuses it'
LOST_COOKIE_REASON = (
    'the browser did not keep it, its limit is about 180 cookies of one site and 3300 in all'
)
UNREADABLE_COOKIES_TEXT = (
    'Cookies of {profile} that {browser} cannot read: {count}. Another computer or a newer browser '
    'saved them.'
)
UNREADABLE_IMPORT_TEXT = (
    'A start of the profile deletes them for good. Start it once, then import again.'
)
LEFT_OUT_COOKIES_TEXT = (
    'Left out: {count}. cookies.txt has no place for partitioned cookies, JSON has.'
)
BOUND_LOGINS_TEXT = (
    'Tied to this profile: the login of {sites}. It stops working in another browser within '
    'minutes.'
)
STORAGE_LEFT_OUT_TEXT = (
    'The file has localStorage too, it is not taken: a site that keeps its login there asks for '
    'it again.'
)
DAMAGED_COOKIES_TEXT = (
    'The file with the cookies of {profile} is damaged. Start the profile once: its browser '
    'deletes the file and makes a new one.'
)
# Extensions write 'expirationDate', Playwright and Puppeteer 'expires', Selenium 'expiry'.
COOKIE_DATE_KEYS: tuple[str, ...] = ('expirationDate', 'expires', 'expiry')
SAME_SITE_BY_NAME: dict[str, str] = {
    'strict': 'Strict',
    'lax': 'Lax',
    'none': 'None',
    'no_restriction': 'None',
}
EXTENSION_SAME_SITE_BY_NAME: dict[str | None, str] = {
    'Strict': 'strict',
    'Lax': 'lax',
    'None': 'no_restriction',
    None: 'unspecified',
}
NETSCAPE_HEADER = '# Netscape HTTP Cookie File\n# https://curl.se/docs/http-cookies.html\n'
NETSCAPE_HTTP_ONLY_MARK = '#HttpOnly_'
# '.shop.example TRUE / TRUE 1800532535 sid a1', with tabs or, copied from a page, with spaces.
NETSCAPE_LINE_PATTERN = r'\S+\s+(TRUE|FALSE)\s+/'
NETSCAPE_COLUMN_COUNT = 10
# "On startup: Continue where you left off". Chrome on Windows signs this setting and resets one
# written into its files, so its own settings page writes it.
RESTORE_ON_STARTUP_LAST = 1
STARTUP_SETTING_URL = 'chrome://settings/onStartup'
STARTUP_SETTING_SCRIPT = (
    f'chrome.settingsPrivate.setPref("session.restore_on_startup", {RESTORE_ON_STARTUP_LAST})'
)
NEW_TAB_URL = 'chrome://newtab/'
EXTENSIONS_DIR = 'extensions'
PICKED_EXTENSIONS_DIR = 'picked_extensions'
NEW_EXTENSION_PREFIX = '.new-'
# Version 5.4 skips the folders of this prefix too: '.new-previous-sample-wallet'.
PREVIOUS_EXTENSION_PREFIX = f'{NEW_EXTENSION_PREFIX}previous-'
# 'background/sw.js' -> 'background/sw.1f3a9c2b.js', the usual name of a bundle.
WORKER_LOADER_PATTERN = r'(?P<stem>.+)\.[0-9a-f]{8}(?P<suffix>\.[^./]+)'
EXTENSION_UPDATES_DIR = 'extension_updates'
MANIFEST_FILE = 'manifest.json'
CRX_MAGIC = b'Cr24'
CRX_VERSION = 3
LEFT_OUT_FILE_NAMES: frozenset[str] = frozenset({'.DS_Store', '.git', '__MACOSX'})
# '"https://a.example"' in a string of JSON, '// a comment' or '/* a comment */' of Chrome.
JSON_PART_PATTERN = r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/'
# '<all_urls>', '*://*/*', 'https://shop.example/*' among the permissions of Manifest V2.
PAGE_PATTERN = r'<all_urls>|[a-z*]+://'
# '<all_urls>', '*://*/*', 'https://*/' in the permissions of an extension.
EVERY_PAGE_PATTERN = r'<all_urls>|(\*|https?)://\*/.*'
NO_MANIFEST_TEXT = (
    'There is no manifest.json in it: take the folder or the archive of the extension itself.'
)
BROKEN_ARCHIVE_TEXT = (
    'The archive is damaged or has a password. Unpack it yourself and take its folder.'
)
DAMAGED_CRX_TEXT = 'This .crx is damaged: download it again.'
UNSIGNED_CRX_TEXT = (
    'The signature of this .crx does not match its files: it did not download whole, or somebody '
    'has changed it. Take it again from its author or the Chrome Web Store.'
)
# 'https://chromewebstore.google.com/detail/ublock-origin-lite/ddkjiahejlhfcafbddmgiahcphecmpfh'.
WEB_STORE_LINK_PATTERN = (
    r'(?:https?://)?(?:chromewebstore\.google\.com|chrome\.google\.com/webstore)'
    r'/detail/(?:[^/?#\s]+/)?([a-p]{32})(?![a-z])'
)
WEB_STORE_URL = (
    'https://clients2.google.com/service/update2/crx?response=redirect&acceptformat=crx3'
    '&prodversion={version}&x=id%3D{extension_id}%26uc'
)
WEB_STORE_ID_PATTERN = r'[a-p]{32}'
WEB_STORE_CHECK_URL = (
    'https://clients2.google.com/service/update2/crx?response=updatecheck&acceptformat=crx3'
    '&prodversion={version}'
)
# "update_url" of an extension that comes from the Chrome Web Store.
WEB_STORE_PAGE_URL = 'https://chromewebstore.google.com/category/extensions'
WEB_STORE_UPDATE_HOST = 'clients2.google.com'
WEB_STORE_FAILED_TEXT = (
    'The Chrome Web Store does not answer: {reason}. Try again, or download the .crx yourself.'
)
WEB_STORE_GONE_TEXT = (
    'The Chrome Web Store does not have this extension, or no version of it for this browser.'
)
WEB_STORE_SIZE_TEXT = 'The extension is over 300 MB.'
WEB_STORE_UNSIGNED_TEXT = (
    'The file that came is not signed by the author of this extension. The app did not add it.'
)
CRX_SIGNATURE_CONTEXT = b'CRX3 SignedData\x00'
# RFC 8017, 9.2: '30 31 30 0d 06 09 …' stands before a SHA-256 digest in a signature.
SHA256_SIGNATURE_PREFIX: bytes = bytes.fromhex('3031300d060960864801650304020105000420')
LINK_IN_ARCHIVE_TEXT = (
    'The archive has a link in place of a file: {name}. Unpack it yourself and take its folder.'
)
MISSING_EXTENSION_TEXT = 'The app has no extension "{name}". It has: {known_names}'
EXTENSION_IN_USE_TEXT = 'Close {names} first: {title} is loaded there.'
LEGACY_PICKLE_FILE = 'profiles.pkl'
LEGACY_STATE_FILE = 'legacy.json'
# No saved proxy has this id: a profile of 1.x with 'socks4://' asks for another proxy at its start
# and does not open with the IP of the computer.
UNCONVERTED_PROXY_ID = 'of-version-1'

PROXY_SCHEMES: frozenset[str] = frozenset({
    'http',
    'https',
    'socks5',
    'socks5h',
})
# Sellers write https:// for an HTTP proxy that tunnels HTTPS, not for TLS to the proxy itself.
PROXY_SCHEME_BY_ALIAS: dict[str, str] = {
    'https': 'http',
    'socks5h': 'socks5',
}
# Links of one's own server, as Xray, v2rayN, Shadowsocks, Hysteria 2 and WireGuard write them.
LINK_SCHEME_BY_ALIAS: dict[str, str] = {
    'vless': 'vless',
    'vmess': 'vmess',
    'trojan': 'trojan',
    'ss': 'ss',
    'hysteria2': 'hysteria2',
    'hy2': 'hysteria2',
    'wireguard': 'wireguard',
    'wg': 'wireguard',
}
# 'trojan://…@203.0.113.7:443 trojan://…@203.0.113.8:443' would be one server with a wrong name.
NEXT_LINK_PATTERN = rf'(?i)[\s,;|](?:{"|".join(LINK_SCHEME_BY_ALIAS)})://'
LINK_TITLE_BY_SCHEME: dict[str, str] = {
    'vless': 'VLESS',
    'vmess': 'VMess',
    'trojan': 'Trojan',
    'ss': 'Shadowsocks',
    'hysteria2': 'Hysteria 2',
    'wireguard': 'WireGuard',
}
LINK_PATTERN = r'(\w+)://(.+)'
# 'uuid@[2001:db8::1]:443/?type=ws&security=tls', 'key@203.0.113.7:443,5000-6000/'.
LINK_ADDRESS_PATTERN = (
    r'(?:(?P<user>[^?]*)@)?(?P<host>\[[\da-fA-F:.]+\]|[^\s:/?@]+)(?::(?P<ports>[\d,-]+))?/?'
    r'(?:\?(?P<query>.*))?'
)
LINK_UNKNOWN_TEXT = 'This {title} link is not complete: copy it again, whole'
LINK_VALUE_TEXT = 'The app cannot use this {title} link: it does not know {name}={value}'
LINK_DAMAGED_TEXT = 'The {name} of this {title} link is damaged: copy the link again'
LINK_TYPE_TEXT = (
    'The app does not know links of the type {scheme}: use vless, vmess, trojan, ss, hysteria2 or '
    'wireguard'
)
WIREGUARD_PEERS_TEXT = 'This WireGuard file has several servers, one is needed'
# 'https://sub.example/s/4f2c1b' and 'https://sub.example/?token=4f2c1b', a proxy has no path.
SUBSCRIPTION_PATTERN = r'(?i:https?)://[^\s/?#@]+(?:/[^\s?#]|/?\?)\S*'
SUBSCRIPTION_SIZE_LIMIT = 8 * 1024 * 1024
# 'proxies:\n  - name: …' of Clash, '{"outbounds": …' of sing-box, '<html>' of a page for people.
FOREIGN_SUBSCRIPTION_PATTERN = r'(?m)\A[\[{<]|^proxies:'
# Remnawave writes 'vless://…@0.0.0.0:1?…#Subscription expired' in place of the servers.
SUBSCRIPTION_NOTE_HOST = '0.0.0.0'
SUBSCRIPTION_ADDRESS_TEXT = (
    'This is the address of a subscription with several servers: add it on the Proxies page'
)
SUBSCRIPTION_SILENT_TEXT = '{host} does not answer: check the address of the subscription'
SUBSCRIPTION_REFUSED_TEXT = (
    '{host} answered {status}: the address of the subscription is wrong or has ended'
)
SUBSCRIPTION_FORMAT_TEXT = (
    '{host} has no list of servers that the app can read: ask your provider for the address for '
    'v2rayN'
)
SUBSCRIPTION_EMPTY_TEXT = '{host} has no servers in this subscription{reason}'
# Links of other VPN programs, a person gets another message for them than for a wrong proxy.
FOREIGN_LINK_SCHEMES: frozenset[str] = frozenset({
    'anytls',
    'hysteria',
    'juicity',
    'naive+https',
    'snell',
    'ssr',
    'tuic',
    'vpn',
})
LINK_TRANSPORT_BY_ALIAS: dict[str, str] = {
    '': 'tcp',
    'raw': 'tcp',
    'h2': 'http',
    'splithttp': 'xhttp',
}
LINK_TRANSPORTS_BY_SCHEME: dict[str, frozenset[str]] = {
    'vless': frozenset({'tcp', 'ws', 'httpupgrade', 'grpc', 'http', 'xhttp'}),
    'vmess': frozenset({'tcp', 'ws', 'httpupgrade', 'grpc', 'http'}),
    'trojan': frozenset({'tcp', 'ws', 'httpupgrade', 'grpc'}),
}
LINK_SECURITIES: frozenset[str] = frozenset({'none', 'tls', 'reality'})
VLESS_FLOW = 'xtls-rprx-vision'
VMESS_CIPHERS: frozenset[str] = frozenset({
    'aes-128-gcm',
    'auto',
    'chacha20-poly1305',
    'none',
    'zero',
})
SHADOWSOCKS_CIPHER_BY_ALIAS: dict[str, str] = {
    'chacha20-poly1305': 'chacha20-ietf-poly1305',
    'xchacha20-poly1305': 'xchacha20-ietf-poly1305',
    'plain': 'none',
}
SHADOWSOCKS_CIPHERS: frozenset[str] = frozenset({
    '2022-blake3-aes-128-gcm',
    '2022-blake3-aes-256-gcm',
    '2022-blake3-chacha20-poly1305',
    'aes-128-cfb',
    'aes-128-ctr',
    'aes-128-gcm',
    'aes-192-cfb',
    'aes-192-ctr',
    'aes-192-gcm',
    'aes-256-cfb',
    'aes-256-ctr',
    'aes-256-gcm',
    'chacha20-ietf',
    'chacha20-ietf-poly1305',
    'none',
    'rc4-md5',
    'xchacha20',
    'xchacha20-ietf-poly1305',
})
HYSTERIA_OBFUSCATIONS: frozenset[str] = frozenset({'salamander', 'gecko'})
# {"extra": {"xPaddingBytes": "100-1000"}} of a link is 'x-padding-bytes' for the engine.
XHTTP_OPTION_BY_KEY: dict[str, str] = {
    'headers': 'headers',
    'noGRPCHeader': 'no-grpc-header',
    'scMaxEachPostBytes': 'sc-max-each-post-bytes',
    'scMinPostsIntervalMs': 'sc-min-posts-interval-ms',
    'seqKey': 'seq-key',
    'seqPlacement': 'seq-placement',
    'sessionIDKey': 'session-key',
    'sessionIDLength': 'session-length',
    'sessionIDPlacement': 'session-placement',
    'sessionIDTable': 'session-table',
    'sessionKey': 'session-key',
    'sessionPlacement': 'session-placement',
    'uplinkChunkSize': 'uplink-chunk-size',
    'uplinkDataKey': 'uplink-data-key',
    'uplinkDataPlacement': 'uplink-data-placement',
    'uplinkHTTPMethod': 'uplink-http-method',
    'xPaddingBytes': 'x-padding-bytes',
    'xPaddingHeader': 'x-padding-header',
    'xPaddingKey': 'x-padding-key',
    'xPaddingMethod': 'x-padding-method',
    'xPaddingObfsMode': 'x-padding-obfs-mode',
    'xPaddingPlacement': 'x-padding-placement',
}
XHTTP_REUSE_OPTION_BY_KEY: dict[str, str] = {
    'cMaxReuseTimes': 'c-max-reuse-times',
    'hKeepAlivePeriod': 'h-keep-alive-period',
    'hMaxRequestTimes': 'h-max-request-times',
    'hMaxReusableSecs': 'h-max-reusable-secs',
    'maxConcurrency': 'max-concurrency',
    'maxConnections': 'max-connections',
}
WIREGUARD_CONFIG_PATTERN = r'(?im:^[ \t]*\[interface\][ \t]*$)'
# '[Peer]', 'Endpoint = 203.0.113.7:51820', a comment or an empty line.
WIREGUARD_LINE_PATTERN = r'\s*(?:#.*|\[\w+\]\s*|\w+\s*=.*)?'
# 'wireguard://<key>@203.0.113.7:51820?publickey=…&address=10.0.0.2/32' is the link of v2rayN.
WIREGUARD_NAME_BY_KEY: dict[str, str] = {
    'address': 'address',
    'dns': 'dns',
    'mtu': 'mtu',
    'persistentkeepalive': 'keepalive',
    'presharedkey': 'presharedkey',
    'publickey': 'publickey',
    'reserved': 'reserved',
}
# https://github.com/amnezia-vpn/amneziawg-go: 'Jc = 4' and others stand in '[Interface]' too.
AMNEZIA_KEYS: tuple[str, ...] = (
    'jc', 'jmin', 'jmax',
    's1', 's2', 's3', 's4',
    'h1', 'h2', 'h3', 'h4',
    'i1', 'i2', 'i3', 'i4', 'i5',
)
TUNNEL_DNS_SERVERS: tuple[str, ...] = ('1.1.1.1', '8.8.8.8')
# https://github.com/MetaCubeX/mihomo, GPL-3.0. The app ships no copy of it: the person downloads it
# from its own releases. The builds 'compatible' run on processors without AVX2 too.
ENGINE_VERSION = '1.19.36'
ENGINE_DIR = 'tunnel'
ENGINE_HOME_DIR = 'home'
ENGINE_URL = 'https://github.com/MetaCubeX/mihomo/releases/download/v{version}/{name}'
ENGINE_FILE_BY_SYSTEM: dict[tuple[str, str], EngineFile] = {
    ('darwin', 'arm64'): EngineFile(
        name='mihomo-darwin-arm64-v1.19.36.gz',
        size_bytes=22903729,
        sha256='49ef7ee8877093f645c1c3b233af7846411591fca2c02c95e9626ae558536acb',
    ),
    ('win32', 'AMD64'): EngineFile(
        name='mihomo-windows-amd64-compatible-v1.19.36.zip',
        size_bytes=24858510,
        sha256='db4f54de11ebc2e8dcfeb1fe5bee722a4cdcafe66c5f79fc652a55ad98911609',
    ),
    ('linux', 'x86_64'): EngineFile(
        name='mihomo-linux-amd64-compatible-v1.19.36.gz',
        size_bytes=25160087,
        sha256='fd5dffb1d8b3a9428fc63b42dc31c7620165cb46a76e0fe313eb1d41ef4d0f69',
    ),
    ('linux', 'aarch64'): EngineFile(
        name='mihomo-linux-arm64-v1.19.36.gz',
        size_bytes=22864950,
        sha256='8ded8c0519e8c10cecdc0e41f1317e798c47947f7337c91a562600ab3ce60925',
    ),
}
ENGINE_COMMAND_HINT = ' or run: antidetect tunnel install'
ENGINE_MISSING_TEXT = (
    'This server needs Mihomo, a free program of {megabytes} MB. Download it on the Proxies page'
    + ENGINE_COMMAND_HINT
)
ENGINE_UNSUPPORTED_TEXT = (
    'Links of VPN servers do not work on this computer: the app has no Mihomo for its processor'
)
# The program of the tunnel gets its keys through stdin: 'ps' shows arguments to everybody. The pipe
# stays open while the app lives, its end also comes from a killed app and ends the program then.
TUNNEL_GUARD_SCRIPT = """
IFS= read -r config || exit 1
exec 3<&0
printf '%s' "$config" | "$@" 3<&- &
engine=$!
{ read -r _ <&3; kill "$engine"; } >/dev/null 2>&1 &
guard=$!
exec 3<&-
wait "$engine"
kill "$guard" 2>/dev/null
wait "$guard" 2>/dev/null
"""
# time="2026-12-29T03:04:16+02:00" level=warning msg="[TCP] dial server (match Match/)
# 127.0.0.1:6083 --> site.example:80 error: 203.0.113.7:443 connect error: dial tcp: i/o timeout"
TUNNEL_LOG_PATTERN = r'level=(fatal|error|warning) msg="(.*)"'
TUNNEL_PORT_TAKEN_PATTERN = r'address already in use|Only one usage of each socket address'
TUNNEL_SILENT_TEXT = 'the server opens no site: the id or the password of the link can be old'
TUNNEL_PROBLEM_BY_PATTERN: dict[str, str] = {
    # The tunnel looks up no site, and UDP to a name ends here: "[UDP] dial server (match Match/)
    # 127.0.0.1:37563 --> stun.example:443 error: can't resolve ip: couldn't find ip".
    r'can.t resolve ip': '',
    r'no such host|couldn.t find ip|dns resolve failed': 'the address of the server is not found',
    r'connection refused|actively refused': 'the server refuses the connection',
    r'no route to host|network is unreachable|unreachable network': 'the server is not reachable',
    r'reality|x25519': 'the server does not take the Reality key of the link',
    r'unexpected status: 4': 'the server does not know the path of the link',
    r'authentication|invalid user|bad password': 'the server does not take the login of the link',
    r'certificate|x509|tls:|handshake failure': 'the server shows a wrong certificate',
    r'i/o timeout|deadline exceeded|timed? ?out|no recent network activity': (
        'the server does not answer'
    ),
    r'EOF|reset by peer|closed': 'the server closes the connection',
}
PORT_RANGE_PATTERN = r'\d+-\d+'
SAVED_PORT_RANGE_PATTERN = r'(.+:\d+)-(\d+)'
# No DNS has a name in '.invalid' (RFC 2606): a profile does not start through these proxies.
DELETED_PROXY_URL = 'http://deleted.invalid:1'
BROKEN_PROXY_URL = 'http://not-a-proxy.invalid:1'
# What a report for a complaint hides: 'socks5://bob:***@203.0.113.7:1080', 'vmess://eyJhZGQi…',
# 'bob@mail.example', 'C:\\Users\\bob', 'Europe/Berlin', '2001:db8::7'.
REPORT_PROXY_PATTERN = r'\w+://\S*@\S+|\b(?!https?:|file:|chrome:)\w+://\S+'
REPORT_EMAIL_PATTERN = r'[\w.+-]+@[\w-]+(?:\.[\w-]+)+'
REPORT_HOME_PATTERN = r'(?i:/Users|/home|[a-z]:\\+Users)[/\\]+[^/\\\s\'"]+'
REPORT_ZONE_PATTERN = r'[A-Z]\w+(?:/[\w+-]+)+'
REPORT_IP_PATTERN = (
    r'(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?![\d.]*\d)|(?:[0-9a-fA-F]{0,4}:){2,7}[0-9a-fA-F]{1,4}'
)
# What version 2.10 gets in place of 'vless://…': it opens no page of its GUI with that.
LINK_PROXY_URL = 'http://needs-a-newer-version.invalid:1'
# '1.2.3.4:80:user:pass https://a.example/change', '1.2.3.4:80:user:pass[https://a.example/change]'.
# An address without a path is another proxy: '1.2.3.4:80 http://203.0.113.5:80'.
ROTATE_LINK_PATTERN = r'(.+?)[\s|\[,;:]+(https?://[^\s\]/?]+[/?][^\s\]]+)\]?'
# A spreadsheet copies cells with tabs: '1.2.3.4\t80\tuser\tpass'. Its CSV has semicolons or commas.
PROXY_CELL_PATTERN = r'[\s;,|]+'
PROXY_LINE_LIMIT = 4_000
PROXY_HOST_PATTERN = r'[\w.-]+'
# Free lists put notes behind an address: '1.2.3.4:80 # Germany', '1.2.3.4:80 US elite' and
# '1.2.3.4:80 - 120ms'.
NOTED_PROXY_PATTERN = r'((?:\w+://)?[\w.-]+[:\s]+\d+)\s+#.*'
PROXY_NOTE_PATTERN = r'\W+|[A-Z]{2}'
# A list in Python or JSON: '"http://1.2.3.4:80",'.
QUOTED_PROXY_PATTERN = r'(["\'])(.+)\1,?'
CURL_PATTERN = r'(?m)^\s*(?:\$\s*)?curl(?:\.exe)?\s'
# A command on several lines: '\\' in a shell, '^' in cmd.exe, '`' in PowerShell.
CURL_LINE_END_PATTERN = r'\s[\\^`]\r?\n\s*'
SCHEME_BY_CURL_OPTION: dict[str, str] = {
    '--proxy': 'http',
    '--socks5': 'socks5',
    '--socks5-hostname': 'socks5',
}
PROXY_PART_BY_LABEL: dict[str, str] = {
    label: part
    for part, labels in {
        'host': ('host', 'hostname', 'server', 'address', 'ip', 'ip address', 'хост', 'адрес'),
        'port': ('port', 'порт'),
        'username': ('user', 'username', 'login', 'логин', 'пользователь'),
        'password': ('pass', 'password', 'пароль'),
        'scheme': ('protocol', 'type', 'scheme', 'протокол', 'тип'),
    }.items()
    for label in labels
}
PROXY_LABEL_PATTERN = (
    r'(?i)(?:(?<=[\s,;|])|^)(?:proxy\s+)?'
    rf'({"|".join(sorted(PROXY_PART_BY_LABEL, key=len, reverse=True))})\s*[:=]\s*'
)
LABEL_LOGIN_PATTERN = r'\S+@\S+:\d+|[^\s:]+:[^\s:]+:(?!\d+:)[^\s:]+:\d+(?:-\d+)?'
# Notepad starts a file with '\ufeff', messengers put the others into a copied text.
INVISIBLE_SIGNS: dict[int, None] = dict.fromkeys(
    map(ord, '\ufeff\u200b\u200c\u200d\u200e\u200f\u2060'),
)
PLAIN_LOGIN_PATTERN = r'(?:\w+://)?[\w.-]*'
# urlsplit ends the address of 'http://bob:pa#ss@1.2.3.4:80' at the '#'.
LOGIN_SIGN_CODES: dict[int, str] = str.maketrans({
    '/': '%2F',
    '?': '%3F',
    '#': '%23',
    '[': '%5B',
    ']': '%5D',
})

GEO_SOURCE_URL_BY_NAME: dict[str, str] = {
    'ipwho.is': 'https://ipwho.is/',
    'ipinfo.io': 'https://ipinfo.io/json',
    'ip-api.com': (
        'http://ip-api.com/json/?fields=status,query,countryCode,timezone,lat,lon,city,as'
    ),
}
DATA_CENTER_ASNS_PATH: Path = Path(__file__).resolve().parent / 'data_center_asns.txt'
# They answer with the bare address: b'203.0.113.7'.
EXIT_IP_URLS: tuple[str, ...] = (
    'http://api.ipify.org/',
    'http://ip-api.com/line/?fields=query',
)
# This name has only an IPv6 address: a proxy without IPv6 closes the connection.
IPV6_EXIT_URL = 'http://api6.ipify.org/'
# This name has an IPv4 and an IPv6 address: a proxy with both opens it by the one it prefers.
DUAL_STACK_EXIT_URL = 'http://api64.ipify.org/'
# These names have both addresses too, and the servers answer on the UDP port of HTTP/3.
STUN_SERVERS: tuple[tuple[str, int], ...] = (
    ('stun.cloudflare.com', 443),
    ('stun.nextcloud.com', 443),
)
STUN_BINDING_REQUEST = 1
STUN_MAPPED_ADDRESS = 0x0020
STUN_COOKIE = b'\x21\x12\xa4\x42'
# Asked by address: a name would need a DNS server itself. Both have a certificate for the address.
DNS_URLS: tuple[str, ...] = (
    'https://1.1.1.1/dns-query',
    'https://8.8.8.8/resolve',
)
DNS_IPV4_RECORD = 1
# Through a proxy these come only when the proxy itself does not take the connection.
PROXY_DOWN_ERRORS: tuple[type[Exception], ...] = (
    aiohttp.ClientConnectorDNSError,
    aiohttp.ClientProxyConnectionError,
    aiohttp.ConnectionTimeoutError,
    ProxyConnectionError,
    ProxyTimeoutError,
)
PROXY_REFUSAL_ERRORS: tuple[type[Exception], ...] = (
    aiohttp.ClientHttpProxyError,
    ProxyError,
)
# The proxy of Webshare: 402 out of bandwidth, 429 too many connections. Geonode: 466 and 467 for
# the traffic of the plan and of the session, 465 no exit in the country. Oxylabs: 525 no exit.
# Decodo answers 407 to a wrong login and to used up traffic. The device of a session is gone:
# 410 of Evomi and IPRoyal, 472 and 475 of Massive. SOAX: 409 for an id in use a minute ago.
EXIT_FAILURE_BY_STATUS: dict[int, ExitFailure] = {
    402: ExitFailure.NO_TRAFFIC,
    408: ExitFailure.DEAD,
    409: ExitFailure.DEAD,
    410: ExitFailure.DEAD,
    429: ExitFailure.TOO_MANY,
    465: ExitFailure.DEAD,
    466: ExitFailure.NO_TRAFFIC,
    467: ExitFailure.NO_TRAFFIC,
    472: ExitFailure.DEAD,
    475: ExitFailure.DEAD,
}
# An HTTP proxy answers a plain http:// request with a page of its own. A 429 may be of ip-api.com.
PROXY_REFUSAL_STATUSES: frozenset[int] = frozenset({402, 407, 465, 466, 467})
# Bright Data: '502' with 'x-brd-err-code: client_10100' means "Zone has reached usage limit".
BRIGHT_DATA_CODE_HEADER = 'x-brd-err-code'
BRIGHT_DATA_USED_UP_CODE = 'client_10100'
GEO_FAILURE_BY_ERROR: dict[type[Exception], str] = {
    aiohttp.ConnectionTimeoutError: 'the proxy does not answer',
    ProxyTimeoutError: 'the proxy does not answer',
    aiohttp.ClientConnectorDNSError: 'cannot connect to the proxy',
    aiohttp.ClientProxyConnectionError: 'cannot connect to the proxy',
    ProxyConnectionError: 'cannot connect to the proxy',
    aiohttp.ClientHttpProxyError: 'the proxy refused',
    ProxyError: 'the proxy refused',
    TimeoutError: 'timed out',
    aiohttp.ClientError: 'connection broke',
    ValueError: 'unexpected answer',
    KeyError: 'unexpected answer',
    TypeError: 'unexpected answer',
    AttributeError: 'unexpected answer',
}

WRONG_LOGIN_TEXT = 'wrong login or password'
LOGIN_NEEDED_TEXT = 'it needs a login and password'
# A SOCKS5 proxy closes the connection of an HTTP client, 'connection broke'. An HTTP proxy waits
# for the rest of a SOCKS5 greeting, 'the proxy does not answer'.
SCHEME_PROBE_BY_SCHEME: dict[str, SchemeProbe] = {
    'http': SchemeProbe(
        failures=frozenset({ExitFailure.DEAD}),
        greeting=b'\x05\x02\x00\x02',
        answer_start=b'\x05',
        reason='write socks5:// before the address, this is a SOCKS5 proxy',
    ),
    'socks5': SchemeProbe(
        failures=frozenset({ExitFailure.DEAD, ExitFailure.DOWN}),
        greeting=b'CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n\r\n',
        answer_start=b'HTTP/',
        reason='write http:// before the address, this is an HTTP proxy',
    ),
}

EXIT_CLAIM_FIELDS: frozenset[str] = frozenset({
    'proxy_id',
    'proxy_port',
    'replaces_session',
    'sticky_key',
    'sticky_session',
})
OWN_EXIT_KINDS: frozenset[FamilyKind] = frozenset({
    FamilyKind.PORTS,
    FamilyKind.SESSION,
})
SESSION_REFUSALS: frozenset[ExitFailure] = frozenset({
    ExitFailure.BAD_LOGIN,
    ExitFailure.DEAD,
})
EXIT_PAUSED_FAILURES: frozenset[ExitFailure] = frozenset({
    ExitFailure.DOWN,
    ExitFailure.TOO_MANY,
})
EXIT_TEXT_BY_FAILURE: dict[ExitFailure, str] = {
    ExitFailure.DOWN: (
        'The server of {proxy} does not answer: {reason}. Check its address and port.'
    ),
    ExitFailure.BAD_LOGIN: (
        '{proxy} does not take the login: {reason}. Check the user and the password. Some '
        'providers answer the same when the traffic is used up.'
    ),
    ExitFailure.NO_TRAFFIC: (
        'The traffic of {proxy} is used up: {reason}. Top it up at the provider.'
    ),
    ExitFailure.TOO_MANY: (
        '{proxy} takes no more connections at once: {reason}. Run fewer profiles at the same time.'
    ),
    ExitFailure.DEAD: (
        'The new exit of {proxy} does not answer: {reason}. Try again later or take another proxy.'
    ),
    ExitFailure.TAKEN: (
        '{proxy} has no free IP: it gives only those that its other profiles have, {ip} was the '
        'last. Add exits at the provider or take another proxy.'
    ),
    ExitFailure.NOT_CHANGED: 'The IP of {proxy} does not change, it is still {ip}.',
    ExitFailure.BUSY: (
        'A new IP of {proxy} would change it in open profiles too: {users}. Close them first.'
    ),
    ExitFailure.NO_TUNNEL: '{reason}.',
}
EXIT_KEPT_TEXT = ' {profile} keeps {ip}.'
SINGLE_EXIT_TEXT = (
    'The app cannot change the IP of {proxy}: add the link that changes it, or paste an address '
    'with a session id or a range of ports.'
)
SWITCH_OFF_TEXT = (
    'The provider of {proxy} picks the exit IP. Turn on "Keep one IP" of {profile} first, then '
    'it can have a new one.'
)
NO_OTHER_PORT_TEXT = (
    'Every other port of {proxy} has a profile. Add ports in the settings of the proxy.'
)
SAME_IP_TEXT = '{name} has the same IP: take a new one.'
SESSION_LOGIN_REFUSED = ' refused the login with a session id: turn the sticky session off.'
UNKNOWN_TIMEZONE_TEXT = 'no service knows the time zone of its IP, set one in the profile'
OPEN_ELSEWHERE_TEXT = '{profile} runs in another program: close it there first'
OPEN_PROFILE_WARM_UP_TEXT = '{profile} is open: close it before a warm-up'
WARM_UP_GOES_ON_TEXT = '{profile} is warming up already'
IMPORT_GOES_ON_TEXT = (
    '{profile} takes cookies or browsing history from a file now: try again in a moment'
)
AI_WORKS_THERE_TEXT = '{profile} has a task of AI automation: warm it up after the task'
LOST_PROXY_TEXT = (
    '{profile} has no proxy now, and sites know it from {place}: give it a proxy, or allow your '
    'own IP with allow_own_ip, --allow-own-ip on the command line'
)
OLD_PROXY_LOST_TEXT = (
    '{profile} has no proxy now, and it had one before: give it a proxy, or allow your own IP with '
    'allow_own_ip, --allow-own-ip on the command line'
)
OWN_IP_FORBIDDEN_TEXT = (
    '{profile} has no proxy, and Settings never open a profile with your own IP: give it a proxy, '
    'or turn on "Can use my own IP" in the profile'
)
OWN_IP_THROWAWAY_TEXT = (
    'A throwaway profile without a proxy shows your own IP, and Settings never allow that: give it '
    'a proxy'
)
NO_PROXY_WARM_UP_TEXT = (
    '{profile} has no proxy now, and sites know it from {place}: give it a proxy or allow a new '
    'exit'
)
OLD_PROXY_WARM_UP_TEXT = (
    '{profile} has no proxy now, and it had one before: give it a proxy or allow a new exit'
)
MOVED_EXIT_WARM_UP_TEXT = (
    'The exit of {profile} is in {place} now, and sites know it from {old_place}: check the '
    'proxy or allow a new exit'
)
OPENED_WARM_UP_TEXT = 'The profile was opened for other work'
CLOSED_WARM_UP_TEXT = 'Its browser was closed'
DELETED_PROFILE_TEXT = 'The profile was deleted'
EMPTY_WARM_UP_TEXT = 'No page has opened'
COOKIES_BUSY_TEXT = (
    'Another program works with the cookies of {profile}: try again in a moment'
)
OPEN_ON_COMPUTER_TEXT = 'The computer {computer} has this profile open: close it there first'
OPEN_IN_CONTAINER_TEXT = (
    'The container {container} has this profile open: close it there or run '
    'docker stop {container}'
)
EXIT_TEXT_BY_OUTCOME: dict[ExitOutcome, str] = {
    ExitOutcome.SESSION: 'New exit IP at the next start: a new session of {proxy}.',
    ExitOutcome.PORT: 'New exit IP at the next start: another port of {proxy}.',
    ExitOutcome.NO_PORT: (
        'No new exit IP: every other port of {proxy} has a profile. Add ports in the settings of '
        'the proxy.'
    ),
    ExitOutcome.OWN: 'No new exit IP: the login of {proxy} has a session id of its own.',
    ExitOutcome.SINGLE: 'No new exit IP: the app cannot change the IP of {proxy}.',
    ExitOutcome.LINK: 'No new exit IP: only the rotation link of {proxy} changes it.',
    ExitOutcome.OFF: (
        'No new exit IP: "Keep one IP" is off, so the provider of {proxy} picks it.'
    ),
    ExitOutcome.KEPT: 'No new exit IP: it stays as you asked.',
    ExitOutcome.NO_PROXY: 'No proxy: sites see the IP of this computer.',
    ExitOutcome.PROXY_GONE: 'The saved proxy is gone: pick another one.',
}

# Webshare and NetNut take a number as the session id: '0042' and '42' may be one session.
STICKY_DIGITS = digits.replace('0', '')
STICKY_TEMPLATE_FIELDS: frozenset[str] = frozenset({
    'password',
    'session',
    'user',
})
STICKY_TEMPLATE_ID_LENGTH = 12
# 'stateful-shop' of SOAX, 'zone-ip-203.0.113.5' of Bright Data: these take no other id.
PINNED_LOGIN_PATTERN = r'^stateful-|(^|[-_;])(g?ip|nnid|dip)-|sessid_similar_ip-'
GIVEN_SESSION_PATTERN = (
    r'(?:^|(?<=[-_;.]))(?:lockedsession|hardsession|sessionid|session|sessid|ssid|sid)[-_.=]'
    r'(?P<session_id>(?=[A-Za-z0-9]*\d|[A-Za-z0-9]{8})[A-Za-z0-9]{4,64})(?=$|[-_;.,])'
)
GIVEN_MARK_PATTERN = r'(?:%s)(?P<session_id>[A-Za-z0-9]{2,64})(?=$|[-_;.,])'
STICKY_TEXT_BY_STATE: dict[StickyState, str] = {
    StickyState.OFF: 'The provider decides when the exit IP changes.',
    StickyState.ACTIVE: '{provider} keeps one exit IP for this profile{lifetime}.',
    StickyState.OWN: (
        'The proxy login has its own session id, the app keeps it. All profiles of this proxy '
        'share its IP.'
    ),
    StickyState.UNKNOWN: (
        'The app does not know how {host} takes a session id, the login stays as it is. Set a '
        'session template in the settings of the proxy.'
    ),
    StickyState.NO_LOGIN: 'This proxy has no login, so there is no place for a session id.',
    StickyState.NO_PROXY: 'Pick a proxy first.',
    StickyState.FULL: (
        'Every port of {host} has another profile. Add ports in the settings of the proxy.'
    ),
}
STICKY_PORT_TEXT = (
    'Port {port} of {host} belongs to this profile alone, the provider decides how long it keeps '
    'the IP.'
)
STICKY_BAD_LOGIN_TEXT = (
    'This {provider} address does not have the form that takes a session id, it stays as it is. '
    'The form: {docs_url}'
)
STICKY_PROVIDERS: tuple[StickyProvider, ...] = (
    StickyProvider(
        name='Bright Data',
        hosts=('brd.superproxy.io', 'servercountry-*.brd.superproxy.io'),
        docs_url='https://docs.brightdata.com/api-reference/proxy/rotate_ips',
        login_pattern='^brd-customer-.+-zone-',
        session_mark='-session-',
        own_pattern=r'-(session-|g?ip-[\da-f.:]{4})',
        later_marks=('-const',),
        strict=StrictSession(options=(('-const', ''),)),
        idle_limit_s=60,  # 1 min, 5 min in residential zones
    ),
    StickyProvider(
        name='Oxylabs',
        hosts=('pr.oxylabs.io', '*-pr.oxylabs.io'),
        docs_url=(
            'https://developers.oxylabs.io/products/proxies/residential-proxies/session-control'
        ),
        login_pattern='^customer-',
        session_mark='-sessid-',
        own_pattern='-sessid(_oneip|_similar_ip)?-',
        options=(('-sesstime-', '1440'),),
        removed_pattern=r'-sesstime-\d+',
        strict=StrictSession(session_mark='-sessid_oneip-'),
        lifetime_s=60 * 60 * 24,  # 1 day
    ),
    StickyProvider(
        name='Decodo',
        hosts=('gate.decodo.com', 'gate.smartproxy.com'),
        docs_url='https://help.decodo.com/docs/residential-proxy-custom-sticky-sessions',
        login_prefix='user-',
        session_mark='-session-',
        own_pattern='-session(_iplock)?-',
        options=(('-sessionduration-', '1440'),),
        removed_pattern=r'-sessionduration-\d+',
        strict=StrictSession(session_mark='-session_iplock-'),
        lifetime_s=60 * 60 * 24,  # 1 day
        idle_limit_s=60,
    ),
    StickyProvider(
        name='IPRoyal',
        hosts=(
            'geo.iproyal.com',
            'proxy.iproyal.com',
            '*.proxy.iproyal.com',
            '*.xpt9k2wq.com',
        ),
        docs_url='https://docs.iproyal.com/proxies/residential/proxy/rotation',
        is_in_password=True,
        session_mark='_session-',
        own_pattern='_session-',
        id_length=8,
        options=(('_lifetime-', '7d'),),
        removed_pattern=r'_lifetime-\d+[smhd]|_killswitch-0',
        strict=StrictSession(options=(('_killswitch-', '1'),)),
        lifetime_s=60 * 60 * 24 * 7,  # 7 days
    ),
    StickyProvider(
        name='SOAX',
        hosts=('proxy.soax.com',),
        docs_url='https://developers.soax.com/proxies/residential',
        login_pattern='^package-',
        session_mark='-sessionid-',
        own_pattern='-sessionid-',
        options=(('-sessionlength-', '3600'),),
        removed_pattern=r'-sessionlength-\d+',
        lifetime_s=60 * 60,  # 1 hour
    ),
    StickyProvider(
        name='SOAX',
        hosts=('proxy.soax.com',),
        docs_url='https://developers.soax.com/proxies/residential',
        session_mark='-session-',
        own_pattern='^stateful-|(^|-)(session|s)-',
        removed_pattern=(
            r'-rotate-(timed|requests)_\w+|-(onerror|oe)-replace|-prefer-lookalike'
        ),
        strict=StrictSession(options=(('-bind-node', ''),)),
        idle_limit_s=60,
    ),
    StickyProvider(
        name='NetNut',
        hosts=('gw.netnut.net', 'gw-cs.netnut.net', 'gw-dip.netnut.net'),
        docs_url=(
            'https://help.netnut.io/netnut-documentation/netnut-proxies/residential-proxies/'
            'curl-request-parameters'
        ),
        login_pattern='-[a-z_]+-[a-z]{2,3}(-|_|$)',
        session_mark='-sid-',
        own_pattern='-(sid|nnid|dip)-',
        id_length=8,
        id_characters=STICKY_DIGITS,
    ),
    StickyProvider(
        name='Webshare',
        hosts=('p.webshare.io',),
        docs_url='https://apidocs.webshare.io/proxy-connection',
        session_mark='-',
        own_pattern=r'-\d+$',
        id_length=4,
        id_characters=STICKY_DIGITS,
        removed_pattern='-rotate$',
    ),
    StickyProvider(
        name='Rayobyte',
        hosts=('*.gw.rayobyte.com',),
        docs_url='https://docs.rayobyte.com/proxies/reference/parameters/',
        is_in_password=True,
        session_mark='-session-',
        own_pattern='-(hard)?session-',
        options=(('-duration-', '120'),),
        removed_pattern=r'-duration-\d+',
        strict=StrictSession(session_mark='-hardsession-'),
        lifetime_s=60 * 60 * 2,  # 2 hours
    ),
    StickyProvider(
        name='Rayobyte',
        hosts=('*.residential.rayobyte.com',),
        docs_url='https://docs.rayobyte.com/proxies/reference/parameters/',
        is_in_password=True,
        session_mark='-session-',
        own_pattern='-(hard)?session-',
        id_length=8,
        options=(('-duration-', '60'),),
        removed_pattern=r'-duration-\d+',
        strict=StrictSession(session_mark='-hardsession-'),
        lifetime_s=60 * 60,  # 1 hour
    ),
    StickyProvider(
        name='DataImpulse',
        hosts=('gw.dataimpulse.com', '74.81.81.81'),
        docs_url='https://docs.dataimpulse.com/proxies/parameters/session-id',
        session_mark='sessid.',
        own_pattern=r'(__|;)(sessid|sid)\.',
        first_separator='__',
        separator=';',
        lifetime_s=60 * 30,  # 30 minutes
    ),
    StickyProvider(
        name='NodeMaven',
        hosts=('gate.nodemaven.com', 'gate-*.nodemaven.com'),
        docs_url='https://docs.nodemaven.com/en/articles/9618865-session-control',
        session_mark='-sid-',
        own_pattern='-sid-',
        id_length=13,
        later_marks=('-filter-', '-speed-', '-norotate-'),
        removed_pattern=r'-ttl-\w+',
        strict=StrictSession(ending='-norotate-true'),
        lifetime_s=60 * 60 * 24,  # 1 day
    ),
    StickyProvider(
        name='Proxy-Seller',
        hosts=('res.proxy-seller.com', '*.res.proxy-seller.com'),
        docs_url=(
            'https://docs.proxy-seller.com/api-v2/residential-proxy/connect-target-via-login'
        ),
        session_mark='_s_',
        own_pattern='_s_',
        removed_pattern=r'_ttl_\d+[smh]?',
        idle_limit_s=60 * 60,  # 1 hour
    ),
    StickyProvider(
        name='Infatica',
        hosts=(
            'pool.infatica.io',
            'poolus.infatica.io',
            'pooleu.infatica.io',
            'poolasia.infatica.io',
        ),
        docs_url='https://infatica.io/documentation/api-tool/',
        session_mark='_s_',
        own_pattern='_s_',
        later_marks=('_rotm_',),
        removed_pattern=r'_ttl_\d+[smh]?|_rotm_[01]',
        strict=StrictSession(options=(('_rotm_', '2'),)),
        idle_limit_s=60 * 60,  # 1 hour
    ),
    StickyProvider(
        name='PacketStream',
        hosts=('proxy.packetstream.io',),
        docs_url='https://packetstream.io/docs/rotation-sticky-sessions/',
        is_in_password=True,
        session_mark='_session-',
        own_pattern='_session-',
        idle_limit_s=60 * 60,  # 1 hour
    ),
    # Evomi: a 'session' gets another IP on a timer, a 'hardsession' when its device goes, a
    # 'lockedsession' never. One id gives the same device in all three.
    StickyProvider(
        name='Evomi',
        hosts=(
            'rp.evomi.com',
            'mp.evomi.com',
            'dcp.evomi.com',
            'udp.evomi.com',
            'core-residential.evomi.com',
            'premium-residential.evomi.com',
            'rp.evomi-proxy.com',
            'mp.evomi-proxy.com',
            'dcp.evomi-proxy.com',
            'core-residential.evomi-proxy.com',
            'premium-residential.evomi-proxy.com',
        ),
        docs_url=(
            'https://docs.evomi.com/proxy-instructions/residential-proxies/proxy-sessions/'
        ),
        is_in_password=True,
        session_mark='_lockedsession-',
        own_pattern='_(hard|locked)?session-',
        id_length=10,
        removed_pattern=r'_lifetime-\d+',
        weak_mark_pattern='_(hard)?session-',
    ),
    StickyProvider(
        name='Geonode',
        hosts=(
            'proxy.geonode.io',
            '*.proxy.geonode.io',
            'prod-proxy.geonode.io',
            'premium-residential.geonode.com',
            '*.premium-residential.geonode.com',
        ),
        docs_url=(
            'https://docs.geonode.com/docs/proxies/api-reference/sticky-session/'
            'get-sticky-session/get-proxy-session'
        ),
        ports=(range(10000, 10901), range(12000, 12011)),
        session_mark='-session-',
        own_pattern='-session-',
        options=(('-lifetime-', '1440'),),
        removed_pattern=r'-lifetime-\d+|-unstick-(wait|fast)',
        strict=StrictSession(options=(('-unstick-', 'err'),)),
        lifetime_s=60 * 60 * 24,  # 1 day
    ),
    StickyProvider(
        name='FloppyData',
        hosts=('geo.g-w.info', 'eu.g-w.info', 'us.g-w.info', 'asia.g-w.info'),
        docs_url='https://floppydata.com/docs/proxies/parameters.md',
        login_pattern='-type-[a-z]+-country-',
        session_mark='-session-',
        own_pattern='-session-',
        options=(('-rotation-', '0'),),
        later_marks=('-udp-',),
        removed_pattern=r'-rotation-(-1|\d+)',
    ),
    # Massive ends a session after an error of a site without a 'sessionmode' in the login.
    StickyProvider(
        name='Massive',
        hosts=('network.joinmassive.com',),
        docs_url='https://docs.joinmassive.com/residential/sticky-sessions',
        session_mark='-session-',
        own_pattern='-session-',
        options=(('-sessionttl-', '1440'), ('-sessionmode-', 'flex')),
        removed_pattern=r'-sessionttl-\d+|-sessionmode-(strict|flex)|-sessionerr-\d+',
        strict=StrictSession(options=(('-sessionmode-', 'norotate'),)),
        lifetime_s=60 * 60 * 24,  # 1 day
    ),
    StickyProvider(
        name='Massive',
        hosts=('isp.joinmassive.com',),
        docs_url='https://docs.joinmassive.com/isp-proxies/sticky-sessions',
        session_mark='-session-',
        own_pattern='-session-',
    ),
    StickyProvider(
        name='Thordata',
        hosts=('*.thordata.net', '*.thordata.online'),
        docs_url='https://doc.thordata.com/doc/proxies/residential-proxies/session-control',
        login_pattern='^(td-customer|user)-',
        session_mark='-sessid-',
        own_pattern='-sessid-',
        options=(('-sesstime-', '90'),),
        removed_pattern=r'-sesstime-\d+',
        lifetime_s=60 * 90,  # 90 minutes
        idle_limit_s=60,
    ),
    StickyProvider(
        name='Plain Proxies',
        hosts=(
            'res.plainproxies.com',
            'res-v2.pr.plainproxies.com',
            'v6.*-pr.plainproxies.com',
        ),
        docs_url='https://docs.plainproxies.com/concepts/sessions',
        session_mark='-session-',
        own_pattern='-session-',
        id_length=6,
        id_characters=STICKY_DIGITS,
        options=(('-ttl-', '86400'),),
        removed_pattern=r'-ttl-\d+',
        lifetime_s=60 * 60 * 24,  # 1 day
    ),
    # ProxyEmpire keeps the IP of a 'sid' until its device goes offline. 'ttl' changes it on a timer
    # even while the device is there.
    StickyProvider(
        name='ProxyEmpire',
        hosts=('v2.proxyempire.io', 'unlimited.proxyempire.io'),
        docs_url='https://proxyempire.io/docs/connection-reference/',
        session_mark='-sid-',
        own_pattern='-sid-',
        id_length=8,
        removed_pattern=r'-ttl-\d+[smhd]?',
    ),
    StickyProvider(
        name='ProxyEmpire',
        hosts=('datacenter.proxyempire.io',),
        docs_url='https://proxyempire.io/docs/connection-reference/',
        session_mark='-sid-',
        own_pattern='-sid-',
        id_length=8,
        id_characters=STICKY_DIGITS,
        removed_pattern=r'-ttl-\d+[smhd]?',
    ),
    StickyProvider(
        name='2Captcha',
        hosts=('*.proxy.2captcha.com',),
        docs_url=(
            'https://2captcha.com/h/how-to-fix-proxy-issues-login-format-protocols-and-tls-errors'
        ),
        login_pattern='-zone-',
        session_mark='-session-',
        own_pattern='-session-',
        options=(('-sessTime-', '120'),),
        removed_pattern=r'-sessTime-\d+',
        lifetime_s=60 * 60 * 2,  # 2 hours
    ),
    # Workaround: port 30000 of 711Proxy is for static residential proxies, they take no session.
    StickyProvider(
        name='711Proxy',
        hosts=('*.711proxy.com', '*.711proxy.net'),
        docs_url='https://docs.711proxy.com/proxies/proxy-configuration-parameters/session-types',
        login_pattern='-zone-',
        ports=(range(10000, 30000),),
        session_mark='-session-',
        own_pattern='-session-',
        id_length=8,
        id_characters=STICKY_DIGITS,
        options=(('-sessTime-', '180'),),
        removed_pattern=r'-sessTime-\d+|-sessAuto-\d',
        lifetime_s=60 * 60 * 3,  # 3 hours
    ),
    StickyProvider(
        name='Byteful',
        hosts=('residential.byteful.com', 'mobile.byteful.com', 'residential.pingproxies.com'),
        docs_url='https://documentation.byteful.com/general/generating-residential-proxies',
        session_mark='_s_',
        own_pattern='_s_',
        removed_pattern=r'_ttl_\d+[mhd]?|_smartpath',
    ),
    StickyProvider(
        name='Cliproxy',
        hosts=('*.cliproxy.io', '*.cliproxy.net'),
        docs_url='https://help.cliproxy.com/faq/traffic-api',
        login_pattern='-region-',
        session_mark='-sid-',
        own_pattern='-sid-',
        id_length=8,
        options=(('-t-', '120'),),
        removed_pattern=r'-t-\d+',
        lifetime_s=60 * 60 * 2,  # 2 hours
    ),
    # IPFoxy takes '-ttl-1440' only for a login with a country and without a state or a city.
    StickyProvider(
        name='IPFoxy',
        hosts=('*.ipfoxy.io',),
        docs_url='https://www.ipfoxy.com/help/docs/session-time',
        login_pattern=r'^customer-.+-cc-[A-Za-z]{2}(-sessid-\w+)?(-ttl-\d+)?$',
        session_mark='-sessid-',
        own_pattern='-sessid-',
        options=(('-ttl-', '1440'),),
        removed_pattern=r'-ttl-\d+',
        lifetime_s=60 * 60 * 24,  # 1 day
    ),
    StickyProvider(
        name='IPFoxy',
        hosts=('*.ipfoxy.io',),
        docs_url='https://www.ipfoxy.com/help/docs/session-time',
        login_pattern='^customer-',
        session_mark='-sessid-',
        own_pattern='-sessid-',
        options=(('-ttl-', '120'),),
        removed_pattern=r'-ttl-\d+',
        lifetime_s=60 * 60 * 2,  # 2 hours
    ),
    # Kookeey knows a session id by its place after a country: 'password-US-71261427'.
    StickyProvider(
        name='Kookeey',
        hosts=(
            'gate.kookeey.info',
            'gate-*.kookeey.info',
            'mobile.kookeey.info',
            'mobile-*.kookeey.info',
        ),
        docs_url='https://www.kookeey.com/apidoc',
        is_in_password=True,
        login_pattern=r'-([A-Z]{2}(_\w+)?|global)$',
        session_mark='-',
        own_pattern=r'-([A-Z]{2}(_\w+)?|global)-(\d+|\w{8})(-\d+[mh])?$',
        id_length=8,
        id_characters=STICKY_DIGITS,
    ),
    StickyProvider(
        name='MarsProxies',
        hosts=('ultra.marsproxies.com',),
        docs_url=(
            'https://docs.marsproxies.com/marsproxies-documentation/overview/'
            'residential-proxies/proxy/rotation'
        ),
        is_in_password=True,
        session_mark='_session-',
        own_pattern='_session-',
        id_length=8,
        options=(('_lifetime-', '7d'),),
        removed_pattern=r'_lifetime-\d+[smhd]',
        lifetime_s=60 * 60 * 24 * 7,  # 7 days
    ),
    StickyProvider(
        name='NaProxy',
        hosts=('*.naproxy.net',),
        docs_url='https://www.naproxy.com/help/user-guide/session-control/',
        session_mark='_session-',
        own_pattern='_session-',
        options=(('_life-', '120'),),
        removed_pattern=r'_life-\d+',
        lifetime_s=60 * 60 * 2,  # 2 hours
    ),
    StickyProvider(
        name='Nimble',
        hosts=('ip.nimbleway.com',),
        docs_url='https://docs.nimbleway.com/nimble-sdk/web-tools/proxy/session-control',
        login_pattern='^account-.+-pipeline-',
        session_mark='-session-',
        own_pattern='-(geo)?session-',
        idle_limit_s=60 * 10,  # 10 minutes
    ),
    StickyProvider(
        name='Novada',
        hosts=('*.novada.pro',),
        docs_url=(
            'https://developer.novada.com/novada/proxies/rotating-residential-proxy/session-type'
        ),
        login_pattern='-zone-(res|mob)',
        session_mark='-session-',
        own_pattern='-session-',
        options=(('-sessTime-', '120'),),
        removed_pattern=r'-sessTime-\d+',
        strict=StrictSession(session_mark='-keep-true-session-'),
        lifetime_s=60 * 60 * 2,  # 2 hours
        idle_limit_s=60,
    ),
    StickyProvider(
        name='Novada',
        hosts=('*.novada.pro',),
        docs_url=(
            'https://developer.novada.com/novada/proxies/rotating-residential-proxy/session-type'
        ),
        login_pattern='-zone-isp',
        session_mark='-session-',
        own_pattern='-session-',
        options=(('-sessTime-', '360'),),
        removed_pattern=r'-sessTime-\d+',
        strict=StrictSession(session_mark='-keep-true-session-'),
        lifetime_s=60 * 60 * 6,  # 6 hours
        idle_limit_s=60,
    ),
    StickyProvider(
        name='Novada',
        hosts=('*.novada.pro',),
        docs_url=(
            'https://developer.novada.com/novada/proxies/rotating-residential-proxy/session-type'
        ),
        login_pattern='-zone-',
        session_mark='-session-',
        own_pattern='-session-',
        options=(('-sessTime-', '120'),),
        removed_pattern=r'-sessTime-\d+',
        lifetime_s=60 * 60 * 2,  # 2 hours
        idle_limit_s=60,
    ),
    # Proxidize refuses a login that does not end with its '-type-residential'.
    StickyProvider(
        name='Proxidize',
        hosts=('pg.proxi.es',),
        docs_url=(
            'https://help.proxidize.com/per-gb-proxies/'
            'per-gb-connection-details-and-username-format'
        ),
        session_mark='-s-',
        own_pattern='-s-',
        later_marks=('-co-', '-st-', '-ci-', '-c-', '-type-'),
    ),
    # A sticky port of ProxyRack is one session by itself, 'session' makes more of them on it.
    StickyProvider(
        name='ProxyRack',
        hosts=('*.residential.proxyrack.net', '*.rotating.proxyrack.net'),
        docs_url=(
            'https://help.proxyrack.com/en/articles/'
            '5977249-create-multiple-sessions-on-a-sticky-port'
        ),
        ports=(range(10000, 65536),),
        session_mark=';session=',
        own_pattern='[;-]session[=-]',
        options=((';refreshMinutes=', '300'),),
        removed_pattern=r'[;-]refresh(Minutes|Seconds)[=-]\d+|[;-]autoReplace[=-]\w+',
        strict=StrictSession(options=((';autoReplace=', 'none'),)),
        lifetime_s=60 * 60 * 5,  # 5 hours
    ),
    # Mobile proxies of ProxyScrape have '-odds-5+100' in the login and keep an IP for 3 minutes.
    StickyProvider(
        name='ProxyScrape',
        hosts=('rp.scrapegw.com',),
        docs_url='https://docs.proxyscrape.com/proxies/mobile/rotation-and-sticky-sessions',
        login_pattern='-odds-',
        session_mark='-session-',
        own_pattern='-session-',
        lifetime_s=60 * 3,  # 3 minutes
    ),
    StickyProvider(
        name='ProxyScrape',
        hosts=('rp.scrapegw.com',),
        docs_url='https://docs.proxyscrape.com/proxies/residential/sticky-sessions',
        session_mark='-session-',
        own_pattern='-session-',
        options=(('-lifetime-', '1440'),),
        removed_pattern=r'-lifetime-\d+',
        lifetime_s=60 * 60 * 24,  # 1 day
    ),
    StickyProvider(
        name='ProxyWing',
        hosts=('premium.proxywing.com',),
        docs_url=(
            'https://proxywing.com/documentation/proxy-types-overview/residential-proxies/'
            'premium/connection-formats'
        ),
        is_in_password=True,
        session_mark='_session-',
        own_pattern='_session-',
        id_length=8,
    ),
    StickyProvider(
        name='PYPROXY',
        hosts=('gw.pyproxy.com',),
        docs_url=(
            'https://pyproxy.com/information/'
            'how-to-set-up-pyproxy-in-dolphin-anty-and-adspower.html'
        ),
        session_mark='-session-',
        own_pattern='-session-',
        id_length=8,
        lifetime_s=60 * 30,  # 30 minutes
    ),
    # Shifter ends a session after 120 seconds without 'ttl'. Its old plans with a port per IP have
    # the hosts 'apollo', 'zeus' and 'cronos' of 'p.shifter.io' and take no login.
    StickyProvider(
        name='Shifter',
        hosts=('p.shifter.io', '???.p.shifter.io'),
        docs_url='https://shifter.io/docs/products/residential-proxies/sessions/',
        login_pattern='^customer-',
        session_mark='-sid-',
        own_pattern='-sid-',
        options=(('-ttl-', '86400'),),
        removed_pattern=r'-ttl-\d+',
        lifetime_s=60 * 60 * 24,  # 1 day
    ),
)

LANGUAGE_BY_COUNTRY: dict[str, str] = {
    'AE': 'ar-AE',
    'AM': 'hy-AM',
    'AR': 'es-AR',
    'AT': 'de-AT',
    'AU': 'en-AU',
    'BE': 'fr-BE',
    'BG': 'bg-BG',
    'BR': 'pt-BR',
    'BY': 'ru-BY',
    'CA': 'en-CA',
    'CH': 'de-CH',
    'CL': 'es-CL',
    'CN': 'zh-CN',
    'CO': 'es-CO',
    'CY': 'el-CY',
    'CZ': 'cs-CZ',
    'DE': 'de-DE',
    'DK': 'da-DK',
    'EE': 'et-EE',
    'EG': 'ar-EG',
    'ES': 'es-ES',
    'FI': 'fi-FI',
    'FR': 'fr-FR',
    'GB': 'en-GB',
    'GE': 'ka-GE',
    'GR': 'el-GR',
    'HK': 'zh-HK',
    'HR': 'hr-HR',
    'HU': 'hu-HU',
    'ID': 'id-ID',
    'IE': 'en-IE',
    'IL': 'he-IL',
    'IN': 'en-IN',
    'IT': 'it-IT',
    'JP': 'ja-JP',
    'KR': 'ko-KR',
    'KZ': 'ru-KZ',
    'LT': 'lt-LT',
    'LU': 'fr-LU',
    'LV': 'lv-LV',
    'MX': 'es-MX',
    'MY': 'ms-MY',
    'NG': 'en-NG',
    'NL': 'nl-NL',
    'NO': 'nb-NO',
    'NZ': 'en-NZ',
    'PE': 'es-PE',
    'PH': 'en-PH',
    'PL': 'pl-PL',
    'PT': 'pt-PT',
    'RO': 'ro-RO',
    'RS': 'sr-RS',
    'RU': 'ru-RU',
    'SA': 'ar-SA',
    'SE': 'sv-SE',
    'SG': 'en-SG',
    'SI': 'sl-SI',
    'SK': 'sk-SK',
    'TH': 'th-TH',
    'TR': 'tr-TR',
    'TW': 'zh-TW',
    'UA': 'uk-UA',
    'US': 'en-US',
    'VN': 'vi-VN',
    'ZA': 'en-ZA',
}
# Only for a profile of LANGUAGES_TABLE: an older one has 'en-US' in these countries, 'hy-AM' in
# Armenia and 'ms-MY' in Malaysia. Chrome has no Armenian. In Malay it says 'en-US' in
# navigator.languages and 'ms' in Intl.
NEW_LANGUAGE_BY_COUNTRY: dict[str, str] = {
    'AD': 'ca-AD',
    'AF': 'fa-AF',
    'AG': 'en-AG',
    'AI': 'en-AI',
    'AM': 'ru-AM',
    'AO': 'pt-PT',
    'AW': 'nl-AW',
    'BB': 'en-BB',
    'BD': 'bn-BD',
    'BF': 'fr-BF',
    'BH': 'ar-BH',
    'BI': 'fr-BI',
    'BJ': 'fr-BJ',
    'BM': 'en-BM',
    'BO': 'es-BO',
    'BQ': 'nl-BQ',
    'BS': 'en-BS',
    'BW': 'en-BW',
    'BZ': 'en-BZ',
    'CD': 'fr-CD',
    'CF': 'fr-CF',
    'CG': 'fr-CG',
    'CI': 'fr-CI',
    'CK': 'en-CK',
    'CM': 'fr-CM',
    'CR': 'es-CR',
    'CU': 'es-CU',
    'CV': 'pt-PT',
    'CW': 'nl-CW',
    'DJ': 'fr-DJ',
    'DM': 'en-DM',
    'DO': 'es-DO',
    'DZ': 'ar-DZ',
    'EC': 'es-EC',
    'ET': 'am-ET',
    'FJ': 'en-FJ',
    'FK': 'en-FK',
    'GA': 'fr-GA',
    'GD': 'en-GD',
    'GF': 'fr-GF',
    'GG': 'en-GG',
    'GH': 'en-GH',
    'GI': 'en-GI',
    'GL': 'da-GL',
    'GM': 'en-GM',
    'GN': 'fr-GN',
    'GP': 'fr-GP',
    'GT': 'es-GT',
    'GW': 'pt-PT',
    'GY': 'en-GY',
    'HN': 'es-HN',
    'HT': 'fr-HT',
    'IM': 'en-IM',
    'IQ': 'ar-IQ',
    'IR': 'fa-IR',
    'JE': 'en-JE',
    'JM': 'en-JM',
    'JO': 'ar-JO',
    'KE': 'en-KE',
    'KG': 'ru-KG',
    'KI': 'en-KI',
    'KM': 'fr-KM',
    'KN': 'en-KN',
    'KW': 'ar-KW',
    'KY': 'en-KY',
    'LB': 'ar-LB',
    'LC': 'en-LC',
    'LI': 'de-LI',
    'LS': 'en-LS',
    'LY': 'ar-LY',
    'MA': 'ar-MA',
    'MC': 'fr-MC',
    'MD': 'ro-MD',
    'ME': 'sr-RS',
    'MG': 'fr-MG',
    'ML': 'fr-ML',
    'MO': 'zh-MO',
    'MQ': 'fr-MQ',
    'MR': 'ar-MR',
    'MS': 'en-MS',
    'MT': 'en-MT',
    'MU': 'en-MU',
    'MV': 'en-MV',
    'MW': 'en-MW',
    'MY': 'en-MY',
    'MZ': 'pt-PT',
    'NA': 'en-NA',
    'NC': 'fr-NC',
    'NE': 'fr-NE',
    'NI': 'es-NI',
    'NR': 'en-NR',
    'OM': 'ar-OM',
    'PA': 'es-PA',
    'PF': 'fr-PF',
    'PG': 'en-PG',
    'PK': 'en-PK',
    'PS': 'ar-PS',
    'PY': 'es-PY',
    'QA': 'ar-QA',
    'RE': 'fr-RE',
    'RW': 'en-RW',
    'SB': 'en-SB',
    'SC': 'en-SC',
    'SD': 'ar-SD',
    'SL': 'en-SL',
    'SM': 'it-SM',
    'SN': 'fr-SN',
    'SR': 'nl-SR',
    'SS': 'en-SS',
    'ST': 'pt-PT',
    'SV': 'es-SV',
    'SX': 'en-SX',
    'SY': 'ar-SY',
    'SZ': 'en-SZ',
    'TC': 'en-TC',
    'TD': 'fr-TD',
    'TG': 'fr-TG',
    'TJ': 'ru-TJ',
    'TL': 'pt-PT',
    'TM': 'ru-TM',
    'TN': 'ar-TN',
    'TO': 'en-TO',
    'TT': 'en-TT',
    'TZ': 'en-TZ',
    'UG': 'en-UG',
    'UY': 'es-UY',
    'UZ': 'ru-UZ',
    'VA': 'it-VA',
    'VC': 'en-VC',
    'VE': 'es-VE',
    'VG': 'en-VG',
    'VU': 'en-VU',
    'WS': 'en-WS',
    'YE': 'ar-YE',
    'YT': 'fr-YT',
    'ZM': 'en-ZM',
    'ZW': 'en-ZW',
}
# navigator.languages of a new profile of Chrome 159 by the language of the computer: 'es' is every
# Spanish but that of Spain. Chrome starts in English on a computer in a language that it lacks.
START_LANGUAGES: dict[str, str] = {
    'am': 'am,en-GB,en',
    'ar': 'ar,en-US,en',
    'bg': 'bg-BG,bg',
    'bn': 'bn-IN,bn,en-US,en',
    'ca': 'ca-ES,ca',
    'cs': 'cs-CZ,cs',
    'da': 'da-DK,da,en-US,en',
    'de': 'de-DE,de,en-US,en',
    'el': 'el-GR,el',
    'en': 'en-GB,en-US,en',
    'en-PH': 'en-US,en',
    'en-US': 'en-US,en',
    'es': 'es-419,es',
    'es-ES': 'es-ES,es',
    'et': 'et-EE,et,en-US,en',
    'fa': 'fa,en-US,en',
    'fi': 'fi-FI,fi,en-US,en',
    'fr': 'fr-FR,fr,en-US,en',
    'he': 'he-IL,he,en-US,en',
    'hr': 'hr-HR,hr,en-US,en',
    'hu': 'hu-HU,hu,en-US,en',
    'id': 'id-ID,id,en-US,en',
    'it': 'it-IT,it,en-US,en',
    'ja': 'ja,en-US,en',
    'ko': 'ko-KR,ko,en-US,en',
    'lt': 'lt,en-US,en,ru,pl',
    'lv': 'lv-LV,lv,en-US,en',
    'nb': 'nb-NO,nb,no,nn,en-US,en',
    'nl': 'nl-NL,nl,en-US,en',
    'pl': 'pl-PL,pl,en-US,en',
    'pt': 'pt-PT,pt,en-US,en',
    'pt-BR': 'pt-BR,pt,en-US,en',
    'ro': 'ro-RO,ro,en-US,en',
    'ru': 'ru-RU,ru,en-US,en',
    'sk': 'sk-SK,sk,cs,en-US,en',
    'sl': 'sl-SI,sl,en-GB,en',
    'sr': 'sr-RS,sr,en-US,en',
    'sv': 'sv-SE,sv,en-US,en',
    'th': 'th-TH,th',
    'tr': 'tr-TR,tr,en-US,en',
    'uk': 'uk-UA,uk,en-US,en',
    'vi': 'vi-VN,vi,fr-FR,fr,en-US,en',
    'zh': 'zh-TW,zh,en-US,en',
    'zh-CN': 'zh-CN,zh',
}
# On a Mac in the English of these countries Chrome runs as 'en-US', Chrome on Windows as 'en-GB'.
MAC_AMERICAN_COUNTRIES: frozenset[str] = frozenset({'CA', 'RW', 'SX'})

CHROME_PATHS_BY_PLATFORM: dict[str, tuple[str, ...]] = {
    'darwin': (
        '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    ),
    'linux': (
        '/opt/google/chrome/chrome',
        '/usr/bin/google-chrome',
        '/usr/bin/google-chrome-stable',
    ),
    # Chrome installed without admin rights lives in LOCALAPPDATA: patchright looks there too.
    'win32': (
        r'${LOCALAPPDATA}\Google\Chrome\Application\chrome.exe',
        r'${PROGRAMFILES}\Google\Chrome\Application\chrome.exe',
        r'${PROGRAMFILES(X86)}\Google\Chrome\Application\chrome.exe',
    ),
}

ABS_PATHS_BY_PLATFORM: dict[str, tuple[str, ...]] = {
    'darwin': (
        '/Applications/abs.app/Contents/MacOS/abs',
        '~/Applications/abs.app/Contents/MacOS/abs',
    ),
}
ABS_BUNDLE_ID = 'io.github.maestroofautomation.abs'
ABS_PROCESS_PATTERN = r'abs\.app/Contents/MacOS/abs( |$)'
ABS_COMMAND_HINT = ' or run antidetect abs install'
ABS_MISSING_HINT = f'ABS is not downloaded: get it in Settings{ABS_COMMAND_HINT}'
ABS_NO_BUILD_HINT = (
    'ABS has no build for this computer yet, and os, device and seed need it: give the profile '
    'the browser chrome or chromium'
)
ABS_OFFLINE_HINT = (
    'Behind a company proxy set HTTPS_PROXY. Without internet take the archive from another '
    'computer: antidetect abs install <archive>'
)
ABS_FOLDER_HINT = (
    'ABS cannot go to {path}: {error}. Free the disk or name another folder in '
    'ANTIDETECT_ABS_HOME'
)
ABS_INSTALL_PATH: Path = Path.home() / HOME_DATA_DIR / 'abs'
# The copy of the driver of patchright without the traces of automation, see antidetect/driver.py.
DRIVER_DIR: Path = Path.home() / HOME_DATA_DIR / 'driver'
DRIVER_PATCHED_MARKER = 'ANTIDETECT_PATCHED'
DRIVER_USED_FILE = 'last-used'
DRIVER_LOCAL_BROWSERS = '.local-browsers'
# antidetect/focus.py: the state of a tab Chrome hides in the background.
FOCUS_VISIBILITY_SCRIPT = 'document.visibilityState'
FOCUS_HIDDEN_STATE = 'hidden'
FOCUS_CHECK_TIMEOUT_S = 5
# wait_for_function with real focus polls this often instead of on every animation frame.
FOCUS_POLLING_MS = 100
# Chrome shows nothing of a page and drops its keys and clicks until the first text or picture, on a
# page without them for 0.5 s after the background or the 'load' event at most. We wait 3 s for a
# page that hangs. A hidden tab paints nothing until it comes to the front, 'about:blank' has no
# first byte.
PAGE_PAINTED_JS = """() => {
  if (document.visibilityState === 'hidden') return true;
  if (performance.getEntriesByName('first-contentful-paint').length) return true;
  const [page] = performance.getEntriesByType('navigation');
  if (!page?.responseStart) return true;
  const shown = performance.getEntriesByType('visibility-state').at(-1).startTime;
  const passed = time => time ? performance.now() - Math.max(time, shown) : 0;
  const [paint] = performance.getEntriesByName('first-paint');
  return passed(paint?.startTime) > 500 || passed(page.domComplete) > 500
    || passed(page.responseStart) > 3000;
}"""
PAGE_PAINTED_POLLING_MS = 50
ABS_DOWNLOADS_DIR = '.downloads'
ABS_LOCK_FILE = '.install.lock'
ABS_PARTIAL_PREFIX = '.partial-'
ABS_RELEASES_URL = (
    'https://api.github.com/repos/MaestroOfAutomation/AntidetectBrowserSolution/releases'
    '?per_page=100'
)
ABS_TAG_PREFIX = 'abs-'
ABS_ARCHIVE_SUFFIX = '.tar.xz'
ABS_VERSION = '159.0.8154.113-6'
ABS_VERSION_HINT = f'"{{version}}" is no version of ABS, write one like {ABS_VERSION}'
ABS_ARCHIVE_BY_TARGET: dict[str, AbsArchive] = {
    'macos-arm64': AbsArchive(
        size_bytes=115_652_108,
        sha256='4d5c723978ae63a82a9d873406ddfaf64d3d9bb3e0852d77b3113d53e09f454b',
    ),
    'windows-x64': AbsArchive(
        size_bytes=149_011_920,
        sha256='e72dbfd5f0999d6404be6985b5344c5db30879fcfc97e7728d74cf3845ce0154',
    ),
    'linux-x64': AbsArchive(
        size_bytes=138_595_272,
        sha256='6d662fd6bcd50ce5554940c5fa32959ce11f0446d2a5b4aa6c3adcde1ec9902e',
    ),
}
ABS_SUMS_FILE = 'SHA256SUMS'
ABS_HOME_ENV = 'ANTIDETECT_ABS_HOME'
ABS_DOWNLOADS_ENV = 'ANTIDETECT_ABS_DOWNLOADS'
ABS_DOWNLOADS_URL = (
    'https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/releases/download'
)
ABS_TARGET_BY_SYSTEM: dict[tuple[str, str], str] = {
    ('darwin', 'arm64'): 'macos-arm64',
    ('win32', 'AMD64'): 'windows-x64',
    ('linux', 'x86_64'): 'linux-x64',
}
WINDOWS_11_BUILD = 22000
APP_CONTROL_KEY = r'SYSTEM\CurrentControlSet\Control\CI\Policy'
APP_CONTROL_VALUE = 'VerifiedAndReputablePolicyState'
APP_CONTROL_WARNING = (
    'Smart App Control of Windows is on. It can block ABS, which has no signature. If ABS does not '
    'start, use Google Chrome.'
)
# The driver of patchright prints 'Error: getaddrinfo ENOTFOUND cdn.playwright.dev' or
# '[Error: ENOSPC: no space left on device, write]', a stack and 'Error: Download failure, code=1'.
DRIVER_ERROR_PATTERN = r'\[?Error: (?!Download failure|Failed to download)([^\]]+)'
OFFLINE_ERROR_PATTERN = (
    r'ENOTFOUND|EAI_AGAIN|ECONNREFUSED|ECONNRESET|ETIMEDOUT|ENETUNREACH|EHOSTUNREACH|timed out'
)
ABS_BINARY_BY_PLATFORM: dict[str, str] = {
    'darwin': 'abs.app/Contents/MacOS/abs',
    'win32': 'chrome.exe',
    'linux': 'chrome',
}
ABS_APP_DIR = 'abs.app'
ABS_APP_BINARY = 'Contents/MacOS/abs'
ABS_FRAMEWORK_PATH = 'Contents/Frameworks/abs Framework.framework'
CHROME_FRAMEWORK_PATH = 'Contents/Frameworks/Google Chrome Framework.framework'
WIDEVINE_DIR = 'WidevineCdm'
MODEL_LIBRARY_FILE = 'liboptimization_guide_internal.dylib'
# The rights that the installer of Chrome gives its folder on Windows: chromeInstallFiles and
# lpacChromeInstallFiles. The process of protected video runs in a sandbox that reads nothing else,
# without them a page finds no PlayReady, which Chrome on Windows 11 has.
SANDBOX_SIDS: tuple[str, ...] = (
    'S-1-15-3-1024-3424233489-972189580-2057154623-747635277-1604371224-316187997-3786583170-'
    '1043257646',
    'S-1-15-3-1024-2302894289-466761758-1166120688-1039016420-2430351297-4240214049-4028510897-'
    '3317428798',
)
GITHUB_API_HEADERS: dict[str, str] = {
    'Accept': 'application/vnd.github+json',
    'User-Agent': PACKAGE_NAME,
    'X-GitHub-Api-Version': '2022-11-28',
}
# With a seed abs keeps navigator.webdriver false by itself. Without this switch Chrome raises no
# bar about unsupported switches, and --test-type, which hides the bar, takes the 19 Google voices
# out of speechSynthesis.getVoices(): fingerprint.com flags noise of abs as anti_detect_browser.
ABS_REMOVED_DEFAULT_ARGS: tuple[str, ...] = ('--disable-blink-features=AutomationControlled',)
# Playwright adds this switch for a SOCKS5 proxy, word for word. Chrome shows a bar about an
# unsupported switch over the page, which takes the height of the window from the page. A SOCKS5
# proxy resolves the names of the pages itself: without the switch Chrome looks up names only in
# its cache and the hosts file.
SOCKS_RESOLVER_RULES_ARG = '--host-resolver-rules="MAP * ~NOTFOUND , EXCLUDE {host}"'
# WebRTC of Chrome looks up the host of 'turn:NAME?transport=tcp' and of an ICE candidate past the
# proxy, so a site sees the DNS server of the user. abs does not.
RESOLVER_RULES_ARG = '--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE {host}'
# With 127.0.0.1 here Chrome 159 adds its other addresses of the own computer by itself, 'localhost'
# and '0.0.0.0'. Chromium 156 sends 'http://0.0.0.0:54321' to the proxy.
OWN_COMPUTER_BYPASS = '127.0.0.1,0.0.0.0,[::],[::ffff:0:0]'
# With the DNS servers of Google or Cloudflare in the system Chrome connects to dns.google and
# chrome.cloudflare-dns.com by itself, past the proxy. The resolver rule above stops it, but abs
# starts without the rule.
DNS_UPGRADE_FEATURE = 'DnsOverHttpsUpgrade'
NETWORK_TIME_FEATURE = 'NetworkTimeServiceQuerying'
# Chromium runs with its field trials for tests, Google Chrome does not. On Windows they put the
# network service into a container, which cannot read the folder of Playwright: "Sandbox cannot
# access executable ...\ms-playwright\chromium-1248\...\chrome.exe ... Access is denied. (0x5)".
# The service starts again without the container, and the first page fails with net::ERR_ABORTED.
NETWORK_SANDBOX_FEATURE = 'NetworkServiceSandbox'
# PlayReady of Chrome, which only Windows has: abs before ABS_PROTECTED_VIDEO_VERSION offers it to
# sites with every identity.
PLAYREADY_FEATURE = 'HardwareSecureDecryption'
# Chrome 160 on Linux keeps slight hinting at a device scale above 1. macOS hints no letters: with
# it '18px Arial' at the scale 2 has actualBoundingBoxAscent 13, without it 14.
HINTING_FEATURE = 'SlightHintingWithSubpixelPositioning'
HEADLESS_WARNING = (
    'This browser tells sites that it has no window: start it with a window, or with '
    'headless=virtual on Linux'
)
HEADLESS_ABS_WARNING = (
    f'This browser tells sites that it has no window: download ABS in Settings{ABS_COMMAND_HINT} '
    'and give the profile the browser ABS, or start it with a window'
)
# Chrome on macOS and Windows takes its client hints from the driver. A request of a page that the
# user leaves has empty ones: navigator.sendBeacon() of 'pagehide' sends Sec-CH-UA-Arch: "".
HEADLESS_TRACE_WARNING = (
    'Sites can still notice that this browser has no window: start it with a window'
)
HEADLESS_TRACE_ABS_WARNING = (
    'Sites can still notice that this browser has no window, ABS does not show it: download ABS '
    f'in Settings{ABS_COMMAND_HINT} and give the profile the browser ABS, or start it with a window'
)
# Extensions that Google Chrome brings itself: video calls, the Google voices, Gemini. A script
# takes the worker of its own extension as context.service_workers[0].
CHROME_EXTENSION_IDS: tuple[str, ...] = (
    'nkeimhogjdpnpccoofpliimaahmaaome',
    'fignfifoniblkonapihmkfakmlgkbkcf',
    'admccjkmockfdflocgggjfgdacdodkdf',
)
EXTENSION_PROXY_PERMISSION = 'proxy'
# chrome.privacy.network.webRTCIPHandlingPolicy of an extension wins over the one of Preferences:
# WebRTC of Chrome and Chromium sends UDP past the proxy then.
EXTENSION_WEBRTC_PERMISSION = 'privacy'
EXTENSION_WARNING_BY_PERMISSION: dict[str, str] = {
    EXTENSION_PROXY_PERMISSION: (
        '{names} can change the proxy of the browser: sites may see the real IP. '
        'Take it out of the profile or start without extensions'
    ),
    EXTENSION_WEBRTC_PERMISSION: (
        '{names} can let WebRTC past the proxy: sites may see the real IP. '
        'Take it out of the profile or start without extensions'
    ),
}
EVERY_PAGE_RIGHT_TEXT = 'Reads and changes every page'
EXTENSION_VISIBLE_RIGHT = 'web_accessible_resources'
# Only what Chrome itself warns about: 'storage', 'alarms' or 'contextMenus' give no power.
RIGHT_TEXT_BY_PERMISSION: dict[str, str] = {
    EXTENSION_PROXY_PERMISSION: 'Can change the proxy',
    EXTENSION_WEBRTC_PERMISSION: 'Can change the privacy settings',
    'debugger': 'Controls the whole browser',
    'cookies': 'Reads and changes cookies',
    'history': 'Sees the browsing history',
    'tabs': 'Sees the open tabs',
    'webNavigation': 'Sees the open tabs',
    'topSites': 'Sees the browsing history',
    'clipboardRead': 'Reads what you copy',
    'nativeMessaging': 'Talks to programs of this computer',
    'webAuthenticationProxy': 'Can answer for your passkeys',
    'browsingData': 'Can delete cookies and history',
    'management': 'Manages other extensions',
    'downloads': 'Manages downloads',
    'bookmarks': 'Reads and changes bookmarks',
    'declarativeNetRequest': 'Blocks parts of pages',
    'contentSettings': 'Changes what sites may do',
    'desktopCapture': 'Can record the screen',
    'tabCapture': 'Can record the screen',
    'geolocation': 'Knows where you are',
    # A field of the manifest: any site can load 'chrome-extension://<id>/icon.png' then.
    EXTENSION_VISIBLE_RIGHT: 'Can be seen by any site',
}
EXTENSION_FAILED_WARNING = (
    'The extension {name} did not load, fix its folder or delete it. Chrome says: {reason}'
)
# Google Chrome ignores --load-extension. Its switch turns off all other extensions: those of the
# Chrome Web Store and those of DevTools.
EXTENSION_SWITCH_BY_BROWSER: dict[BrowserKind, str] = {
    BrowserKind.CHROME: '--disable-extensions-except',
    BrowserKind.CHROMIUM: '--load-extension',
    BrowserKind.ABS: '--load-extension',
}
# An older Google Chrome answers 'Method not available.' to Extensions.loadUnpacked.
EXTENSION_COMMANDS_VERSION: tuple[int, ...] = (149,)
# "location" of an extension in the files of Chrome: 1 of the Chrome Web Store, 4 'Load unpacked'.
PERSON_EXTENSION_LOCATIONS: frozenset[int] = frozenset({1, 4})
# "creation_flags" of an extension that came with Extensions.loadUnpacked, its "location" is 4 too.
DEVTOOLS_EXTENSION_FLAG: int = 1 << 15
EXTENSIONS_EXCEPT_FEATURE = 'DisableDisableExtensionsExceptCommandLineSwitch'
# {"pmpfpnafgoajehacekmnpibboiphcaml": {"version": "1.2.0", "urls": ["https://wallet.example/hi"]}}
INSTALL_PAGES_FILE = 'install-pages.json'
INSTALL_PAGE_PREFIXES: tuple[str, ...] = ('http://', 'https://', 'chrome-extension://')
INSTALL_PAGE_FILE_SUFFIXES: frozenset[str] = frozenset({'.html', '.js', '.json', '.mjs'})
# With this feature VideoFrame.timestamp of a camera or a WebRTC track is the uptime of the
# computer, in microseconds: every profile gives a site the same time of the last boot.
UPTIME_FEATURE = 'BreakoutBoxPreferCaptureTimestampInVideoFrames'
# Google turns features of Google Chrome on and off with a variations seed. abs never asks for one,
# Google Chrome uses it from the second start of a profile on. Without it a page sees 'fence' in
# window and no navigator.globalPrivacyControl. These studies have 100 % of the stable channel on
# Windows, macOS and Linux (seed of 25.12.2026).
FIELD_TRIALS: tuple[FieldTrial, ...] = (
    # 'UniversalOptOutSettings', 157.0.8102.0 to 161.0.8201.*.
    FieldTrial(
        features=('GlobalPrivacyControlApi',),
        is_enabled=True,
        first_version=(157, 0, 8102),
        end_version=(161, 0, 8202),
    ),
    # 'FencedFramesDeprecation', 157.* to 160.0.8169.0.
    FieldTrial(
        features=('FencedFrames',),
        is_enabled=False,
        first_version=(157,),
        end_version=(160, 0, 8169, 1),
    ),
    # OptimisticDnsForTcp, 152.0.7967.0 to 160.0.8165.0. Without a proxy Chrome leaves an IPv6
    # address that does not answer after 1.1 round trips, 50 ms at least, and not after 300 ms.
    FieldTrial(
        features=(
            'OptimisticDnsForTcp:use_stale_connectors/true',
            'EnableIntermediateDnsResults',
            'AdjustIPv6FallbackTime:fallback_time/100ms',
            'IPv6FallbackBasedOnRTT:IPv6FallbackRTTMultiplier/1.1/IPv6FallbackMin/50ms'
            '/IPv6FallbackMax/1500ms',
        ),
        is_enabled=True,
        first_version=(152, 0, 7967),
        end_version=(160, 0, 8165, 1),
    ),
    # 'RustOpenH264EncodingKillSwitch', group 'Disabled_EmergencyKillSwitch', 159.0.8147.0 to
    # 161.0.8212.*, Linux x64 alone. Chrome 160 encodes H.264 there with a port of OpenH264 to Rust.
    FieldTrial(
        features=('RustOpenH264Encoding',),
        is_enabled=False,
        first_version=(159, 0, 8147),
        end_version=(161, 0, 8213),
        is_linux_only=True,
    ),
)
# 1601-01-01, the zero of the times that Chrome writes, to 1970-01-01.
CHROME_EPOCH_OFFSET_US = 11_644_473_600_000_000
# Chrome asks https://www.google.com/async/folae?client_country=de&client_locale=de-DE at every
# start. Without a seed the country is the region in the settings of this computer, with a seed
# the one of the exit IP that downloaded it first.
COUNTRY_ARG = '--variations-override-country={country}'
# patchright turns this feature on with an --enable-features of its own.
DRIVER_FEATURE = 'CDPScreenshotNewSurface'
# A Chrome window keeps the picture of the last page until the next one has text, and first-paint
# equals first-contentful-paint. --headless turns that off: a page whose text comes after 300 ms has
# a first-paint of 16 ms, in a window of 332.
PAINT_HOLDING_FEATURE = 'PaintHolding'
# macOS keeps one cache of compiled shaders for all profiles of a browser. A shader that another
# profile compiled takes 13 ms in place of 368, so a site can mark a computer with a set of them.
MAC_SHADER_CACHE_ARG = '--disable-metal-shader-cache'
# Chrome that a Windows administrator starts goes on in a new process without these rights. The
# first one ends with code 0, and the driver loses its pipes: 'Target page, context or browser has
# been closed'.
WINDOWS_ADMIN_ARG = '--do-not-de-elevate'
# abs from 159.0.8154.113 on gives every browser folder with an identity its own cache of shaders,
# '/var/folders/…/C/abs.<32 hex digits>'. Its 'owner' file holds the path of the name file, and
# '0/abs.<…>' and 'T/abs.<…>' next to 'C' are links to their parent.
METAL_CACHE_NAME_FILE = 'MetalCacheName'
METAL_CACHE_NAME_PATTERN = r'abs\.[0-9A-Fa-f]{1,60}'
METAL_CACHE_OWNER_FILE = 'owner'
# The numbers of <unistd.h> of macOS: os.confstr_names of Python 3.13 has no 'CS_DARWIN_USER_DIR'.
DARWIN_USER_DIR = 65536
DARWIN_USER_TEMP_DIR = 65537
DARWIN_USER_CACHE_DIR = 65538
# EditingBehaviorType of Blink. In Chrome on macOS a right click selects the word under it.
EDITING_ARG_BY_PLATFORM: dict[FingerprintPlatform, str] = {
    FingerprintPlatform.MACOS: '--blink-settings=editingBehaviorType=0',
    FingerprintPlatform.WINDOWS: '--blink-settings=editingBehaviorType=1',
    FingerprintPlatform.LINUX: '--blink-settings=editingBehaviorType=2',
}
# LanguageModel.availability() of abs on a Mac with 8 GB is 'unavailable', for a profile with 32 GB
# too: only Google Chrome has the library that measures the GPU, and Chromium without it asks for
# 15000 MB of memory. 5 is the class "High", Chrome finds 5 or 6 on an Apple M4 Pro.
AI_MODEL_CLASS_ARG = '--optimization-guide-performance-class=5'
# With {expectedInputs: [{type: 'audio'}]} Chromium asks for 6144 MB of GPU memory. abs knows of
# none, a Mac with 16 GB has more, and Chrome says 'downloadable' there.
AI_MODEL_AUDIO_FEATURE = 'OnDeviceModelGpuAudioInput:on_device_model_audio_input_vram_min/0'
# The same answer on a Mac with 15000 MB of memory or more: Chromium runs the model on its CPU. The
# class "High" would make the download 4.27 GB instead of 2.86 GB there.
AI_MODEL_CPU_AUDIO_FEATURE = 'OnDeviceModelCpuAudioInput'
# Separate GPUs with 8 GB of memory or more: Chrome on Windows says 'downloadable' with an RTX 4060.
# An RTX 3060 Laptop has 6 GB.
AI_MODEL_AUDIO_GPU_PATTERN = (
    r'RTX (?!3060 Laptop)(30|40|50)[6-9]0|RX (6600|6650|6700|7600|7800|9060)|Arc\(TM\) B580'
)
# Web features that Chrome has on macOS and not on the OS of the identity.
MAC_FEATURES_BY_PLATFORM: dict[FingerprintPlatform, tuple[str, ...]] = {
    FingerprintPlatform.WINDOWS: ('BarcodeDetector',),
    FingerprintPlatform.LINUX: (
        'BarcodeDetector',
        'PlatformAudioEncoder',
        'WebBluetooth',
        'WebShare',
    ),
}
# From this build abs logs in to a SOCKS5 proxy by itself, with the login of ABS_SOCKS5_PROXY, and
# sends the UDP of WebRTC through the proxy, showing the exit IP of ABS_WEBRTC_IP as its network.
ABS_PROXY_VERSION: tuple[int, ...] = (159, 0, 8154, 59, 3)
# From this build WebRTC of abs behind any proxy takes the policy 'default': two connections of a
# page meet as in Chrome, and no packet goes past the proxy. Without UDP in the proxy older builds
# show the exit IP as the answer of a STUN server that got no request.
ABS_HOME_WEBRTC_VERSION: tuple[int, ...] = (159, 0, 8154, 113, 6)
# The first build of abs that knows each value of its key "revision". With 2 it draws the canvas of
# the claimed PC, with 3 a Windows PC on Linux has the letter widths of DirectWrite to the last
# digit. Without the key it is 159.0.8154.113-5, by whose pictures sites know an older profile.
# No build on Chrome 159 knows 3, not even a later repair of 159.0.8154.113-6.
ABS_VERSION_BY_REVISION: dict[int, tuple[int, ...]] = {
    2: (159, 0, 8154, 113, 6),
    3: (160, 0, 0, 0, 0),
}
# From this build abs itself hides Widevine on Linux and PlayReady on Windows from the sites of a
# profile of another OS.
ABS_PROTECTED_VIDEO_VERSION: tuple[int, ...] = (160, 0, 0, 0, 0)
# From this build abs opens sites over HTTP/3 and WebTransport through the UDP of the SOCKS5 proxy
# of ABS_QUIC_PROXY. Google Chrome without a proxy takes h2 for the first requests to a site, then
# h3, behind any proxy only h2.
ABS_QUIC_VERSION: tuple[int, ...] = (160, 0, 0, 0, 0)
ABS_QUIC_PROXY_ENV = 'ABS_QUIC_PROXY'
ABS_SOCKS5_PROXY_ENV = 'ABS_SOCKS5_PROXY'
ABS_WEBRTC_IP_ENV = 'ABS_WEBRTC_IP'
# Seeds that abs reads as none, and then it ignores the whole identity file.
SEED_OFF_VALUES: frozenset[str] = frozenset({'off', 'false', '0', 'disable', 'disabled'})
FINGERPRINT_FILE = 'fingerprint.json'
# Names of an OS that abs takes, "windws" stops it at its start.
FINGERPRINT_PLATFORM_NAMES: frozenset[str] = frozenset({
    'windows',
    'win',
    'macos',
    'mac',
    'linux',
    'host',
})
# abs from 159.0.8154.113 on ends with code 78 and this line when it cannot take the identity file:
# 'abs does not start without its identity: unknown platform "windws", use windows, macos or linux'.
IDENTITY_REFUSED_PATTERN = r'abs does not start without its identity: ([^\n]+)'
IDENTITY_PROBLEM_TEXT = (
    'ABS did not take the identity of this profile: {reason}. Fix the identity keys of the profile'
)
FINGERPRINT_PLATFORM_BY_SYSTEM: dict[str, FingerprintPlatform] = {
    'darwin': FingerprintPlatform.MACOS,
    'linux': FingerprintPlatform.LINUX,
    'win32': FingerprintPlatform.WINDOWS,
}
# Devices of the identity of another OS. The GPU strings are the ones Chrome reports through
# WEBGL_debug_renderer_info, the weights their share in the Chrome traffic of December 2026. Table
# 1 holds the devices of app 2.6 and earlier, the macOS ones in the order of kMacs of abs: abs takes
# the menu bar height of the Mac it draws itself, so Auto has to draw the same one. Weight 0 is a
# device of table 1 released before December 2019, kept only for the profiles that have it. Table 2
# holds the devices of app 2.7, table 3 the GPUs whose WebGPU abs shows from 159.0.8154.59-6: AMD
# Strix Point, Krackan, Strix Halo and the Ryzen 9000 iGPU on Windows, Intel Gen12 and later on
# Mesa and NVIDIA on Linux.
DEVICES_PATH: Path = Path(__file__).resolve().parent / 'devices.json'
DEVICE_PRESETS_BY_PLATFORM: dict[FingerprintPlatform, tuple[DevicePreset, ...]] = {
    FingerprintPlatform(platform): tuple(
        DevicePreset(**record)
        for record in records
    )
    for platform, records in json.loads(DEVICES_PATH.read_text(encoding='utf-8')).items()
}
# From table 4 the seed draws the parts of a PC one by one: the graphics card, then a processor,
# memory, a screen and a version of Windows that PCs with this card have. The weights come from the
# Chrome traffic of December 2026, the Steam survey and StatCounter of November 2026.
DEVICE_AXES_PATH: Path = Path(__file__).resolve().parent / 'device_axes.json'
RAW_DEVICE_AXES: dict[str, dict] = json.loads(DEVICE_AXES_PATH.read_text(encoding='utf-8'))
DEVICE_BASES_BY_PLATFORM: dict[FingerprintPlatform, tuple[DeviceBase, ...]] = {
    FingerprintPlatform(platform): tuple(
        DeviceBase(
            gpu_renderer=record['gpu_renderer'],
            form=record['form'],
            weight=record['weight'],
            cpus=tuple(CpuShare(*share) for share in record['cpus']),
            memory_weights={
                int(memory_gb): weight
                for memory_gb, weight in record['memory_gb'].items()
            },
            displays=tuple(
                DisplayShare(*share)
                for share in axes['displays'][record['displays']]
            ),
            version_weights=record['versions'],
        )
        for record in axes['bases']
    )
    for platform, axes in RAW_DEVICE_AXES.items()
}
MEDIA_NAMES_BY_FORM: dict[FingerprintPlatform, dict[str, MediaNames]] = {
    FingerprintPlatform(platform): {
        form: MediaNames(
            audio=[(microphone, speakers) for microphone, speakers in names['audio']],
            cameras=names['cameras'],
        )
        for form, names in axes['media'].items()
    }
    for platform, axes in RAW_DEVICE_AXES.items()
}
# Macs of the Chrome traffic of December 2026. A key of menu_bars is the first macOS with these
# heights: 1512x982 had 38 on macOS 15 and has 33 on macOS 26. The releases start at the last one
# with new emoji, 26.4.0 on macOS 26: a page sees which emoji the fonts have.
MAC_AXES_PATH: Path = Path(__file__).resolve().parent / 'mac_axes.json'
RAW_MAC_AXES: dict = json.loads(MAC_AXES_PATH.read_text(encoding='utf-8'))
MAC_BASES: tuple[MacBase, ...] = tuple(
    MacBase(
        gpu_renderer=record['gpu_renderer'],
        model=record['model'],
        weight=record['weight'],
        core_weights={
            int(cores): weight
            for cores, weight in record['cores'].items()
        },
        memory_weights={
            int(memory_gb): weight
            for memory_gb, weight in record['memory_gb'].items()
        },
        panel_displays=tuple(
            DisplayShare(*share)
            for share in RAW_MAC_AXES['panels'].get(record['panel'], ())
        ),
        first_macos=tuple(map(int, record['macos'].split('.'))),
        unsold_memory={
            int(cores): sizes
            for cores, sizes in record.get('unsold', {}).items()
        },
    )
    for record in RAW_MAC_AXES['bases']
)
# Fingerprint Pro took a Mac with a display of scale 1 for a 'virtual machine' in 2 visits of 4,
# one of scale 2 in 1 of 6.
MAC_EXTERNAL_DISPLAYS: tuple[DisplayShare, ...] = tuple(
    DisplayShare(*share)
    for share in RAW_MAC_AXES['external_displays']
)
MAC_MENU_BARS_BY_VERSION: dict[int, dict[str, int]] = {
    int(version): heights
    for version, heights in RAW_MAC_AXES['menu_bars'].items()
}
MAC_RELEASES_BY_VERSION: dict[int, list[tuple[int, ...]]] = {
    int(version): [
        tuple(int(number) for number in release.split('.'))
        for release in releases
    ]
    for version, releases in RAW_MAC_AXES['releases'].items()
}
MAC_DOCK_WEIGHTS: dict[int, int] = {
    int(height): weight
    for height, weight in RAW_MAC_AXES['docks'].items()
}
# Weights of 0, 1, 2 and 3 releases behind the macOS of this Mac: '27.2.0' is 1 behind '27.3.0'.
MAC_RELEASE_LAG_WEIGHTS: list[int] = [50, 25, 15, 10]
# Chips whose GPUs Metal puts into one family: Apple7, Apple8, Apple9 and Apple10. Families do not
# draw alike: Dawn has workarounds for the shaders of Apple9 alone, and a page hashes the pixels.
MAC_GPU_FAMILIES: tuple[frozenset[str], ...] = (
    frozenset({'M1'}),
    frozenset({'M2'}),
    frozenset({'M3', 'M4', 'A18'}),
    frozenset({'M5'}),
    frozenset({'M6'}),
)
# 'Intel(R) Arc(TM) B580 Graphics' is a card of its own, 'Intel(R) Arc(TM) 140V GPU (16GB)' a part
# of the processor.
DISCRETE_GPU_PATTERN = re.compile(r'GeForce|Radeon RX|Arc\(TM\) [AB]\d')
MAC_GPU_RENDERER = 'ANGLE (Apple, ANGLE Metal Renderer: {chip}, Unspecified Version)'
MAC_PANEL_LABEL = 'Built-in Retina Display'
HOST_DEVICE = 'host'
# 'PCI\VEN_10DE&DEV_2882' -> 'ANGLE (NVIDIA, NVIDIA GeForce RTX 4060 (0x00002882) ...'
GPU_VENDOR_BY_ID: dict[str, str] = {
    '10DE': 'NVIDIA',
    '1002': 'AMD',
    '8086': 'Intel',
}
# 'PCI\VEN_10DE&DEV_2882' starts with '28', the longest start wins. Generations go from the oldest
# to the newest. src/dawn/gpu_info.json of Dawn names them to WebGPU, but takes '15E7' for RDNA 2
# and '1506' for RDNA 3. Their video codecs differ, and a site can ask for them.
GPU_GENERATIONS_BY_VENDOR: dict[str, dict[str, tuple[str, ...]]] = {
    'NVIDIA': {
        'Kepler': ('0F', '10', '11', '12'),
        'Maxwell': ('13', '14', '16', '17'),
        'Pascal': ('15', '1B', '1C', '1D'),
        'Turing': ('1E', '1F', '21'),
        'Ampere': ('20', '22', '24', '25'),
        'Lovelace': ('26', '27', '28'),
        'Blackwell': ('2B', '2C', '2D', '2F'),
    },
    'AMD': {
        # 'RX 6400' and 'RX 6500 XT' are RDNA 2 without a video encoder. Most older cards have one.
        'Navi 24': ('742', '743'),
        'GCN 1': (
            '130', '131', '660', '661', '666', '679', '680', '681', '682', '683',
        ),
        'GCN 2': ('664', '665', '67A', '67B', '983', '985'),
        'GCN 3': ('690', '692', '693', '730', '987', '98E'),
        'GCN 4': ('67C', '67D', '67E', '67F', '694', '698', '699', '6FD', '992'),
        'GCN 5': (
            '66A', '686', '687', '69A', '15D', '15E7', '1636', '1638', '164C',
        ),
        'RDNA 1': ('731', '734', '736'),
        'RDNA 2': (
            '73A', '73B', '73D', '73E', '73F', '740', '143', '15E', '163F', '164',
            '168', '13C', '13F', '1506',
        ),
        'RDNA 3': (
            '744', '745', '747', '748', '150', '15B', '15C', '190', '158', '111',
        ),
        'RDNA 4': ('755', '759'),
    },
    'Intel': {
        'Gen 7': ('01', '04', '0A', '0C', '0D', '0F'),
        'Gen 8': ('16', '22'),
        'Gen 9': ('19', '31', '3E', '5A', '59', '87', '9B'),
        'Gen 11': ('8A', '45', '4E', '98'),
        'Gen 12 LP': ('46', '4C', '49', '9A', 'A7'),
        'Gen 12 HP': ('4F', '56'),
        'Xe LPG': ('7D', 'B6'),
        'Xe 2': ('64', 'E2'),
        'Xe 3': ('B0', 'FD'),
    },
}
# What a site can notice about a PC in place of this one.
PC_VENDOR_WARNING = (
    '{device} has a graphics card of another vendor: canvas and WebGL draw like the {card} of this '
    'computer, and a site can tell.'
)
PC_CODEC_WARNING = (
    '{device} can have a video codec that the {card} of this computer does not have, and a site '
    'can ask for it.'
)
PC_FORM_WARNING = (
    '{device} and this computer are not both laptops or both desktops: the screen and the battery '
    'can tell a site.'
)
PC_UNKNOWN_WARNING = (
    'The generation of the graphics card of this computer is not known, so {device} can have a '
    'video codec that it does not have.'
)
DEVICE_TABLE: int = 6
AXES_TABLE: int = 4
LANGUAGES_TABLE: int = 5
LINUX_PANEL_TABLE: int = 6
MAC_ENGLISH_TABLE: int = 6
MAC_MEDIA_TABLE: int = 6
# The first table of the profiles that have each value of the key "revision" of abs.
TABLE_BY_REVISION: dict[int, int] = {2: 5, 3: 6}
# DEVICE_TABLE is lower: 'device_table' of a profile does not reach it yet.
PC_PARTS_TABLE: int = 7
# A page with less than the largest heap of V8 fails on heavy sites: a PC with more memory than this
# keeps the claimed one above it.
FULL_HEAP_MEMORY_MB: int = 8192
# Chromium of abs draws a Mac with this salt and takes the salts 1 to 7.
DEVICE_SALT = 6
CPU_SALT = 101
MEMORY_SALT = 102
DISPLAY_SALT = 103
VERSION_SALT = 104
AUDIO_SALT = 105
CAMERA_SALT = 106
FONTS_SALT = 107
DOCK_SALT = 108
# Chromium of abs draws the version of Windows with this salt from this list.
ABS_VERSION_SALT = 3
ABS_WINDOWS_VERSIONS: tuple[str, ...] = ('10.0.0', '15.0.0', '19.0.0')
# Families that Chrome finds on a Windows PC, each with the macOS face that abs draws it with. A
# {"font_aliases": …} of the identity file replaces the whole table of abs, whose Marlett has the
# face of Zapf Dingbats: a page finds no Marlett, and nearly every Windows PC has it.
WINDOWS_IDENTITY_PATH: Path = Path(__file__).resolve().parent / 'windows_identity.json'
CPU_TIER_PREFERENCE = 'cpu_performance_tier_override'
ABS_FONTS_VERSION: tuple[int, ...] = (159, 0, 8154, 59, 7)
# From this build abs has the behaviour of the identity's OS by itself and shows another Mac on a
# Mac. Without the number of the build, 159.0.8154.113-1: the Info.plist of an own abs has none.
ABS_IDENTITY_VERSION: tuple[int, ...] = (159, 0, 8154, 113)
ABS_FEATURES_VERSION: tuple[int, ...] = (160,)
# Chrome installs the extensions of --load-extension again at each start, abs with this ability does
# not: 'abs --fingerprint-capabilities --version' -> '{"features": ["extensions_stay"]}'.
EXTENSIONS_STAY_FEATURE = 'extensions_stay'
# Google does not release every build for every system: the stable Chrome for Linux stayed
# 159.0.8154.112 when Windows and macOS got 159.0.8154.113.
LINUX_VERSION_BY_ABS_VERSION: dict[tuple[int, ...], str] = {
    (159, 0, 8154, 113): '159.0.8154.112',
}
OFFICE_FONTS_PERCENT = 75
THAI_FONTS_PERCENT = 42
# What Chrome on D3D11 reports on every Windows GPU. 0x82F9 and 0x82FA are the clip and cull
# distances, 0x8E5C is MAX_FRAGMENT_INTERPOLATION_OFFSET_OES.
WEBGL_PARAMETERS_OF_WINDOWS: str = ','.join((
    'MAX_VIEWPORT_DIMS=32767:32767',
    'ALIASED_POINT_SIZE_RANGE=1:1024',
    'MAX_VERTEX_UNIFORM_VECTORS=4095',
    'MAX_VERTEX_UNIFORM_COMPONENTS=16380',
    'MAX_UNIFORM_BLOCK_SIZE=65536',
    'MAX_UNIFORM_BUFFER_BINDINGS=24',
    'MAX_COMBINED_VERTEX_UNIFORM_COMPONENTS=212988',
    'MAX_COMBINED_FRAGMENT_UNIFORM_COMPONENTS=200704',
    'MAX_SAMPLES=8',
    'MAX_VERTEX_UNIFORM_BLOCKS=12',
    'MAX_FRAGMENT_UNIFORM_BLOCKS=12',
    'MAX_COMBINED_UNIFORM_BLOCKS=24',
    'MAX_TEXTURE_LOD_BIAS=2',
    'UNIFORM_BUFFER_OFFSET_ALIGNMENT=256',
    'MAX_TRANSFORM_FEEDBACK_INTERLEAVED_COMPONENTS=120',
    '0x82F9=8',
    '0x82FA=8',
    '0x8E5C=0.4375',
))
HIDDEN_WEBGL_EXTENSIONS_OF_WINDOWS: tuple[str, ...] = (
    'WEBGL_compressed_texture_astc',
    'WEBGL_compressed_texture_etc',
    'WEBGL_compressed_texture_etc1',
    'WEBGL_compressed_texture_pvrtc',
    'WEBKIT_WEBGL_compressed_texture_pvrtc',
    'WEBGL_render_shared_exponent',
)
# Keys of the identity file that a device sets.
DEVICE_KEYS: tuple[str, ...] = (
    'gpu_renderer',
    'hardware_concurrency',
    'device_memory',
    'screen_width',
    'screen_height',
)
SCREEN_KEYS: frozenset[str] = frozenset({
    'color_depth',
    'color_gamut',
    'force_device_scale_factor',
    'hdr',
    'menu_bar_height',
    'screen_height',
    'screen_label',
    'screen_refresh_rate',
    'screen_width',
})
# Keys bound to the old device: sites catch the WebGL of an old graphics card under the name of a
# new one, and a seed key wins over Profile.seed in the identity file.
DEVICE_BOUND_KEYS: frozenset[str] = frozenset({
    *DEVICE_KEYS,
    *SCREEN_KEYS,
    'battery',
    'dock_height',
    'gpu_vendor',
    'media_devices',
    'platform_version',
    'seed',
    'taskbar_height',
    'webgl_extensions',
    'webgl_parameters',
    'webgpu_architecture',
    'webgpu_vendor',
})
HARDWARE_CONCURRENCY_CHOICES: tuple[int, ...] = (
    2, 4, 6, 8, 10, 11, 12, 14, 15, 16, 18, 20, 22, 24, 28, 32,
)
# Chrome 158 reports 2..32 GB on desktop (approximated_device_memory.cc).
DEVICE_MEMORY_CHOICES: tuple[int, ...] = (2, 4, 8, 16, 32)
# Height that abs takes from its screen for the taskbar: Windows 11 at 100 %, the macOS menu bar
# and dock, the panel of Linux Mint. Without a panel Chrome on Linux runs on Wayland, and there it
# tells a page that every window stands at 0, 0.
TASKBAR_HEIGHT_BY_PLATFORM: dict[FingerprintPlatform, int] = {
    FingerprintPlatform.WINDOWS: 48,
    FingerprintPlatform.MACOS: 95,
    FingerprintPlatform.LINUX: 40,
}
# The bar of GNOME, for the windows of older Linux profiles. Sites see their whole screen free.
GNOME_BAR_HEIGHT: int = 32
# Keys of the identity file of abs: its --fingerprint-* switches without the prefix.
FINGERPRINT_KEYS: frozenset[str] = frozenset({
    'accept_lang',
    'audio_base_latency',
    'audio_sample_rate',
    'battery',
    'bound_keys',
    'brand',
    'brand_version',
    'color_depth',
    'color_gamut',
    'device_memory',
    'disable_spoofing',
    'dock_height',
    'font_aliases',
    'fonts',
    'force_device_scale_factor',
    'geolocation',
    'gpu_renderer',
    'gpu_vendor',
    'hardware_concurrency',
    'hdr',
    'keyboard_layout',
    'lang',
    'locale',
    'media_devices',
    'menu_bar_height',
    'noise',
    'noise_scope',
    'platform',
    'platform_version',
    'profile_color',
    'profile_name',
    'revision',
    'screen_height',
    'screen_label',
    'screen_refresh_rate',
    'screen_width',
    'scrollbars',
    'seed',
    'taskbar_height',
    'timezone',
    'touch_points',
    'voices',
    'webauthn_platform',
    'webgl_extensions',
    'webgl_parameters',
    'webgpu',
    'webgpu_architecture',
    'webgpu_vendor',
    'webrtc_ip',
})

# patchright without its Chromium: "Executable doesn't exist at …/chromium-1248/…" and a boxed hint.
MISSING_EXECUTABLE_TEXT = "Executable doesn't exist"
CHROMIUM_MISSING_HINT = (
    'Chromium is not downloaded: press Download in Settings or run antidetect browsers --install'
)
# Ubuntu since 24.04 lets only programs that it knows make user namespaces, such as the package of
# Google Chrome. The Chromium of patchright ends with 'No usable sandbox!' there, patchright adds
# 'Chromium sandboxing failed!'. In Docker Chrome ends with 'Failed to move to new namespace'.
SANDBOX_REFUSED_PATTERN = (
    'No usable sandbox|Chromium sandboxing failed|Failed to move to new namespace|'
    'SUID sandbox helper binary was found'
)
SANDBOX_HINT = (
    'This system does not let the browser make its sandbox. Take Google Chrome instead of '
    'Chromium, in a container set ANTIDETECT_NO_SANDBOX=1'
)
ABS_SANDBOX_HINT = (
    'This system does not let ABS make its sandbox. On Ubuntu an administrator allows it once: '
    'https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/abs.md'
    '#install-on-linux. In a container set ANTIDETECT_NO_SANDBOX=1'
)
# '…/chrome: error while loading shared libraries: libnspr4.so: cannot open shared object file'.
MISSING_LIBRARY_PATTERN = r'error while loading shared libraries: ([^:\s]+)'
MISSING_LIBRARY_HINT = (
    'This Linux has no {library}, which the browser needs. On Debian and Ubuntu run '
    'sudo {python} -m patchright install-deps chromium, on others install Google Chrome: its '
    'package brings the libraries'
)
# patchright raises a bare Exception with it, and node says the reason on the terminal only:
# "node: /lib/x86_64-linux-gnu/libc.so.6: version `GLIBC_2.28' not found".
DRIVER_ENDED_TEXT = 'Connection closed while reading from the driver'
DRIVER_ENDED_HINT = (
    'The Playwright driver ended during the start. It needs macOS 13.5 or Linux with glibc 2.28, '
    'or newer, and free memory'
)
# PLAYWRIGHT_BROWSERS_PATH moves the browsers of patchright, "0" puts them inside the package.
BROWSERS_PATH_ENV = 'PLAYWRIGHT_BROWSERS_PATH'
LIBRARY_PATH_ENV = 'LD_LIBRARY_PATH'
ORIGINAL_LIBRARY_PATH_ENV = 'LD_LIBRARY_PATH_ORIG'
BROWSERS_DIR = 'ms-playwright'
# The driver writes this file into chromium-<revision>/ when a download completes.
INSTALLATION_MARKER_FILE = 'INSTALLATION_COMPLETE'

# Humanize of the library: channels myuri drives, and the page functions of its host.
HUMANIZE_CHANNELS: tuple[str, ...] = ('mouse', 'keyboard', 'scroll')
# Fields whose value a person picks in a popup of Chrome or drags: keys do not fill them.
HUMANIZE_PICKER_TYPES: frozenset[str] = frozenset({
    'color',
    'date',
    'datetime-local',
    'month',
    'range',
    'time',
    'week',
})
# patchright starts an error with the call: 'Locator.evaluate: Timeout 1000ms exceeded.' A call from
# inside of it has no name: ': Timeout 1000ms exceeded.'
API_NAME_PATTERN: re.Pattern[str] = re.compile(r'^(?:[A-Z][A-Za-z]+\.[a-z_]+)?: ')
COMES_FROM_EXIT_HINT = 'leave it out, behind a proxy it comes from the exit IP'
COMES_FROM_PC_HINT = 'leave it out, it belongs to the PC that sites see'
RARE_PC_HINT = 'leave it out, it makes a PC that nobody has'
SAVED_PROFILE_HINT = "take profile='shop-1', it keeps cookies, logins and the PC between runs"
# Arguments of Camoufox and of the launch and the contexts of Playwright.
HINT_BY_FOREIGN_ARGUMENT: dict[str, str] = {
    'addons': "take extension_names=['sample-wallet'], extensions of Chrome that the app has",
    'args': RARE_PC_HINT,
    'block_images': RARE_PC_HINT,
    'block_webrtc': "take webrtc='disabled', the default already sends no address past the proxy",
    'channel': "take browser='chrome' for Google Chrome",
    'config': 'take fingerprint_config={...}, it has other keys',
    'custom_fonts_only': RARE_PC_HINT,
    'executable_path': f"take abs_version='{ABS_VERSION}' for a build of ABS",
    'extra_http_headers': COMES_FROM_PC_HINT,
    'fingerprint': "take device='windows-rtx-3060' or seed=1234, a whole PC",
    'firefox_user_prefs': RARE_PC_HINT,
    'fonts': RARE_PC_HINT,
    'geoip': 'leave it out, behind a proxy it is always on',
    'geolocation': COMES_FROM_EXIT_HINT,
    'i_know_what_im_doing': 'leave it out, os shows every system without it',
    'locale': "take language='de-DE', without it the language comes from the exit IP",
    'persistent_context': SAVED_PROFILE_HINT,
    'screen': COMES_FROM_PC_HINT,
    'storage_state': SAVED_PROFILE_HINT,
    'timezone_id': "take timezone='Europe/Berlin', without it the time zone comes from the exit IP",
    'user_agent': COMES_FROM_PC_HINT,
    'viewport': COMES_FROM_PC_HINT,
    'webgl_config': "take device='windows-rtx-3060' or seed=1234, a whole PC",
}
HUMANIZE_MISSING_HINT = 'humanize needs myuri: pip install "antidetect[humanize]"'
HUMANIZE_SCREEN_JS = '() => [innerWidth, innerHeight, devicePixelRatio]'
# The client origin of an element in its frame, null in the top window, whose viewport is the page.
HUMANIZE_FRAME_ORIGIN_JS = (
    'e => { if (window === window.top) return null; '
    'const r = e.getBoundingClientRect(); return [r.x, r.y]; }'
)
# 'about:srcdoc', 'about:blank' and 'blob:' have no host, such a frame belongs to the site that has
# made it. Trap: 'data:' and a sandbox have the origin 'null', only the time tells them apart.
FIELD_ORIGIN_JS = """field => {
  const {origin, performance} = field.ownerDocument.defaultView;
  return origin === 'null' ? `null ${performance.timeOrigin}` : origin;
}"""
# The document of a field and whether the next key goes into it. With `isRow` the page may move the
# focus to the next field of a code, but not into a frame: that can be another site.
TYPING_PLACE_JS = """(field, isRow) => {
  const page = field.ownerDocument;
  const frames = 'iframe, frame, object, embed, fencedframe';
  const inner = field.getRootNode().activeElement;
  // An editor that a page draws by itself has the focus around the field or inside it.
  let isFocused = (field.contains(inner) && !inner.matches(frames))
    || Boolean(inner?.isContentEditable && inner.contains(field));
  let focused = page.activeElement;
  while (focused?.shadowRoot?.activeElement) focused = focused.shadowRoot.activeElement;
  const isTaken = Boolean(focused?.matches(frames));
  if (isRow) isFocused ||= !isTaken;
  return [(""" + FIELD_ORIGIN_JS + """)(field), isFocused, isTaken];
}"""
HUMANIZE_KEY_METHODS: frozenset[str] = frozenset({
    'Input.dispatchKeyEvent',
    'Input.imeSetComposition',
    'Input.insertText',
})
FOCUSED_FRAME_JS = 'element => element.getRootNode().activeElement === element'
# Chrome says '' for the value of `<input type="number">` with '12e' in it.
HUMANIZE_FILLED_JS = 'e => e.value !== "" || e.validity.badInput'
# What Chrome draws at a point, what holds a node and what a press on it presses.
# Trap: `elementFromPoint` names <fancy-button> for the words in the <slot> of its own <button>.
HUMANIZE_REACH_JS = """
  const page = e.ownerDocument;
  const shadowRoots = [];
  for (let root = e.getRootNode(); root.host; root = root.host.getRootNode()) {
    shadowRoots.push(root);
  }
  const hosts = shadowRoots.map(root => root.host);
  const holder = node => node.assignedSlot || node.parentNode || node.host;
  const holds = (outer, node) => {
    while (node && node !== outer) node = holder(node);
    return Boolean(node);
  };
  const reach = ([x, y]) => {
    let node = page.elementFromPoint(x, y);
    while (node?.shadowRoot) {
      const inner = node.shadowRoot.elementFromPoint(x, y);
      if (!inner || inner === node) break;
      node = inner;
    }
    if (!hosts.includes(node)) return node;
    return e.getRootNode().elementsFromPoint(x, y).find(inner => !hosts.includes(inner));
  };
  const hasHand = node => (
    node instanceof Element && getComputedStyle(node).cursor === 'pointer'
  );
  const findPressed = node => {
    while (node && !(node instanceof Element && (
      node.matches(`a, area, audio, button, embed, iframe, input, label, object, option, select,
        summary, textarea, video, [contenteditable], [draggable=true], [onclick], [role=button],
        [role=checkbox], [role=link], [role=menuitem], [role=option], [role=radio], [role=slider],
        [role=switch], [role=tab]`)
      || (hasHand(node) && !hasHand(holder(node)))
    ))) node = holder(node);
    return node;
  };
"""
HUMANIZE_HIT_JS = '(e, at, test) => {' + HUMANIZE_REACH_JS + """
  const miss = test(e, at);
  return miss && at && hosts.length && holds(e, reach([at.x, at.y])) ? null : miss;
}"""
# Playwright presses the first piece of a line that `DOM.getContentQuads` of Chrome names: the
# checkbox of `<label><input type="checkbox"> I accept the <a>terms</a></label>`. The middle of the
# whole label is a link there. `<a><img></a>` is as high as a line of text, not as its picture.
HUMANIZE_PIECE_JS = '(e, region, test) => {' + HUMANIZE_REACH_JS + """
  const isLine = node => (
    node instanceof HTMLElement
    && ['inline', 'contents'].includes(getComputedStyle(node).display)
    && !node.matches('audio, canvas, embed, iframe, img, object, video')
  );
  const listParts = node => {
    const words = node.matches('slot') ? node.assignedNodes() : [];
    return words.length ? words : [...(node.shadowRoot ?? node).childNodes];
  };
  const isSeen = ({left, top, right, bottom}) => (
    right > left && bottom > top && (right - left) * (bottom - top) > 0.99
  );
  const cut = (box, edge) => ({
    left: Math.max(box.left, edge.left),
    top: Math.max(box.top, edge.top),
    right: Math.min(box.right, edge.right),
    bottom: Math.min(box.bottom, edge.bottom),
  });
  // Chrome counts `::before` as the first child, a script gets no rectangle of it. A press on it
  // hits the node itself, also when a float or a negative margin puts it before the line.
  const listDrawn = (node, boxes) => {
    const [line] = node.getClientRects();
    const {content, display, width, height} = getComputedStyle(node, '::before');
    const isDrawn = display === 'inline'
      ? !['none', 'normal', '""'].includes(content)
      : parseFloat(width) * parseFloat(height) > 0.99;
    if (!line || !isDrawn) return [];
    const isRightToLeft = getComputedStyle(node).direction === 'rtl';
    const beside = boxes.filter(box => isSeen(cut(box, line)));
    const start = isRightToLeft
      ? Math.max(line.left, ...beside.map(({right}) => right))
      : Math.min(line.right, ...beside.map(({left}) => left));
    const middle = (line.top + line.bottom) / 2;
    const corner = {left: start - 1, top: middle - 1, right: start + 1, bottom: middle + 1};
    if (!isSeen(cut(corner, region))) return [];
    const places = Array.from({length: 20}, (_, number) => 4 * number + 2)
      .map(step => (isRightToLeft ? start + step : start - step))
      .filter(x => reach([x, middle]) === node);
    const x = places[places.length >> 1];
    const drawn = {left: x - 2, top: line.top, right: x + 2, bottom: line.bottom, isDrawn: true};
    return places.length ? [drawn] : [];
  };
  const listBoxes = node => {
    if (node instanceof Text) {
      const range = new Range();
      range.selectNodeContents(node);
      return [...range.getClientRects()];
    }
    if (!(node instanceof Element)) return [];
    const parts = isLine(node) ? listParts(node) : [];
    if (!parts.length) return [...node.getClientRects()];
    const boxes = parts.flatMap(listBoxes);
    return [...listDrawn(node, boxes), ...boxes];
  };
  if (!isLine(e)) return null;
  const findMiddle = ({left, top, right, bottom}) => [(left + right) / 2, (top + bottom) / 2];
  const isReached = box => {
    const [x, y] = findMiddle(box);
    return !test(e, {x, y, pressing: false});
  };
  // A page can show a part of a frame only, the frame itself does not know which.
  const shown = window === window.top
    ? {left: 0, top: 0, right: innerWidth, bottom: innerHeight}
    : region;
  const pieces = listBoxes(e)
    .flatMap(box => (box.isDrawn ? [box] : [cut(box, shown), cut(box, region)]))
    .filter(isSeen);
  const piece = pieces.find(isReached) ?? pieces[0];
  if (!piece) return null;
  const control = findPressed(reach(findMiddle(piece)));
  const isInside = control && control !== e && holds(e, control);
  const box = isInside ? cut(control.getBoundingClientRect(), shown) : {
    left: Math.min(piece.left, region.left),
    top: Math.min(piece.top, region.top),
    right: Math.max(piece.right, region.right),
    bottom: Math.max(piece.bottom, region.bottom),
  };
  return [...findMiddle(piece), box.left, box.top, box.right - box.left, box.bottom - box.top];
}"""
# Playwright presses the middle of an element, and scripts count on what is there: the button that a
# <canvas> draws, the end of a short text in a field, one cell of a row. The cross of a tab and the
# arrows of a number field are a few pixels away from it.
HUMANIZE_AIM_JS = '(e, {points, wideCount, middle}, test) => {' + HUMANIZE_REACH_JS + """
  const isReached = ([x, y]) => !test(e, {x, y, pressing: false});
  if (!isReached(middle)) {
    const wanted = findPressed(e);
    return points.findIndex(point => isReached(point) && findPressed(reach(point)) === wanted);
  }
  const findPart = point => {
    const node = reach(point);
    return node.ownerSVGElement ?? node;
  };
  const part = findPart(middle);
  if (part.matches(`[role=slider], [type=range], [type=date], [type=datetime-local], [type=month],
    [type=time], [type=week]`)) return -1;
  const box = part.getBoundingClientRect();
  const isPlaced = part.matches('audio, canvas, embed, iframe, object, video')
    || (part.matches('svg') && box.width > 60);
  const control = findPressed(part);
  const cell = part.closest('td, th, [role=cell], [role=gridcell]');
  const bare = cell && (!control || holds(control, cell)) ? cell : control;
  const isTyped = part.isContentEditable || [
    'email', 'number', 'password', 'search', 'tel', 'text', 'textarea', 'url',
  ].includes(part.type);
  const findCaret = ([x, y]) => page.caretPositionFromPoint(x, y, {shadowRoots});
  const isSameCaret = point => {
    const [one, other] = [findCaret(middle), findCaret(point)];
    return one?.offsetNode === other?.offsetNode && one?.offset === other?.offset;
  };
  const {paddingLeft, paddingRight} = getComputedStyle(part);
  const isPastButtons = ([x]) => (
    x > box.left + parseFloat(paddingLeft) + 20 && x < box.right - parseFloat(paddingRight) - 20
  );
  const hasButtons = part.matches('[type=number], [type=search], [list]');
  return points.findIndex((point, index) => (
    (!isPlaced || index >= wideCount)
    && isReached(point)
    && [part, bare].includes(findPart(point))
    && (!isTyped || isSameCaret(point))
    && (!hasButtons || isPastButtons(point))
  ));
}"""
# `li:hover > ul` closes the list of a menu as soon as the mouse is over another line of it, and a
# panel of a site closes on `mouseleave`. React draws some lists at the end of the <body>, away from
# their button.
HUMANIZE_WAY_JS = '(e, {ways, place, isHover}) => {' + HUMANIZE_REACH_JS + """
  const start = reach(place);
  if (!start) return 0;
  const isWide = node => {
    if (!(node instanceof Element)) return node === page;
    const {width, height} = node.getBoundingClientRect();
    return node === page.body || 2 * width * height > innerWidth * innerHeight;
  };
  let menu = start;
  while (!holds(menu, e)) menu = holder(menu);
  let parts = [menu];
  if (isWide(menu)) {
    if (!isHover) return 0;
    let list = e;
    while (!isWide(holder(list))) list = holder(list);
    parts = [list, findPressed(start)];
  }
  const isOpen = point => {
    const node = reach(point);
    return node === start || parts.some(part => part && holds(part, node));
  };
  return ways.findIndex(way => way.every(isOpen));
}"""
# The same for `mouse.move(x, y)`: the element is the one that Chrome draws at the point.
HUMANIZE_POINT_WAY_JS = f"""arg => {{
  const e = document.elementFromPoint(...arg.ways[0].at(-1));
  return e ? ({HUMANIZE_WAY_JS})(e, arg) : 0;
}}"""
# A mouse that crosses the menu of a site on its way opens a panel over the element it goes to.
HUMANIZE_LEAVE_JS = '(e, {place}) => {' + HUMANIZE_REACH_JS + """
  const cover = reach(place);
  const box = e.getBoundingClientRect();
  const over = reach([box.x + box.width / 2, box.y + box.height / 2]);
  if (!cover || !over || holds(e, over) || holds(cover, e)) return null;
  let panel = cover;
  while (!holds(holder(panel), e)) panel = holder(panel);
  if (!holds(panel, over)) return null;
  const measure = ([x, y]) => Math.hypot(x - place[0], y - place[1]);
  const free = [];
  for (let x = 10; x < innerWidth; x += 20) {
    for (let y = 10; y < innerHeight; y += 20) {
      const node = reach([x, y]);
      if (node && !holds(panel, node) && !findPressed(node)) free.push([x, y]);
    }
  }
  return free.sort((one, other) => measure(one) - measure(other))[0] ?? null;
}"""
# Trap: `scroll_into_view_if_needed()` waits for two drawn frames, and Chrome draws none for a frame
# of another site that is out of the window.
HUMANIZE_NEAREST_JS = (
    'e => e.scrollIntoView({block: "nearest", inline: "nearest", behavior: "instant"})'
)
# Trap: a scroll plan of myuri keeps clicks 20 px away from the top and the bottom of the window and
# 10 px from its sides. A link of 14 px at the top of a page has no place left for a click, and the
# wheel does not move a button of a `position: fixed` or `sticky` bar away from the edge.
# On a screen with a scale of 125 % a window is 683.2 px high and its `innerHeight` is 683: a button
# at the bottom edge ends a part of a pixel below it.
# The plan has no place for a click in an element under 6 px, such as a line of a chart, and calls
# the box of `display: contents` invisible: Chrome draws only what is inside it.
# It takes the whole height of a fixed bar away, also from the cross of a dialog that stands over
# this bar.
HUMANIZE_EDGE_JS = '(e, arg, measure) => {' + HUMANIZE_REACH_JS + """
  let box = arg.part ?? e.getBoundingClientRect();
  if (getComputedStyle(e).display === 'contents') {
    const inside = document.createRange();
    inside.selectNodeContents(e);
    box = [...inside.getClientRects()].find(({width, height}) => width && height);
  }
  if (!box?.width || !box.height) return null;
  const spareX = Math.max(0, 6 - box.width) / 2;
  const spareY = Math.max(0, 6 - box.height) / 2;
  const part = {
    x: box.x - spareX,
    y: box.y - spareY,
    width: box.width + 2 * spareX,
    height: box.height + 2 * spareY,
  };
  const plan = measure(e, {...arg, part});
  if (!plan) return null;
  const findUncovered = () => {
    const view = {x: 0, y: 0, width: innerWidth, height: innerHeight};
    const edges = [part, view, arg.page ?? view, arg.clip ?? view];
    const x = Math.max(...edges.map(edge => edge.x));
    const y = Math.max(...edges.map(edge => edge.y));
    const width = Math.min(...edges.map(edge => edge.x + edge.width)) - x;
    const height = Math.min(...edges.map(edge => edge.y + edge.height)) - y;
    const places = [[0.5, 0.5], [0.2, 0.5], [0.8, 0.5], [0.5, 0.2], [0.5, 0.8]];
    const isUncovered = Math.min(width, height) >= 6 && places.every(
      ([across, down]) => holds(e, reach([x + across * width, y + down * height]))
    );
    return isUncovered ? {x, y, width, height} : null;
  };
  let {region, inView} = measure(e, {...arg, part, pad: 0, edge: 0});
  if (!region) {
    region = findUncovered();
    inView = Boolean(region);
  }
  if (region) {
    const right = Math.min(region.x + region.width, box.x + box.width);
    const bottom = Math.min(region.y + region.height, box.y + box.height);
    region.x = Math.max(region.x, box.x);
    region.y = Math.max(region.y, box.y);
    region.width = right - region.x;
    region.height = bottom - region.y;
  }
  const hiddenHeight = region ? box.height - region.height : box.height;
  const isShown = inView || (hiddenHeight > 0 && hiddenHeight < 1);
  const isPinned = node => ['fixed', 'sticky'].includes(getComputedStyle(node).position);
  let bar = e;
  while (bar && !(bar instanceof Element && isPinned(bar))) {
    bar = bar.assignedSlot || bar.parentNode || bar.host;
  }
  return {
    ...plan, region, box: {x: box.x, y: box.y, width: box.width, height: box.height},
    deltaY: bar && isShown ? 0 : plan.deltaY,
  };
}"""
# Moves and turns of the wheel sent before waiting for their answers. Chrome answers a `wheel` with
# the next frame: events that wait for it come every 16.7 ms sharp, those of a person do not.
HUMANIZE_MAX_PENDING_EVENTS = 64
# macOS gives the place of a mouse in parts of a pixel: `clientX` 0.70703125 is 181 of 256.
MAC_MOUSE_PLACES = 256.0
# One notch of a mouse is a `wheel` of 100 px in Chrome on Windows and of 120 px on Linux. macOS
# counts lines of 4.000244140625 px, more of them for a fast roll: 16 px are the slowest of myuri.
WHEEL_SETTINGS_BY_OS: dict[str, dict[str, float]] = {
    'windows': {'px_per_notch': 100},
    'linux': {'px_per_notch': 120},
    'macos': {'px_per_line': 16.0009765625},
}

# Source of the spreads between people, those of a logarithm: SapiMouse (120 people with a mouse),
# CMU (51 people, one password 400 times each) and Dhakal (2018, 168,960 people, own texts). Nobody
# gets slower than 0.85: a site and a script have timeouts.
HAND_TRAITS: dict[str, HandTrait] = {
    'move_speed': HandTrait(spread=0.2, low=0.85, high=1.5, drift=0.06),
    'path_bend': HandTrait(
        median=1.15,
        spread=0.25,
        low=0.7,
        high=1.6,
        drift=0.06,
    ),
    'overshoot': HandTrait(spread=0.4, low=0.4, high=2.0, drift=0.1),
    'press_rest': HandTrait(spread=0.5, low=0.5, high=2.5, drift=0.2),
    'press_hold': HandTrait(
        median=0.86,
        spread=0.25,
        low=0.5,
        high=1.25,
        drift=0.06,
    ),
    'scroll_speed': HandTrait(spread=0.2, low=0.8, high=1.5, drift=0.06),
    'typing_speed': HandTrait(spread=0.25, low=0.85, high=1.6, drift=0.06),
    'key_hold': HandTrait(spread=0.25, low=0.6, high=1.7, drift=0.06),
    'pause': HandTrait(spread=0.25, low=0.65, high=1.5, drift=0.06),
}
# Source: CMU, a person holds some keys longer than others and takes longer between some of them,
# the same ones every week.
OWN_KEY_SPREAD = 0.16
OWN_PAIR_SPREAD = 0.3
# Source: SapiMouse, 19 to 28 % of the moves of people go past their end. Half of the overshoots of
# myuri do, the others stop short of it.
OVERSHOOT_SHARE = 0.35
# A list of hints of a site closes 150 ms after the `blur` that the press gives its field.
MAX_PRESS_MS = 130.0
# Source: Burns and Ritter (2016), 45 people at their work, for the way between the mouse and the
# keyboard, SapiMouse and Balabit for the rest after a press.
MOUSE_TO_KEYS: HandPause = HandPause(
    median_ms=280.0,
    spread=0.5,
    low_ms=80.0,
    high_ms=900.0,
)
KEYS_TO_MOUSE: HandPause = HandPause(
    median_ms=120.0,
    spread=0.6,
    low_ms=30.0,
    high_ms=600.0,
)
# Source: CMU, 160 ms from the last letter of a password to Enter, 20 to 100 from letter to letter.
TEXT_TO_KEY: HandPause = HandPause(
    median_ms=160.0,
    spread=0.5,
    low_ms=50.0,
    high_ms=600.0,
)
KEY_TO_KEY: HandPause = HandPause(
    median_ms=60.0,
    spread=0.5,
    low_ms=15.0,
    high_ms=160.0,
)
PRESS_TO_MOVE: HandPause = HandPause(
    median_ms=80.0,
    spread=0.6,
    low_ms=20.0,
    high_ms=450.0,
)
PRESS_TO_WHEEL: HandPause = HandPause(
    median_ms=250.0,
    spread=0.5,
    low_ms=80.0,
    high_ms=800.0,
)

# The layouts of 'windows' are those of Linux too.
KEYBOARD_LAYOUTS_PATH: Path = Path(__file__).resolve().parent / 'keyboard_layouts.json'
KEYBOARD_LAYOUT_JS = (
    '() => navigator.keyboard?.getLayoutMap().then(map => Object.fromEntries(map), () => null) '
    '?? null'
)
# Keys of a row in 'keyboard_layouts.json'.
KEYBOARD_CODES: tuple[str, ...] = (
    'Backquote',
    *(f'Digit{digit}' for digit in '1234567890'),
    'Minus',
    'Equal',
    *(f'Key{letter}' for letter in 'QWERTYUIOP'),
    'BracketLeft',
    'BracketRight',
    'Backslash',
    *(f'Key{letter}' for letter in 'ASDFGHJKL'),
    'Semicolon',
    'Quote',
    'IntlBackslash',
    *(f'Key{letter}' for letter in 'ZXCVBNM'),
    'Comma',
    'Period',
    'Slash',
    'IntlRo',
)
KEYCODE_BY_CODE: dict[str, int] = {
    **{f'Key{letter}': ord(letter) for letter in ascii_uppercase},
    **{f'Digit{digit}': ord(digit) for digit in digits},
    'Space': 32,
    'Semicolon': 186,
    'Equal': 187,
    'Comma': 188,
    'Minus': 189,
    'Period': 190,
    'Slash': 191,
    'Backquote': 192,
    'IntlRo': 193,
    'BracketLeft': 219,
    'Backslash': 220,
    'BracketRight': 221,
    'Quote': 222,
    'IntlBackslash': 226,
}
# Chrome on macOS takes the key code of a character: 'ü' of the key '[' has 219, its '.' has 190.
MAC_KEYCODE_BY_CHAR: dict[str, int] = {
    char: keycode
    for chars, keycode in (
        *((letter + letter.lower(), ord(letter)) for letter in ascii_uppercase),
        (';:', 186),
        ('=+', 187),
        (',<', 188),
        ('-_', 189),
        ('.>', 190),
        ('/?', 191),
        ('`~', 192),
        ('[{', 219),
        ('\\|', 220),
        (']}', 221),
        ('\'"', 222),
    )
    for char in chars
}
# Chrome on macOS has this key code for the keys of a composition: '´' and then 'e'.
COMPOSITION_KEYCODE = 229
KEYBOARD_BY_LANGUAGE: dict[str, str] = {
    'bs': 'hr',
    'de-LI': 'de-CH',
    'en': 'en-US',
    'en-IE': 'en-GB',
    'fi': 'sv',
    'nn': 'nb',
    'no': 'nb',
    'sl': 'hr',
    **{
        f'es-{country}': 'es-419'
        for country in (
            'AR', 'BO', 'CL', 'CO', 'CR', 'CU', 'DO', 'EC', 'GT', 'HN', 'MX', 'NI', 'PA', 'PE',
            'PR', 'PY', 'SV', 'US', 'UY', 'VE',
        )
    },
}
KEY_SHIFT = 1
# 'Option' on macOS.
KEY_ALTGR = 2
KEY_LEVELS = range(4)
# Dead or not and the level: people type 'ê' in France with '^' and 'e', in Poland 'ą' with AltGr.
TYPING_ORDER: tuple[tuple[bool, int], ...] = (
    (False, 0),
    (False, KEY_SHIFT),
    (True, 0),
    (False, KEY_ALTGR),
    (True, KEY_SHIFT),
    (True, KEY_ALTGR),
    (False, KEY_SHIFT | KEY_ALTGR),
    (True, KEY_SHIFT | KEY_ALTGR),
)
# 'modifiers' of the key events of the devtools protocol.
ALT_MODIFIER = 1
CONTROL_MODIFIER = 2
META_MODIFIER = 4
SHIFT_MODIFIER = 8
MODIFIER_BY_KEY: dict[str, int] = {
    'ControlOrMeta': (
        META_MODIFIER
        if sys.platform == 'darwin'
        else CONTROL_MODIFIER
    ),
    **{
        f'{key}{side}': modifier
        for key, modifier in (
            ('Alt', ALT_MODIFIER),
            ('Control', CONTROL_MODIFIER),
            ('Meta', META_MODIFIER),
            ('Shift', SHIFT_MODIFIER),
        )
        for side in ('', 'Left', 'Right')
    },
}
# Chrome on a Mac edits by the commands of a key event, patchright knows them by the US keys.
MAC_COMMANDS_BY_SHORTCUT: dict[tuple[int, str], list[str]] = {
    (META_MODIFIER, 'a'): ['selectAll'],
    (META_MODIFIER, 'z'): ['undo'],
    (META_MODIFIER | SHIFT_MODIFIER, 'z'): ['redo'],
}
SHIFT_KEY: ModifierKey = ModifierKey(key='Shift', code='ShiftLeft', keycode=16, location=1)
ALT_KEY: ModifierKey = ModifierKey(key='Alt', code='AltLeft', keycode=18, location=1)
# Windows presses Ctrl by itself with AltGr, and Chrome has neither in the events of a character.
ALTGR_KEYS_BY_OS: dict[str, tuple[ModifierKey, ...]] = {
    'windows': (
        ModifierKey(
            key='Control',
            code='ControlLeft',
            keycode=17,
            location=1,
            down_modifiers=CONTROL_MODIFIER,
            up_modifiers=ALT_MODIFIER,
        ),
        ModifierKey(
            key='AltGraph',
            code='AltRight',
            keycode=18,
            location=2,
            down_modifiers=CONTROL_MODIFIER | ALT_MODIFIER,
        ),
    ),
    'linux': (ModifierKey(key='AltGraph', code='AltRight', keycode=225, location=2),),
    'macos': (ALT_KEY,),
}
# One insertion for a flag, a letter with its marks or an emoji like '1', U+FE0F and U+20E3.
INSERTED_SIGN_PATTERN = re.compile(
    r'.(?:[\u0300-\u036f\ufe0f\u20e3\U0001f3fb-\U0001f3ff\U000e0020-\U000e007f]|\u200d.?)*'
    r'|[\U0001f1e6-\U0001f1ff]{2}',
)

# Identity for an HTTP client: curl_cffi target and the navigator values of the headers.
HTTP_IDENTITY_IMPERSONATE = 'chrome'
# A secure context for the Client Hints, fulfilled in the browser without a request.
HTTP_IDENTITY_PAGE_URL = 'https://identity.invalid/'
HTTP_IDENTITY_MISSING_HINT = 'The HTTP session needs curl_cffi: pip install "antidetect[http]"'
HTTP_IDENTITY_JS = (
    '() => { const data = navigator.userAgentData; return { userAgent: navigator.userAgent, '
    'brands: data ? data.brands : [], mobile: data ? data.mobile : false, '
    'platform: data ? data.platform : "", languages: [...navigator.languages] }; }'
)

# Chrome of a check opens this page and never requests it: the answer comes through CDP.
CHECK_PAGE_URL = 'https://check.invalid/'
# No proxy answers on this port: the copy of a check and its extensions reach no network.
CHECK_PROXY = Proxy(scheme='http', host='127.0.0.1', port=9)
CHECK_PAGE_JS = """async (hasProxy) => {
  const read = async () => {
    const graphics = new OffscreenCanvas(1, 1).getContext('webgl');
    const names = graphics?.getExtension('WEBGL_debug_renderer_info');
    const hints = await navigator.userAgentData?.getHighEntropyValues(['platformVersion']);
    return {
      user_agent: navigator.userAgent ?? null,
      platform_version: hints?.platformVersion ?? null,
      gpu_renderer: names ? graphics.getParameter(names.UNMASKED_RENDERER_WEBGL) : null,
      hardware_concurrency: navigator.hardwareConcurrency ?? null,
      device_memory: navigator.deviceMemory ?? null,
      timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
      languages: [...(navigator.languages ?? [])],
    };
  };
  const source = new Blob(
    [`(${read})().then((values) => postMessage(values))`],
    {type: 'text/javascript'},
  );
  const worker = new Worker(URL.createObjectURL(source));
  const workerValues = await new Promise((resolve, reject) => {
    worker.onmessage = (event) => resolve(event.data);
    worker.onerror = (event) => reject(new Error(event.message));
  });
  const hosts = new Set();
  if (hasProxy) {
    const connection = new RTCPeerConnection({iceServers: [{urls: 'stun:127.0.0.1:9'}]});
    await new Promise(async (resolve) => {
      setTimeout(resolve, 2500);
      connection.onicecandidate = (event) => {
        if (event.candidate) {
          hosts.add(event.candidate.address);
          // Behind a proxy without UDP abs waits 40 s for the STUN server.
          setTimeout(resolve, 300);
        } else {
          resolve();
        }
      };
      connection.createDataChannel('check');
      await connection.setLocalDescription();
    });
    connection.close();
  }
  return {
    page: await read(),
    worker: workerValues,
    screen_width: screen.width,
    screen_height: screen.height,
    webrtc_hosts: [...hosts],
  };
}"""
CHECKED_KEYS: tuple[str, ...] = (
    'gpu_renderer',
    'hardware_concurrency',
    'device_memory',
    'platform_version',
)
PAGE_VALUE_TITLE_BY_NAME: dict[str, str] = {
    'user_agent': 'User-Agent',
    'platform_version': 'version of the system',
    'gpu_renderer': 'graphics',
    'hardware_concurrency': 'cores',
    'device_memory': 'memory',
    'timezone': 'time zone',
    'languages': 'languages',
}
FINDING_TITLE_BY_CODE: dict[FindingCode, str] = {
    FindingCode.NO_PROXY: 'No proxy',
    FindingCode.PROXY_FAILED: 'The proxy does not answer',
    FindingCode.WEBRTC_LEAK: 'WebRTC does not follow the proxy',
    FindingCode.EXTENSION_PROXY: 'An extension can switch the proxy off',
    FindingCode.EXTENSION_WEBRTC: 'An extension can let WebRTC past the proxy',
    FindingCode.TIMEZONE_DIFFERS: 'The time zone is not the one of the proxy',
    FindingCode.KEY_REFUSED: 'ABS did not take a fingerprint key',
    FindingCode.PAGE_DIFFERS: 'A page and its worker see different values',
    FindingCode.COUNTRY_CHANGED: 'The exit IP moved to another country',
    FindingCode.SAME_DEVICE: '{neighbours} the same device on the same IP',
    FindingCode.REAL_DEVICE: 'Sites see your real {computer}',
    FindingCode.DATA_CENTER_IP: 'The exit IP is from a data center',
}
FINDING_TEXT_BY_CODE: dict[FindingCode, str] = {
    FindingCode.NO_PROXY: 'Sites see your own IP and location.',
    FindingCode.PROXY_FAILED: '{error}.',
    FindingCode.WEBRTC_LEAK: '{reason}',
    FindingCode.EXTENSION_PROXY: 'Sites see your real IP then: {names}.',
    FindingCode.EXTENSION_WEBRTC: 'Sites see your real IP then: {names}.',
    FindingCode.TIMEZONE_DIFFERS: 'A page sees {page_timezone}, the exit IP is in {geo_timezone}.',
    FindingCode.KEY_REFUSED: '{values}.',
    FindingCode.PAGE_DIFFERS: 'Not the same: {values}.{cause}',
    FindingCode.COUNTRY_CHANGED: (
        '{new_place} now, {old_place} before. Sites can ask to log in again.'
    ),
    FindingCode.SAME_DEVICE: 'Sites can take them for one visitor.{cause}',
    FindingCode.REAL_DEVICE: '{neighbours} it too, sites can link them.{cause}',
    FindingCode.DATA_CENTER_IP: (
        'It belongs to {network}. Sites block such an IP or ask for a captcha more often than '
        'with a residential or mobile proxy.'
    ),
}
WEBRTC_REAL_TEXT = 'Sites can see your real IP.'
WEBRTC_OTHER_IP_TEXT = 'A page sees {shown_ips}, the exit IP is {exit_ip}.'
FINDING_ADVICE_BY_FIX: dict[FindingFix, str] = {
    FindingFix.PROXY: 'Pick a proxy that fits this profile.',
    FindingFix.WEBRTC: 'Let WebRTC go only through the proxy.',
    FindingFix.EXTENSIONS: 'Turn the unpacked extensions of the profile off.',
    FindingFix.TIMEZONE: 'Let the time zone follow the proxy.',
    FindingFix.KEYS: 'Repair or delete the key in the fingerprint keys of the profile.',
    FindingFix.FINGERPRINT: 'A new fingerprint gives it a device of its own.',
    FindingFix.BROWSER: 'On ABS it shows a device of its own.',
}
USED_PROFILE_TEXT_BY_CODE: dict[FindingCode, str] = {
    FindingCode.SAME_DEVICE: (
        'Change the one that matters less: a new device can bring a login check.'
    ),
    FindingCode.REAL_DEVICE: (
        'If this account works, leave it: a new device can bring a login check.'
    ),
}
NO_DEVICE_LEFT_TEXT = (
    'This computer has no other device left to show: give each profile its own proxy.'
)

BROWSER_SHORT_TITLE_BY_KIND: dict[BrowserKind, str] = {
    BrowserKind.ABS: 'ABS',
    BrowserKind.CHROME: 'Chrome',
    BrowserKind.CHROMIUM: 'Chromium',
}
PLATFORM_TITLE_BY_NAME: dict[FingerprintPlatform, str] = {
    FingerprintPlatform.WINDOWS: 'Windows',
    FingerprintPlatform.MACOS: 'macOS',
    FingerprintPlatform.LINUX: 'Linux',
}
# Sites see at once that abs claims another OS here. On Windows a macOS profile has no WebGPU and
# the audio sums of Windows, a Linux one has Segoe UI and no Liberation Sans. On Linux a macOS
# profile has DejaVu Sans and no Menlo.
VISIBLE_PLATFORMS_BY_SYSTEM: dict[str, frozenset[FingerprintPlatform]] = {
    'win32': frozenset({FingerprintPlatform.MACOS, FingerprintPlatform.LINUX}),
    'linux': frozenset({FingerprintPlatform.MACOS}),
}
VISIBLE_PLATFORM_WARNING = (
    'Sites can tell that this profile does not run on {title}: give it the system of this computer'
)

# Lean profiles: tabs of one site share one renderer (-18 % memory with two tabs per site), and
# a new profile skips the In-App Payments app (-112 MB idle), which sites cannot reach. Pages see
# neither. --disable-default-apps goes only to the first start, as it decides what gets installed.
LEAN_ARGS: tuple[str, ...] = ('--process-per-site',)
LEAN_FIRST_START_ARGS: tuple[str, ...] = ('--disable-default-apps',)

# Switches patchright adds for test runs: a user's Chrome has none of them, and without field
# trials and background networking Chrome sends no X-Client-Data and keeps stale components.
REMOVED_DEFAULT_ARGS: tuple[str, ...] = (
    '--disable-extensions',
    '--disable-field-trial-config',
    '--disable-background-networking',
    '--disable-background-timer-throttling',
    '--disable-backgrounding-occluded-windows',
    '--disable-renderer-backgrounding',
    '--force-color-profile=srgb',
    '--disable-hang-monitor',
    '--disable-prompt-on-repost',
    '--export-tagged-pdf',
    '--hide-scrollbars',
    '--mute-audio',
    '--blink-settings=primaryHoverType=2,availableHoverTypes=2,primaryPointerType=4,availablePointerTypes=4',
)

# From this version on Chrome without a window takes a display with a work area, an older one stops
# at --screen-info={1920x1080 workAreaBottom=48}.
SCREEN_INFO_VERSION: tuple[int, ...] = (136,)
SCREEN_INFO_ARG = (
    '--screen-info={{{width}x{height} devicePixelRatio={scale} workAreaTop={top} '
    'workAreaBottom={bottom}}}'
)
# Chrome on Linux needs no --headless to run without a display, and without it says Chrome, not
# HeadlessChrome. With --no-startup-window it goes on after its last tab, as with --headless, and
# the driver opens the first tab. --headless adds --disable-gpu by itself. window.print() waits
# until a person closes the preview. The driver drops its own
# '--blink-settings=primaryHoverType=2,...' by the whole text, so the order here is another one.
WINDOWLESS_LINUX_ARGS: tuple[str, ...] = (
    '--ozone-platform=headless',
    '--no-startup-window',
    '--disable-gpu',
    '--disable-print-preview',
    '--blink-settings=primaryPointerType=4,availablePointerTypes=4,primaryHoverType=2,'
    'availableHoverTypes=2',
)
# Chrome with --user-agent has empty hints: {"architecture": "", "fullVersionList": []}. The driver
# sends the hints of this variable, see antidetect/driver.py.
CLIENT_HINTS_ENV = 'ANTIDETECT_CLIENT_HINTS'
CLIENT_HINTS_PATH: Path = Path.home() / HOME_DATA_DIR / 'client-hints.json'
# The driver makes Chrome save files as '83f0f264-e224-4d2b-…' in a temporary folder and deletes
# them when the browser closes. With this variable it leaves them alone, see antidetect/driver.py.
NATIVE_DOWNLOADS_ENV = 'ANTIDETECT_NATIVE_DOWNLOADS'
# Chrome has navigator.userAgentData only in secure pages, 'about:blank' is not one.
CLIENT_HINTS_URL = 'chrome://version/'
CLIENT_HINTS_SCRIPT = """async () => ({
    user_agent: navigator.userAgent,
    hints: await navigator.userAgentData.getHighEntropyValues([
        'architecture', 'bitness', 'formFactors', 'fullVersionList', 'model', 'platformVersion',
        'uaFullVersion', 'wow64',
    ]),
})"""
# The browser that is asked for its hints sends nothing: Chrome calls Google at its start.
CLIENT_HINTS_ARGS: tuple[str, ...] = (
    '--no-proxy-server',
    '--host-resolver-rules=MAP * ~NOTFOUND',
    WINDOWS_ADMIN_ARG,
)
PC_DISPLAYS_BY_SYSTEM: dict[str, tuple[DisplayShare, ...]] = {
    system: tuple(
        DisplayShare(*share)
        for share in RAW_DEVICE_AXES[platform]['displays'][form]
        if share[2] == 1.0
    )
    for system, platform, form in (
        ('win32', 'windows', 'desktop_main'),
        ('linux', 'linux', 'desktop'),
    )
}

# How far from the corner of the work area Chrome opens its first window: screenX is 10 on Windows
# and Linux, 22 on a Mac.
WINDOW_OFFSET = 10
MAC_WINDOW_OFFSET = 22
WINDOWS_FRAME_WIDTH = 8
WINDOW_SIZES: tuple[tuple[int, int], ...] = (
    (1280, 720),
    (1280, 800),
    (1366, 768),
    (1440, 900),
    (1536, 864),
    (1600, 900),
    (1680, 1050),
    (1920, 1080),
)

IGNORED_TAB_PREFIXES: tuple[str, ...] = (
    'about:',
    'chrome:',
    # The address of a tab whose page did not load is chrome-error://chromewebdata/.
    'chrome-error:',
    'chrome-extension:',
    'devtools:',
    'edge:',
)

CONTAINER_MARK_PATHS: tuple[Path, ...] = (
    Path('/.dockerenv'),
    Path('/run/.containerenv'),
)
# '127.0.0.1' inside a container is the container. Docker Desktop has this name for the computer,
# on Linux 'docker run --add-host=host.docker.internal:host-gateway' adds it.
CONTAINER_COMPUTER_HOST = 'host.docker.internal'
URL_PREFIXES_WITHOUT_HOST: tuple[str, ...] = (
    'about:',
    'data:',
    'blob:',
    'view-source:',
)

LOCAL_HOSTS: frozenset[str] = frozenset({
    '127.0.0.1',
    'localhost',
    '::1',
})
# No public site has these endings.
LOCAL_HOST_ENDINGS: tuple[str, ...] = (
    '.home.arpa',
    '.internal',
    '.lan',
    '.local',
    '.localhost',
)
TOKEN_COOKIE = 'antidetect_token'
OPEN_HOST_HINT: str = (
    '--host {host} opens the app to the whole network: add --token <token> '
    'or set ANTIDETECT_TOKEN'
)

SOCKS_VERSION = 5
SOCKS_REPLY_SUCCEEDED = 0
SOCKS_REPLY_FAILURE = 1
SOCKS_REPLY_COMMAND_NOT_SUPPORTED = 7
SOCKS_COMMAND_CONNECT = 1
SOCKS_COMMAND_UDP_ASSOCIATE = 3
SOCKS_METHOD_NO_AUTH = 0
SOCKS_METHOD_PASSWORD = 2
SOCKS_METHOD_REFUSED = 0xFF
SOCKS_ADDRESS_IPV4 = 1
SOCKS_ADDRESS_DOMAIN = 3
SOCKS_ADDRESS_IPV6 = 4
HTTPS_PORT = 443
TLS_HANDSHAKE = 22
# A record of TLS begins with b'\x14', b'\x15', b'\x16' or b'\x17'.
TLS_RECORD_TYPES: frozenset[int] = frozenset({20, 21, 22, 23})
# ProxyEmpire gives a tunnel to another home when the first one has not opened it for 2 seconds. A
# part of them goes for the way to the gateway.
REROUTE_S_BY_HOST: dict[str, float] = {
    '*.proxyempire.io': 1.7,
}
# Chrome from 160 on refuses a proxy on the ports that it refuses to sites, 'http://1.2.3.4:10080':
# net::ERR_PROXY_CONNECTION_FAILED before the first connection.
PROXY_PORTS_REFUSED_BY_CHROME: frozenset[int] = frozenset({
    0, 1, 7, 9, 11, 13, 15, 17, 19, 20, 21, 22, 23, 25, 37, 42, 43, 53, 69, 77,
    79, 87, 95, 101, 102, 103, 104, 109, 110, 111, 113, 115, 117, 119, 123, 135,
    137, 139, 143, 161, 179, 389, 427, 465, 512, 513, 514, 515, 526, 530, 531,
    532, 540, 548, 554, 556, 563, 587, 601, 636, 989, 990, 993, 995, 1719, 1720,
    1723, 2049, 3659, 4045, 5060, 5061, 6000, 6566, 6665, 6666, 6667, 6668,
    6669, 6697, 10080,
})

LEGACY_MODULE_PREFIXES: tuple[str, ...] = (
    'profile_manager',
    'browserforge',
)
LEGACY_SAFE_GLOBALS: frozenset[tuple[str, str]] = frozenset({
    ('builtins', 'bytearray'),
    ('builtins', 'dict'),
    ('builtins', 'frozenset'),
    ('builtins', 'list'),
    ('builtins', 'object'),
    ('builtins', 'set'),
    ('builtins', 'tuple'),
    ('collections', 'OrderedDict'),
    ('copyreg', '_reconstructor'),
    ('datetime', 'date'),
    ('datetime', 'datetime'),
    ('datetime', 'timedelta'),
    ('datetime', 'timezone'),
})
CLONED_PROFILE_FIELDS: frozenset[str] = frozenset({
    'browser',
    'cdp',
    'extension_names',
    'extensions',
    'extensions_left_out',
    'fingerprint_platform',
    'geolocation',
    'language',
    'lean',
    'notes',
    'proxy_id',
    'replaces_session',
    'start_urls',
    'sticky_session',
    'tags',
    'timezone',
    'webrtc',
    'window_height',
    'window_width',
})
# Notes keep logins of one account, a proxy and its session belong to one profile.
TEMPLATE_PROFILE_FIELDS: frozenset[str] = CLONED_PROFILE_FIELDS - {
    'notes',
    'proxy_id',
    'replaces_session',
    'sticky_session',
}
# 'https://bob:pass@shop.example/' and the parameters of 'https://shop.example/?lang=de&token=ab12'.
ADDRESS_LOGIN_PATTERN = r'(?<=://)[^/?#@]*@'
ADDRESS_SECRET_PATTERN = (
    r'(?i)(?<=[?&#;])[^?&#;=]*'
    r'(?:token|secret|passw|session|sessid|signature|jwt|credential|api[_-]?key|access[_-]?key|'
    r'auth(?!or)|(?<![a-z_-])(?:key|pass|pwd|sid|sig|otp)(?![a-z_-]))'
    r'[^?&#;=]*=[^&#;]*&?'
)
LEGACY_TAG = '1.x'
PROFILE_COLORS: dict[ProfileColor, str] = {
    ProfileColor.TEAL: '#1d8a8a',
    ProfileColor.ORANGE: '#e07b39',
    ProfileColor.VIOLET: '#7a62d2',
    ProfileColor.GREEN: '#4c9a52',
    ProfileColor.PINK: '#d2608f',
    ProfileColor.BLUE: '#3f7fd4',
    ProfileColor.YELLOW: '#c79a22',
    ProfileColor.RED: '#cc5148',
    ProfileColor.BROWN: '#8c6a4f',
    ProfileColor.GRAY: '#76828e',
}
GIVEN_PROFILE_FIELDS: frozenset[str] = frozenset({
    'color',
    'extensions',
    'geolocation',
    'lean',
    'notes',
    'start_urls',
    'sticky_session',
    'tags',
    'webrtc',
})
# A null of the API in these takes the value of the exit IP again.
EMPTIED_PROFILE_FIELDS: frozenset[str] = frozenset({'timezone', 'language'})
# Chrome reads these fields of a profile only at its start.
RESTART_FIELDS: tuple[str, ...] = (
    'browser',
    'proxy_id',
    'seed',
    'fingerprint_platform',
    'device',
    'fingerprint_config',
    'window_width',
    'window_height',
    'language',
    'timezone',
    'geolocation',
    'webrtc',
    'extensions',
    'extension_names',
    'extensions_left_out',
    'cdp',
    'lean',
)
PROXY_FORMATS_HINT = (
    'Write socks5://user:pass@host:port, http://host:port, host:port:user:pass, '
    'user:pass@host:port, or the proxy_id of a saved one.'
)
PROXY_FORMATS_TEXT = f'This is not a proxy. {PROXY_FORMATS_HINT}'
ONLY_ABS_FINGERPRINT_TEXT = (
    'Only ABS has a fingerprint of its own, {profile} runs on {browser}: change its browser to ABS'
)
OWN_DEVICE_HINT = (
    'All profiles on {browser} show this computer, so sites can link them. For new profiles with '
    'a device of their own run: antidetect abs install'
)
# The API and a table show a link without its key: 'vless://***@203.0.113.7:443'.
HIDDEN_KEY_TEXT = 'The key of this link is hidden behind ***: paste the whole link'
HIDDEN_PASSWORD_TEXT = (
    'The password of this proxy is hidden behind ***: send its proxy_id or the whole address.'
)

WEBRTC_PROXY_ONLY_POLICY = 'disable_non_proxied_udp'
# Chrome logs in with NTLM by itself when a page sends any login to a server that asks for it, and
# tells the name of the computer there. It is one name for all profiles: 'Anns-MacBook-Pro'.
LOGIN_SCHEMES = 'basic,digest'
# Chrome keeps the WebRTC policy in 'Default/Preferences': in a guest window and in a second profile
# of Chrome a site gets the real IP. These keys of 'Local State' take both out of the menu.
OTHER_PROFILES_OFF: dict[str, bool] = {
    'browser_guest_enabled': False,
    'add_person_enabled': False,
}
PATCHRIGHT_FEATURES_START = 'disabledFeatures = ['
PATCHRIGHT_FEATURES_END = '].filter((feature) => feature && feature !== "MediaRouter")'

# A content script in its world: send() queues until Python gives the world its binding and calls
# the flush, see antidetect/content.py. Placeholders: binding, flush (JSON strings), script.
CONTENT_SOURCE_TEMPLATE = """(() => {{
  const queue = [];
  const deliver = data => {{
    const binding = globalThis[{binding}];
    if (typeof binding !== 'function') return false;
    try {{ binding(data); }} catch {{}}
    return true;
  }};
  const send = value => {{
    // JSON.stringify gives undefined for a function or a symbol: that goes as null.
    const data = JSON.stringify(value) ?? 'null';
    if (queue.length || !deliver(data)) queue.push(data);
  }};
  Object.defineProperty(globalThis, {flush}, {{
    value: () => {{ while (queue.length && deliver(queue[0])) queue.shift(); }},
    configurable: true,
  }});
  (send => {{
{script}
  }})(send);
}})();"""

# antidetect.wait_for_function: the defaults of Playwright for the timeout, a poll every 100 ms,
# every 16 ms for polling='raf', as often as a screen of 60 Hz paints.
PAGE_WORLD_TIMEOUT_MS = 30_000
PAGE_WORLD_POLLING_MS = 100
PAGE_WORLD_FRAME_MS = 16
# The condition of antidetect.wait_for_function in the isolated world, with the truth of JavaScript:
# an expression gives its value, a function is called with arg, as page.wait_for_function does.
PAGE_WORLD_WAIT_SCRIPT = r"""async ([source, arg]) => {
  const text = /^(async)?\s*function(\s|\()/.test(source.trim()) ? `(${source})` : source;
  let value = await (0, eval)(text);
  if (typeof value === 'function') value = await value(arg);
  return value ? [true, value] : [false, null];
}"""
# Errors of evaluate during a navigation: the condition is polled again in the new document.
PAGE_WORLD_RETRIED_ERRORS = (
    'Execution context was destroyed',
    'Cannot find context with specified id',
)

# antidetect/cdp_filter.py: the isolated world that a CDP client gets as the world of the page.
# Chrome does not tell a page the names of isolated worlds.
CDP_PAGE_WORLD = 'page'
# Chrome makes isolated worlds only in targets with a DOM: a worker has one context.
CDP_DOCUMENT_TARGET_TYPES: frozenset[str] = frozenset({
    'background_page',
    'iframe',
    'other',
    'page',
    'webview',
})
# Answered with an empty result and not sent. Clients send most of them on their own: Playwright
# reports the light colour scheme to a page on a dark system, Puppeteer sets a page of 800x600.
CDP_ANSWERED_METHODS: frozenset[str] = frozenset({
    'Emulation.clearDeviceMetricsOverride',
    'Emulation.setAutomationOverride',
    'Emulation.setDeviceMetricsOverride',
    'Emulation.setEmulatedMedia',
    'Emulation.setFocusEmulationEnabled',
    'Emulation.setScrollbarsHidden',
    'Emulation.setTouchEmulationEnabled',
    'Network.setCacheDisabled',
    'Page.setFontFamilies',
    'Runtime.setAsyncCallStackDepth',
    'Runtime.setCustomObjectFormatterEnabled',
})
# Debugger.enable stops at every `debugger` of a page, the scripts of addScriptToEvaluateOnLoad run
# in the world of the page, the Target methods open a way past the filter. abs tells the passwords
# that a person saves to whoever sends Browser.setSavedPasswordEvents.
CDP_REFUSED_METHODS: frozenset[str] = frozenset({
    'Browser.setSavedPasswordEvents',
    'Debugger.enable',
    'Page.addScriptToEvaluateOnLoad',
    'Target.exposeDevToolsProtocol',
    'Target.sendMessageToTarget',
})
# 'ReferenceError: dataLayer is not defined' of a script that wants a variable of the page.
CDP_MISSING_NAME_PATTERN = (
    r'^(ReferenceError: .+ is not defined|TypeError: .+ is not a function|'
    r'TypeError: Cannot read properties of undefined .+)$'
)
CDP_MISSING_NAME_HINT = (
    '(scripts of this connection do not see the JavaScript variables of the page: '
    'add ?raw=true to the CDP address when they need them)'
)
# Chrome runs these commands in the world of the page when they name no context.
CDP_CONTEXT_PARAMETER_BY_METHOD: dict[str, str] = {
    'DOM.resolveNode': 'executionContextId',
    'Runtime.callFunctionOn': 'executionContextId',
    'Runtime.compileScript': 'executionContextId',
    'Runtime.evaluate': 'contextId',
    'Runtime.globalLexicalScopeNames': 'executionContextId',
    'Runtime.runScript': 'executionContextId',
}
# Browser.grantPermissions denies all other permissions: a page then reads 'denied' for
# clipboard-write and accelerometer, which Chrome grants to every site. Browser.setPermission
# changes one permission and takes the names of the web.
CDP_DESCRIPTOR_BY_PERMISSION: dict[str, dict[str, str | bool]] = {
    'audioCapture': {'name': 'microphone'},
    'backgroundSync': {'name': 'background-sync'},
    'clipboardReadWrite': {'name': 'clipboard-read'},
    'clipboardSanitizedWrite': {'name': 'clipboard-write'},
    'durableStorage': {'name': 'persistent-storage'},
    'geolocation': {'name': 'geolocation'},
    'idleDetection': {'name': 'idle-detection'},
    'keyboardLock': {'name': 'keyboard-lock'},
    'localFonts': {'name': 'local-fonts'},
    'localNetwork': {'name': 'local-network'},
    'localNetworkAccess': {'name': 'local-network-access'},
    'loopbackNetwork': {'name': 'loopback-network'},
    'midi': {'name': 'midi'},
    'midiSysex': {'name': 'midi', 'sysex': True},
    'notifications': {'name': 'notifications'},
    'paymentHandler': {'name': 'payment-handler'},
    'pointerLock': {'name': 'pointer-lock'},
    'sensors': {'name': 'accelerometer'},
    'storageAccess': {'name': 'storage-access'},
    'videoCapture': {'name': 'camera'},
    'wakeLockScreen': {'name': 'screen-wake-lock'},
    'windowManagement': {'name': 'window-management'},
}
# Playwright runs this part of its script before a screenshot: it sets caret-color in the style of
# each input, and a MutationObserver of the page sees it.
CDP_HIDE_CARET = 'if (hideCaret)'
CDP_NO_SCREENSHOT_TEXT = 'Unable to capture screenshot'
# Playwright stops a click that something has covered at the last moment, and a trial click. Chrome
# sends no `mousedown` after a stopped `pointerdown`: the page heard `click` without a press.
STOPPED_PRESS = 'event.preventDefault();\n        event.stopPropagation();'
STOPPED_PRESS_IN_ORDER = (
    'event.stopPropagation();\n'
    '        if (event.type !== "pointerdown") event.preventDefault();'
)
# Playwright sends these events into the document around its actions, and a page hears the events of
# every world: document.addEventListener('__playwright_mark_target__', event => event.target).
CDP_CLIENT_EVENTS: tuple[str, ...] = (
    '__playwright_global_listeners_check__',
    '__playwright_mark_target__',
    '__playwright_reset_targets__',
    '__playwright_snapshotter_global_listeners_check__',
    '__playwright_unmark_target__',
)
# Without Runtime.enable Chrome adds a binding to a new document some ms after the first scripts of
# the client. This one keeps their calls until then: Playwright 1.52 and older look for the binding
# only once, Puppeteer keeps its callbacks on it, Patchright puts its own function under its name.
# V8 drops a call made inside the setter, so the calls go out in a microtask.
CDP_EARLY_BINDING_SCRIPT = """name => {
  const payloads = [];
  let binding;
  const early = payload => binding ? binding(payload) : payloads.push(payload);
  let current = early;
  Object.defineProperty(globalThis, name, {
    configurable: true,
    enumerable: true,
    get: () => current,
    set: value => {
      if (!String(value).includes('[native code]')) {
        current = value;
        return;
      }
      binding = value;
      queueMicrotask(() => payloads.splice(0).forEach(payload => binding(payload)));
    },
  });
}"""
CDP_SERVICE_WORKER_FILTER: dict[str, str | bool] = {'type': 'service_worker', 'exclude': True}
# What Chrome attaches to without a filter.
CDP_DEFAULT_TARGET_FILTER: tuple[dict[str, str | bool], ...] = (
    {'type': 'browser', 'exclude': True},
    {'type': 'tab', 'exclude': True},
    {},
)
CDP_RESTORED_LIFECYCLE: tuple[str, ...] = ('DOMContentLoaded', 'load')
CDP_INPUT_METHODS: frozenset[str] = frozenset({
    'Input.dispatchDragEvent',
    'Input.dispatchKeyEvent',
    'Input.dispatchMouseEvent',
    'Input.dispatchTouchEvent',
    'Input.emulateTouchFromMouseEvent',
    'Input.imeSetComposition',
    'Input.insertText',
    'Input.synthesizePinchGesture',
    'Input.synthesizeScrollGesture',
    'Input.synthesizeTapGesture',
})
CDP_MOUSE_FORCE = 0.5
CDP_MOUSE_FORCE_TYPES: frozenset[str] = frozenset({
    'mouseMoved',
    'mousePressed',
    'mouseReleased',
})
CDP_TARGET_LIMIT_S = 0.5
CDP_PAINT_LIMIT_S = 3.0
CDP_CONTENT_LIMIT_S = 0.5
CDP_CONTENT_LIMIT_EVENTS: frozenset[str] = frozenset({'firstPaint', 'load'})

# Each ends with its 'cat', and that one with the app. GNOME falls asleep without a look at the
# locks of systemd, and other desktops do not know the ones of GNOME.
AWAKE_COMMANDS_BY_PLATFORM: dict[str, tuple[tuple[str, ...], ...]] = {
    'darwin': (('/usr/bin/caffeinate', '-i', '/bin/cat'),),
    'linux': (
        (
            'systemd-inhibit',
            '--what=idle',
            '--who=AntidetectBrowserSolution',
            '--why=A task or a warm-up works',
            'cat',
        ),
        (
            'gnome-session-inhibit',
            '--inhibit',
            'suspend',
            '--reason',
            'A task or a warm-up works',
            'cat',
        ),
    ),
}
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001

# A person needs a second or more to read a dialog and answer it, a client of CDP 10 ms.
DIALOG_ANSWER_MIN_S = 1.0
DIALOG_ANSWER_MAX_S = 3.0
# In place of a profile_id: the values typed for profiles that the start creates.
NEW_PROFILE_ID = 'new'
