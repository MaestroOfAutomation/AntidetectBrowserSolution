import errno
import re
from pathlib import Path

from antidetect.ai.structures import (
    AfterRun,
    ResultFormat,
    RunStatus,
    TalkKind,
    ValueKind,
    Verdict,
)
from antidetect.constants import (
    EXTENSION_PROXY_PERMISSION,
    EXTENSION_WEBRTC_PERMISSION,
    NEW_PROFILE_ID,
    PLATFORM_TITLE_BY_NAME,
    SCREEN_KEYS,
)
from antidetect.gui.structures import (
    BrowserRepairKind,
    NumberRow,
    PagePlace,
    ScreenMode,
    ScreenSize,
    ScriptExample,
    ShelfEntry,
    StartRisk,
    SummaryNote,
    TaskExample,
)
from antidetect.moving.structures import SourceKind
from antidetect.structures import (
    BrowserKind,
    CookieFormat,
    ExitFailure,
    FamilyKind,
    FindingCode,
    FindingFix,
    FingerprintPlatform,
    GuiTheme,
    HistoryChangeCode,
    HistoryEventKind,
    StartPageKind,
    WebRtcPolicy,
)

REPOSITORY_URL = 'https://github.com/MaestroOfAutomation/AntidetectBrowserSolution'
GUIDE_URL = f'{REPOSITORY_URL}#readme'
API_GUIDE_URL = f'{REPOSITORY_URL}/blob/main/docs/api.md'
AI_TASKS_GUIDE_URL = f'{REPOSITORY_URL}/blob/main/docs/library.md#ai-tasks'
EXAMPLES_URL = f'{REPOSITORY_URL}/tree/main/examples'
RELEASES_URL = f'{REPOSITORY_URL}/releases'
# The API of GitHub answers 60 questions an hour from one IP, and the download of ABS needs them.
CHANGELOG_URL = (
    'https://raw.githubusercontent.com/MaestroOfAutomation/AntidetectBrowserSolution/main/'
    'CHANGELOG.md'
)
CHANGELOG_PAGE_URL = f'{REPOSITORY_URL}/blob/main/CHANGELOG.md'
CHANGELOG_FILE = 'changelog.md'
CHANGELOG_HEADING_PATTERN = r'(#{1,6})\s+(.*[^\s#])'
# '[5.3.0] - 2026-12-25' and 'v5.3.0 (2026-12-25)', not '6.0.0rc1'.
CHANGELOG_VERSION_PATTERN = r'\[?v?(\d+(?:\.\d+)+)(?![\w.-])'
CHANGELOG_DATE_PATTERN = r'\d{4}-\d{2}-\d{2}'
CHANGELOG_BULLET_PATTERN = r'[-*+]\s+(.+)'
CHANGELOG_LINK_PATTERN = r'\[[^\]]+\]:\s'
CHANGELOG_FENCE_PATTERN = r'```|~~~'
# '`code`', '**bold with `code`**', '*italic*', '[title](address)' and '![picture](address)'.
# Trap: with '+' in place of '++' a line of '[a]([a]([a](' takes minutes, and the app stands still.
CHANGELOG_INLINE_PATTERN: re.Pattern[str] = re.compile(
    r'(?<!`)(?P<ticks>`++)(?P<code>.+?)(?<!`)(?P=ticks)(?!`)'
    r'|\*\*(?P<bold>(?:`[^`]*+`|[^`*]|\*(?!\*))++)\*\*'
    r'|(?<![\w*])\*(?!\s)(?P<italic>[^*]++)(?<!\s)\*(?![\w*])'
    r'|!?\[(?P<title>(?:`[^`]*+`|[^`\[\]])*+)\]'
    r'\((?P<address>(?:[^\s()]|\([^\s()]*+\))++)(?:\s[^()]*+)?+\)',
)
# 'A phrase. Another one', '**A phrase.** Another one', not '"Leave site?" stays open'.
CHANGELOG_SENTENCE_PATTERN: re.Pattern[str] = re.compile(
    r'[.!?](?:\*\*)?(?=\s)|[.!?]["”)](?:\*\*)?(?=\s+[^\sa-z])',
)
CHANGELOG_LOOK_BY_TITLE: dict[str, str] = {
    'Added': 'ok',
    'Changed': 'accent',
    'Removed': 'bad',
    'Security': 'bad',
    'Deprecated': 'warn',
    'Limits': 'warn',
}
CHANGELOG_TITLE = 'What is new'
CHANGELOG_BUTTON_TITLE = f'{CHANGELOG_TITLE}…'
COMMUNITY_URL = 'https://t.me/maestroofautomation'
HELP_LINKS: tuple[tuple[str, str], ...] = (
    ('Guide', GUIDE_URL),
    ('Telegram group', COMMUNITY_URL),
    ('Source code', REPOSITORY_URL),
)
LIGHT_ACCENT_COLOR = '#0f5c7a'
LIGHT_OK_COLOR = '#197a35'
LIGHT_BAD_COLOR = '#b42318'
LIGHT_WARN_COLOR = '#8a5a00'
DARK_SURFACE_COLOR = '#22292d'
DARK_PAGE_COLOR = '#171b1d'
DARK_SIDE_COLOR = '#101314'
CHROME_DOWNLOAD_URL = 'https://www.google.com/chrome/'
NO_ROW_FOUND_TEXT_BY_NOUN: dict[str, str] = {
    'profile': 'No profile matches "{search}".',
    'proxy': 'No proxy matches "{search}".',
    'results': 'No result matches "{search}".',
}
NO_ROW_FILTERED_TEXT_BY_NOUN: dict[str, str] = {
    'profile': 'No profile matches these filters.',
    'proxy': 'No proxy matches these filters.',
    'results': 'No result matches these filters.',
}
REFRESH_INTERVAL_S = 0.5
AI_PROVIDER_TITLES: dict[str, str] = {
    'venice': 'Venice',
    'openrouter': 'OpenRouter',
    'local': 'This computer',
    'other': 'Other',
}
TYPED_TASK_FIELDS: frozenset[str] = frozenset({
    'name',
    'prompt',
    'text_by_name_by_profile',
})
TASK_PLACEHOLDER = (
    'What to do, in your words. For example: open tennis.example and book a court on the first '
    'evening of this week when one is free after 18:00. Use {name} and {email}. Write down the day,'
    ' the time and the number of the booking.'
)
FIRST_TASK_TEXT = (
    'It opens the pages, fills in the forms and writes down what it finds, in one profile or in '
    'many at once.'
)
FIRST_TASK_PLACEHOLDER = (
    'In your words. For example: open tennis.example and book a court on the first evening of '
    'this week when one is free after 18:00. Write down the day, the time and the number of the '
    'booking.'
)
FIRST_RUN_STEPS: tuple[tuple[str, str], ...] = (
    ('0:09', 'Typed “round steel watch”'),
    ('0:17', 'Sorted them by price'),
    ('0:31', 'Wrote down 749 €'),
)
FIRST_RUN_HINT = 'You watch it live, answer its questions and can take the mouse at any time'
NEED_AI_TEXT = (
    'A key from OpenRouter or Venice, or a model on this computer. A run often costs less than a '
    'cent.'
)
OWN_AGENT_TEXT = 'Have Claude Code, Codex or Cursor? It can do this too, no key needed.'
TASK_EXAMPLES: tuple[TaskExample, ...] = (
    TaskExample(
        title='Read a page',
        prompt='Open example.com. Write down its heading and the address that its link opens.',
        kind_by_name={},
        text_by_name={},
    ),
    TaskExample(
        title='Compare prices',
        prompt=(
            'Find {product} in these shops: first-shop.example, second-shop.example and '
            'third-shop.example. Write down the price and the delivery time in each shop and '
            'which one is the cheapest.'
        ),
        kind_by_name={},
        text_by_name={'product': 'a new iPhone 17, 256 GB'},
    ),
    TaskExample(
        title='Create an account',
        prompt=(
            'Open shop.example and create an account with {email} and {password}. Make up the '
            'name, accept the terms, refuse the newsletter. When the site sends a code to the '
            'email, ask me for it. Write down the name of the account.'
        ),
        kind_by_name={'password': ValueKind.PASSWORD},
        text_by_name={},
    ),
    TaskExample(
        title='Fill in a form',
        prompt=(
            'Open shop.example/contact and send the form there with {name}, {email} and '
            '{question}. Write down the number of the request.'
        ),
        kind_by_name={},
        text_by_name={
            'name': 'Ann Berg',
            'email': 'ann@mail.example',
            'question': 'When will size 43 be in stock again?',
        },
    ),
    TaskExample(
        title='Check logins',
        prompt=(
            'Open shop.example and look if this profile is still logged in. If it is, write down '
            'the name of the account. If the site asks for a login, do not log in: the task has '
            'failed.'
        ),
        kind_by_name={},
        text_by_name={},
        needs_own_profiles=True,
    ),
)
# '.example' is reserved for documents, no site has it: 'Open shop.example and find …'.
MADE_UP_SITE_PATTERN = r'(?<![@\w.-])(?:[\w-]+\.)+example\b'
MADE_UP_SITE_TEXT = '{site} is made up: write the address of a real site.'
TASK_NOTES_TEXT = 'It reads these notes before each run of the task and adds to them after it.'
TASK_VALUES_HINT = (
    'Write in {braces} what changes from run to run and what the AI has to write down'
)
# In Japanese and Chinese input Enter also ends the choice of a word: 'isComposing' is true then.
SEND_KEY_HANDLER = """(event) => {
  if (event.shiftKey || event.isComposing) return;
  event.preventDefault();
  emit();
}"""
MADE_UP_HINT = (
    'Your task, values and notes do not say this, the AI has typed it by itself. Check that it '
    'fits you.'
)
SEND_HINT = 'Enter sends, Shift+Enter starts a new line'
CARD_WARNING = (
    'Not safe yet: the number can be typed wrong or reach the AI. Pay by hand.'
)
BRAND_NAME = 'ABS'
BRAND_MARK = (
    '<svg viewBox="0 0 64 64" aria-hidden="true"><path class="brand-plate" d="M14 0H50A14 14 0 0 1 '
    '64 14V50A14 14 0 0 1 50 64H14A14 14 0 0 1 0 50V14A14 14 0 0 1 14 0Z"/><path '
    'class="brand-letter" fill-rule="evenodd" d="M22 13.5H53V53.5H44V50.5C41.4 52.5 37.6 53.5 33 '
    '53.5H22A12 12 0 0 1 10 41.5V25.5A12 12 0 0 1 22 13.5ZM22 22.0A3 3 0 0 0 19 25.0V42.0A3 3 0 0'
    ' 0 22 45.0H44V22.0Z"/></svg>'
)
PLACE_TITLES: dict[str, str] = {'own': 'profiles|Mine', NEW_PROFILE_ID: 'profiles|New ones'}
NEW_PROFILES_HINT = 'Every start creates new ones, each does the task once. They stay after it'
OWN_PROFILES_HINT = 'Each does the task once, with its own cookies and proxy'
VALUE_KIND_TITLES: dict[str, str] = {
    ValueKind.OWN.value: 'I type it',
    ValueKind.LIST.value: 'From a list',
    ValueKind.MADE.value: 'AI makes it',
    ValueKind.PASSWORD.value: 'Random password',
    ValueKind.NUMBER.value: '5sim number',
    ValueKind.CODE.value: '5sim code',
    ValueKind.TWO_FACTOR.value: '2FA code',
    ValueKind.LOGIN.value: 'From Logins',
    ValueKind.FOUND.value: 'The AI finds it',
}
# A file name has no '/': no list of a person is called so.
NEW_LIST_KEY = '/new'
SHOWN_NEXT_LINE_COUNT = 3
SHOWN_RUN_COUNT = 100
CELLS_HINT = 'Paste cells from Excel or Google Sheets into any cell, or'
ONE_RUN_CELLS_HINT = 'Several runs? Paste rows of a spreadsheet into a field, or'
NO_RUN_CELLS_HINT = 'A file with a column “profile” chooses the profiles and fills the values:'
CELLS_FILE_SIZE_LIMIT = 5_000_000
CELLS_FILE_ERROR = 'Save the sheet as a CSV file, or copy its cells and paste them here.'
# A cell that is copied alone ends with a line break too: 'Berlin\r\n'.
PASTED_LINES_HANDLER = """(event) => {
  const text = event.clipboardData.getData('text/plain');
  if (text.includes('\\t')) event.preventDefault();
  else if (!text.trim().includes('\\n')) return;
  emit(text);
}"""
EMPTY_CELL_HANDLER = """() => {
  const cell = getElement(TABLE_ID).$el.querySelector('input:placeholder-shown');
  cell?.focus({preventScroll: true});
  cell?.scrollIntoView({block: 'center', behavior: 'smooth'});
}"""
LIST_PART_TITLES: dict[int, str] = {
    0: 'Whole line',
    1: 'Part 1',
    2: 'Part 2',
    3: 'Part 3',
    4: 'Part 4',
}
AUTOMATION_TAB_TITLES: dict[str, str] = {
    'tasks': 'Tasks',
    'results': 'Results',
    'lists': 'Lists',
    'experience': 'Experience',
}
AFTER_RUN_TITLES: dict[str, str] = {
    AfterRun.KEEP_UNSUCCESSFUL.value: 'Close it after a success',
    AfterRun.CLOSE.value: 'Always close it',
    AfterRun.KEEP.value: 'Leave it open',
}
WINDOW_TEXT_BY_AFTER_RUN: dict[AfterRun, str] = {
    AfterRun.KEEP_UNSUCCESSFUL: 'With a window, closes it after a success.',
    AfterRun.CLOSE: 'With a window, always closes it.',
    AfterRun.KEEP: 'With a window, leaves it open.',
}
AFTER_RUN_HINT = 'A window that was open before the run, or has a tab of yours, stays open.'
AT_ONCE_HINT = 'For all tasks together. A run that waits for you gives its place to the next one.'
PLAN_TITLES: dict[str, str] = {
    'minutes': 'Every N minutes',
    'hours': 'Every N hours',
    'daily': 'Every day',
    'days': 'On chosen days',
}
WEEK_DAYS_BY_PLAN: dict[str, tuple[int, ...]] = {
    'minutes': (0, 1, 2, 3, 4, 5, 6),
    'hours': (0, 1, 2, 3, 4, 5, 6),
    'daily': (0, 1, 2, 3, 4, 5, 6),
    'days': (0, 1, 2, 3, 4),
}
INTERVAL_MIN_BY_PLAN: dict[str, int] = {'minutes': 30, 'hours': 2 * 60}
# '9', '18:30', '18.30', '1830', '9 pm', '6:30 p.m.'
CLOCK_TIME_PATTERN: re.Pattern[str] = re.compile(
    r'(?P<hour>\d{1,2})(?:[:.]?(?P<minute>\d{2}))?\s*(?:(?P<half>[ap])\.?m\.?)?',
    re.IGNORECASE,
)
PLAN_TIMES_PROBLEM = 'Write 09:00 or 09:00, 18:30'
PLAN_HOURS_PROBLEM = 'Write 09:00–21:00 or leave it empty'
WHOLE_DAY_TEXT = '00:00–23:59'
WEEK_DAY_TITLES: tuple[str, ...] = ('Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun')
NEAR_DAY_TITLE_BY_SHIFT: dict[int, str] = {
    -1: 'yesterday',
    0: 'today',
    1: 'tomorrow',
}
# A step ends with advice for the model: 'ok, the site asks for a file here: give it with upload on
# the same thing'.
MODEL_ADVICE_STARTS: tuple[str, ...] = (
    ', a second one could send it twice. Wait',
    '. When the task asks for a second one, ',
    ': give it with upload ',
    '. Type plain words. ',
    ': write its name, ',
    ', this code is made up. Type ',
    '. When several fields in a row are for this text, ',
    '. Go on if the page has taken the text, ',
    '. Go on if that is right, ',
    '. Look at them and type ',
    '. Click it first if it opens a field',
    '. Click it, a list or a calendar can open',
    '. Click it, then press ',
    ', but an old error can stay until you leave the field: ',
    ', give all words of one: ',
    ', look at what it shows now',
    ': upload with the number of the button ',
    ', but to look for words use find: ',
    ': try other or fewer words',
    ': find it once more ',
    ', but no pause brings the message: ',
    '. Write {',
    ', the person has not given it. ',
    ': scroll to it first',
    ': ask the person for ',
    ': go back to the field for the phone ',
    ': type {',
    ': press the button of the site that sends it again ',
)
TALK_TITLE_BY_KIND: dict[TalkKind, str] = {
    TalkKind.VALUES: 'Make up the values',
    TalkKind.NAMES: 'Name the results',
    TalkKind.STEP: 'What to do on the page',
    TalkKind.PHOTO: 'What a photo shows',
    TalkKind.VERDICT: 'Check the result',
    TalkKind.NOTES: 'Write down the experience',
}
CURRENCY_SIGNS = '$€£¥₽₴₺₫₩₹'
# '1 104 €', 'R$ 1,099.50', 'CHF 5', '4.90 kg': the order 'A-102', a phone or a date is no amount.
AMOUNT_PATTERN = (
    r'(?P<sign>[-−]?)'
    rf'(?P<before>[A-Z]{{0,3}}[{CURRENCY_SIGNS}]|[A-Z]{{3}}\s)?\s?'
    r'(?P<whole>[1-9]\d{0,2}(?:[\s.,’\']\d{3})+|0|[1-9]\d*)'
    r'(?:[.,](?P<part>\d+))?'
    rf'\s?(?P<after>[^\W\d_]{{1,5}}\.?|[%‰°{CURRENCY_SIGNS}]\D{{0,4}})?'
)
VERDICT_TITLES: dict[str, str] = {
    Verdict.SUCCESS.value: 'Success',
    Verdict.FAILED.value: 'Failed',
    Verdict.UNCLEAR.value: 'Unclear',
}
VERDICT_MARK_TITLES: dict[str, str] = {
    Verdict.SUCCESS.value: 'Mark as success',
    Verdict.FAILED.value: 'Mark as failed',
    Verdict.UNCLEAR.value: 'Mark as unclear',
}
VERDICT_LOOK_BY_VALUE: dict[str, str] = {
    Verdict.SUCCESS.value: 'ok',
    Verdict.FAILED.value: 'bad',
    Verdict.UNCLEAR.value: 'warn',
}
LIST_TEXT = (
    'A list is a text file with one value per line, for example emails. A run takes the top line '
    'out, so no value is used twice.'
)
LIST_FILE_HINT = 'A .txt file in this folder is a list too, other programs can add lines to it.'
LIST_PLACEHOLDER = (
    'One per line. A line can have parts: ann@mail.example:password, then {email} takes part 1 '
    'and {mail password} part 2.'
)
SHOWN_LINE_COUNT = 200
RULES_PLACEHOLDER = 'For example: never accept newsletters. Choose the cheapest delivery.'
RULES_HINT = 'The AI follows them in every task.'
EXPERIENCE_TEXT = (
    'After a run the AI writes down how a site works, and every next task there starts with it. '
    'Correct it when it is wrong.'
)
AI_SOURCES_HINT = (
    'Connect as many as you like, each task chooses its own. The AI gets the text and the '
    'screenshots of the pages, from the IP of this computer and not through the proxy of a profile.'
)
RUN_TITLE_BY_STATUS: dict[RunStatus, str] = {
    RunStatus.WAITING: 'Waiting',
    RunStatus.RUNNING: 'Working',
    RunStatus.ASKING: 'Needs you',
    RunStatus.DONE: 'Checking',
    RunStatus.FAILED: 'Failed',
    RunStatus.STOPPED: 'Stopped',
}
RUN_LOOK_BY_STATUS: dict[RunStatus, str] = {
    RunStatus.WAITING: 'muted',
    RunStatus.RUNNING: 'muted',
    RunStatus.ASKING: 'warn',
    RunStatus.DONE: 'muted',
    RunStatus.FAILED: 'bad',
    RunStatus.STOPPED: 'muted',
}
OPENING_RUN_TITLE = 'Opening the browser'
DELETE_RUN_TEXT = 'Its result and screenshots go too. The task and the profile stay.'
DELETE_BIG_RUN_TEXT = (
    'Its result and screenshots go too, {size} on the disk. The task and the profile stay.'
)
DELETE_RUNS_TEXT = 'Their results and screenshots go too. The tasks and the profiles stay.'
DELETE_BIG_RUNS_TEXT = (
    'Their results and screenshots go too, {size} on the disk. The tasks and the profiles stay.'
)
SECRET_DOTS = '••••••••'
TRIAL_HINT = 'Starts the first run alone, the others wait until you have seen how it goes'
TRIAL_FAILED_TEXT = (
    'The first run did not succeed. Change the task with “Edit task”, or start the others as it is.'
)
MAYBE_SENT_TEXT = (
    'It may have sent the form already, then this would send it twice. Look at its last page first.'
)
SAME_NUMBER_HINT = (
    'It is paid, and no other one is rented. When a site sends a new code, the AI asks you for it.'
)
TRY_KEEPS_TEXT = 'The values that you type yourself change in the task too.'
TRY_ALL_TEXT = 'Each one works in its profile with the values that it had.'
TASK_FILTER_TITLES: dict[str, str] = {
    'all': 'tasks|All',
    'asking': 'Needs you',
    'working': 'Working',
    'failed': 'With failures',
    'planned': 'On a schedule',
}
RUN_RANK_BY_GROUP: dict[str, int] = {
    'asking': 0,
    'working': 1,
    Verdict.FAILED.value: 2,
    'stopped': 3,
    Verdict.UNCLEAR.value: 4,
    Verdict.SUCCESS.value: 5,
    'waiting': 6,
}
RUN_GROUP_TITLES: dict[str, str] = {
    'all': 'runs|All',
    'asking': 'Needs you',
    'working': 'Working',
    'waiting': 'Waiting',
    **VERDICT_TITLES,
    'stopped': 'Stopped',
}
RUN_COUNT_TEXT_BY_GROUP: dict[str, str] = {
    Verdict.SUCCESS.value: '{count} success',
    Verdict.FAILED.value: 'runs|{count} failed',
    Verdict.UNCLEAR.value: '{count} unclear',
    'stopped': '{count} stopped',
}
RUN_WORK_TEXT_BY_GROUP: dict[str, str] = {
    'working': 'runs|{count} work',
    'waiting': 'runs|{count} wait',
}
RUN_GROUP_BY_STATUS: dict[RunStatus, str] = {
    RunStatus.WAITING: 'waiting',
    RunStatus.RUNNING: 'working',
    RunStatus.ASKING: 'asking',
    RunStatus.DONE: 'working',
    RunStatus.FAILED: 'failed',
    RunStatus.STOPPED: 'stopped',
}
AI_KEY_HINT = 'It stays on this computer and goes only to this provider.'
AI_LOCAL_TEXT = 'Ollama or LM Studio with a model that sees pictures. Pages stay on this computer.'
AI_OTHER_TEXT = (
    'Any provider with the chat API of OpenAI. A server in your own network needs no key.'
)
AI_KEY_DROPPED_TEXT = 'The key was for {host}. Add the key of the new address.'
AI_LOCAL_MISSING_TEXT = 'No model server found. Start Ollama or LM Studio, then look again.'
FIVE_SIM_KEY_URL = 'https://5sim.net/settings/security'
NUMBER_LIMIT_ROWS: tuple[NumberRow, ...] = (
    NumberRow(
        title='Pay at most',
        field_name='max_price',
        unit_s=1.0,
        least=0.001,
        most=1000.0,
        prefix='$',
        suffix='',
    ),
    NumberRow(
        title='Send again after',
        field_name='resend_s',
        unit_s=60.0,
        least=0.0,
        most=30.0,
        prefix='',
        suffix='min',
    ),
    NumberRow(
        title='Cancel after',
        field_name='wait_s',
        unit_s=60.0,
        least=0.5,
        most=30.0,
        prefix='',
        suffix='min',
    ),
    NumberRow(
        title='Try numbers',
        field_name='max_numbers',
        unit_s=1.0,
        least=1.0,
        most=20.0,
        prefix='',
        suffix='',
    ),
)
NUMBER_LIMITS_TEXT = (
    'No code after {resend} min: the AI asks the site to send it again. After {wait} min the app '
    'gives the number back, 5sim returns the money, and the AI tries another one, {count} in a '
    'run. More of them, or one above ${price}, only after your yes.'
)
FIVE_SIM_NOTE = 'Numbers of 5sim for sites that send a code'
FIVE_SIM_TEXT = (
    'A phone number and the code that comes to it can be values of a task: write {phone} and '
    '{code} there and choose “5sim number” and “5sim code” for them. The money is yours.'
)
CODE_HINT = 'The code that the site sends to {{{number}}}.'
NUMBER_RUNS_HINT = 'Several profiles: each run asks you before it rents a number.'
PASSWORD_HINT = (
    'Letters, digits and these symbols. A new one for each run, you find it in the results.'
)
# Values that people write for a phone and its code: '{mobile}', '{sms code}', '{телефон}'.
PHONE_NAME_PATTERN = r'phone|mobile|телефон|мобильн'
CODE_NAME_PATTERN = (
    r'(?:(?:sms|phone|mobile|verification|confirmation)[ _-]?)?code|sms|otp|'
    r'код(?:[ _]из[ _]смс)?|смс'
)
# 'shop.com.au', 'shop.co.uk': the name of the site stands before them.
SHARED_DOMAIN_PATTERN = r'ac|co|com|gov|net|org'
BULK_START_CONCURRENCY = 3
LOG_LINES_LIMIT = 500
NATIVE_WINDOW_SIZE: tuple[int, int] = (1280, 860)
FOLDER_OPENER_BY_PLATFORM: dict[str, str] = {
    'darwin': 'open',
}
# '.toml' and a file that begins with a dot have no program of their own on macOS and Windows.
TEXT_OPENER_BY_PLATFORM: dict[str, tuple[str, ...]] = {
    'darwin': ('open', '-t'),
    'win32': ('notepad',),
}
SYSTEM_TITLE_BY_PLATFORM: dict[str, str] = {
    'darwin': 'macOS',
    'win32': 'Windows',
    'linux': 'Linux',
}

IDENTITY_FIELDS: frozenset[str] = frozenset({
    'browser',
    'seed',
    'fingerprint_platform',
    'device',
    'device_table',
    'fingerprint_config',
})
TYPED_PROFILE_FIELDS: frozenset[str] = frozenset({
    'name',
    'notes',
    'start_urls',
    'seed',
    'fingerprint_config',
    'window_width',
    'window_height',
})
STICKY_TEMPLATE_PLACEHOLDER = '{user}-session-{session}'
STICKY_TEMPLATE_HINT = (
    'For a provider that the app does not know. {session} becomes a different id for each profile.'
)
RENEWING_IP_TEXT = 'Taking a new IP…'
NEXT_IP_TEXT = 'New IP {ip} after a restart.'
DATA_CENTER_TEXT = 'data\u00a0center\u00a0IP'
# Some proxy providers close the access of an IP that repeats a wrong login. A failed start of a
# profile saves no kind of failure.
SILENT_FAILURES: frozenset[ExitFailure | None] = frozenset({
    None,
    ExitFailure.DOWN,
    ExitFailure.DEAD,
})
FEW_PROXIES_TEXT = 'The proxies are enough for {own_count} of {count} profiles. The others get:'
USED_LINES_TEXT = '{count} of them have a profile already.'
LEFT_PROXIES_TEXT = '{count} of them go to the Proxies page without a profile.'
FAILED_STARTS_TEXT = '{count} profiles did not start.'
TAGS_CHANGED_TEXT = 'Tags are changed in {count} profiles.'
BROWSER_CHANGED_TEXT = 'The browser is changed in {count} profiles.'
BROWSER_CHANGES_TEXT = (
    'The fingerprint changes too: from the next start sites see another browser and can ask to '
    'confirm the login.'
)
DEAD_PROXY_TEXT = 'The proxy did not answer: pages will not load until it does.'
AI_WORKS_TEXT = 'AI works here'
AI_ASKS_TEXT = 'The AI asks you something'
STOP_RUN_TEXT = (
    'Its run stops with the browser. You can go on with it later on the AI automation page.'
)
STOP_RUNS_TEXT = (
    'Their runs stop with the browsers. You can go on with them later on the AI automation page.'
)
OLD_ABS_TITLE = 'Runs on ABS {old_version}, {new_version} is installed.'
RISK_TITLE_BY_NAME: dict[StartRisk, str] = {
    StartRisk.OWN_IP: '{verb} {subject} without a proxy?',
    StartRisk.COUNTRY: '{verb} {subject} from another country?',
    StartRisk.OLDER_BROWSER: '{verb} {subject} in an older browser?',
}
RISK_TEXT_BY_NAME: dict[StartRisk, str] = {
    StartRisk.OWN_IP: (
        'Sites can ask to log in again. If you did not mean to show your own IP, cancel and pick a '
        'proxy.'
    ),
    StartRisk.COUNTRY: (
        'Sites can ask to log in again. If you did not change the proxy, cancel and check it.'
    ),
    StartRisk.OLDER_BROWSER: (
        'An older browser can delete the cookies and logins of a newer one for good.'
    ),
}
START_ANYWAY_TITLE = 'Start anyway'
REPAIR_TITLE_BY_KIND: dict[BrowserRepairKind, str] = {
    BrowserRepairKind.SWITCH: 'Open in {browser}',
    BrowserRepairKind.DOWNLOAD: 'Download {browser} and open',
    BrowserRepairKind.UPDATE_ABS: 'Update {browser} and open',
    BrowserRepairKind.GET_CHROME: 'Get the newest Chrome',
}
SWITCH_REPAIR_TEXT = '{browser} {version} keeps them. The profile stays in {browser} then.'
REPAIR_TEXT_BY_KIND: dict[BrowserRepairKind, str] = {
    BrowserRepairKind.SWITCH: SWITCH_REPAIR_TEXT,
    BrowserRepairKind.DOWNLOAD: SWITCH_REPAIR_TEXT,
    BrowserRepairKind.UPDATE_ABS: '{browser} {version} is out and keeps them.',
    BrowserRepairKind.GET_CHROME: 'Update Google Chrome, then start the profile again.',
}
NO_REPAIR_TEXT = 'Give the profile the browser that it had, or update this one.'
OWN_IP_PLACE = 'Your own IP and location'
OLD_PROXY_PLACE = 'before|a proxy'
NEVER_OWN_IP_TITLE = 'Never open a profile with my own IP'
NEVER_OWN_IP_HINT = (
    'Profiles without a proxy stay closed, also for scripts, AI tasks and the warm-up. One profile '
    'can be an exception: turn on “Can use my own IP” below its proxy.'
)
ALLOWS_OWN_IP_TITLE = 'Can use my own IP'
WINDOW_NEEDED_TEXT = (
    '{count} not started: sites can notice that their browser has no window. Start them with one.'
)
WINDOWLESS_PROFILES_TEXT = (
    '{names}: sites can notice that their browser has no window. Start them with one.'
)
THROWAWAY_NOTE = 'Vanishes when it closes'
CRASHED_THROWAWAY_NOTE = 'Vanishes within 10 minutes'
ONE_TIME_TEXT = 'It opens now and vanishes with everything in it when you close it.'
ONE_TIME_PROXY_LOST_TEXT = (
    'The proxy of the last time is deleted. Without another one sites see your own IP.'
)
BROWSER_PATH_FIELDS: frozenset[str] = frozenset({'chrome_path', 'abs_path'})
TYPED_SETTINGS_FIELDS: frozenset[str] = BROWSER_PATH_FIELDS | {'start_urls'}
TYPED_PROXY_FIELDS: frozenset[str] = frozenset({
    'url',
    'label',
    'rotate_url',
    'sticky_template',
})
DEVICE_FORM_FIELDS: tuple[str, ...] = (
    'seed',
    'device_table',
    'fingerprint_platform',
    'device',
    'gpu_renderer',
    'hardware_concurrency',
    'device_memory',
    'screen',
    'fingerprint_config',
)
WINDOW_FORM_FIELDS: tuple[str, ...] = ('custom_window', 'window_width', 'window_height')
FORM_FIELDS_BY_PROFILE_FIELD: dict[str, tuple[str, ...]] = {
    'seed': DEVICE_FORM_FIELDS,
    'device_table': DEVICE_FORM_FIELDS,
    'fingerprint_platform': DEVICE_FORM_FIELDS,
    'device': DEVICE_FORM_FIELDS,
    'fingerprint_config': DEVICE_FORM_FIELDS,
    'window_width': WINDOW_FORM_FIELDS,
    'window_height': WINDOW_FORM_FIELDS,
}

LANGUAGES_PATH: Path = Path(__file__).with_name('languages')
COUNTRIES_PATH: Path = LANGUAGES_PATH / 'countries.json'
# The menu of the app window on macOS by the names of its texts in pywebview.
MAC_MENU_TEXT_BY_NAME: dict[str, str] = {
    'cocoa.menu.about': 'About ABS',
    'cocoa.menu.services': 'Services',
    'cocoa.menu.hide': 'Hide ABS',
    'cocoa.menu.hideOthers': 'Hide Others',
    'cocoa.menu.showAll': 'Show All',
    'cocoa.menu.quit': 'Quit ABS',
    'cocoa.menu.view': 'macOS|View',
    'cocoa.menu.fullscreen': 'Enter Full Screen',
    'cocoa.menu.edit': 'macOS|Edit',
    'cocoa.menu.cut': 'Cut',
    'cocoa.menu.copy': 'macOS|Copy',
    'cocoa.menu.paste': 'Paste',
    'cocoa.menu.selectAll': 'Select All',
    'global.saveFile': 'Save file',
}
# pywebview puts the name of the program behind these: 'About Python', also in German.
MAC_MENU_NAME_BY_ACTION: dict[str, str] = {
    'orderFrontStandardAboutPanel:': 'cocoa.menu.about',
    'hide:': 'cocoa.menu.hide',
    'terminate:': 'cocoa.menu.quit',
}
LANGUAGE_TITLE_BY_CODE: dict[str, str] = {
    'en': 'English',
    'de': 'Deutsch',
    'es': 'Español',
    'fr': 'Français',
    'pt-BR': 'Português (Brasil)',
    'tr': 'Türkçe',
    'vi': 'Tiếng Việt',
    'ru': 'Русский',
    'uk': 'Українська',
    'zh-CN': '简体中文',
    'zh-TW': '繁體中文',
    'ja': '日本語',
    'ko': '한국어',
}
# Quasar has 'ko-KR.umd.prod.js' and no 'ko.umd.prod.js'.
QUASAR_LANGUAGE_BY_CODE: dict[str, str] = {'en': 'en-US', 'ko': 'ko-KR'}
TRADITIONAL_CHINESE_TAGS: tuple[str, ...] = ('zh-hant', 'zh-tw', 'zh-hk', 'zh-mo')
# Turkish has a plural, but not after a number: '1 profil', '5 profil'.
LANGUAGES_WITHOUT_PLURAL: frozenset[str] = frozenset({
    'ja', 'ko', 'tr', 'vi', 'zh-CN', 'zh-TW',
})
SLAVIC_LANGUAGES: frozenset[str] = frozenset({'ru', 'uk'})
# '0 profil' and '1 profil', but '2 profils'.
ZERO_IS_ONE_LANGUAGES: frozenset[str] = frozenset({'fr', 'pt-BR'})
# '2,2 GB', the window has '2.2 GB' in all others.
COMMA_LANGUAGES: frozenset[str] = frozenset({'de', 'es', 'fr', 'pt-BR', 'ru', 'tr', 'uk', 'vi'})
WIDE_SENTENCE_ENDS: tuple[str, ...] = ('。', '！', '？')
# 'verb|Open' and 'state|Open' are two keys of one English text: 'Открыть' and 'Открыт'.
TEXT_HINT_MARK = '|'
MESSAGE_HINT = 'message|'
# Values of a message that are words of the program, all others can be names of a person.
SAID_VALUES: frozenset[str] = frozenset({
    'change', 'error', 'lifetime', 'part_title', 'problem', 'reason', 'text', 'values',
})
# Fractions in a message of the core, a version and an IP address have points too.
DECIMAL_VALUES: frozenset[str] = frozenset({'lacking_gb'})
# 'DE Berlin' in a message of the core.
PLACE_VALUES: frozenset[str] = frozenset({'new_place', 'old_place', 'place'})
# '[[Stop {name}]]' in the HTML and the JavaScript of the window, not 'items[[0]]'.
TEMPLATE_TEXT_PATTERN = r'\[\[(?P<text>[^\[\]]*[^\W\d][^\[\]]*)\]\]'
MONTH_TITLES: tuple[str, ...] = (
    'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec',
)
LONG_MONTH_TITLES: tuple[str, ...] = (
    'January', 'February', 'March', 'April', 'long month|May', 'June', 'July', 'August',
    'September', 'October', 'November', 'December',
)
THEME_TITLE_BY_NAME: dict[GuiTheme, str] = {
    GuiTheme.SYSTEM: 'As on this computer',
    GuiTheme.LIGHT: 'Light',
    GuiTheme.DARK: 'Dark',
}
DARK_MODE_BY_THEME: dict[GuiTheme, bool | None] = {
    GuiTheme.SYSTEM: None,
    GuiTheme.LIGHT: False,
    GuiTheme.DARK: True,
}
WINDOWS_THEME_KEY = r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize'
# Trap: Quasar adds 'body--dark' with its scripts, the first frames of a dark page are white.
DARK_START_CSS = (
    f'body:not(.body--light) {{ --bg: {DARK_PAGE_COLOR}; --bg-side: {DARK_SIDE_COLOR}; }}'
)
START_CSS_BY_THEME: dict[GuiTheme, str] = {
    GuiTheme.SYSTEM: f'@media (prefers-color-scheme: dark) {{ {DARK_START_CSS} }}',
    GuiTheme.LIGHT: '',
    GuiTheme.DARK: DARK_START_CSS,
}
BROWSER_TITLE_BY_KIND: dict[BrowserKind, str] = {
    BrowserKind.ABS: 'ABS',
    BrowserKind.CHROME: 'Google Chrome',
    BrowserKind.CHROMIUM: 'Chromium',
}
BROWSER_HINT_BY_KIND: dict[BrowserKind, str] = {
    BrowserKind.ABS: 'Our own Chromium. Each profile can show another device. Recommended.',
    BrowserKind.CHROME: (
        'Your installed Google Chrome. All its profiles show this computer, so sites can link them.'
    ),
    BrowserKind.CHROMIUM: 'For servers. Some sites flag it because it is not Chrome.',
}
ABS_OWN_PC_HINT = (
    'Our own Chromium. Each profile has its own noise on canvas and WebGL. Recommended.'
)
ABS_UNSUPPORTED_HINT = (
    'ABS, the own browser of this app, has no build for {system} yet. New profiles use {browser}.'
)
ABS_UNSUPPORTED_ERROR = (
    'ABS has no build for this computer yet. Pick another browser for the profile.'
)
FINGERPRINT_PLATFORM_TITLE_BY_NAME: dict[str, str] = {
    '': 'This computer',
    **PLATFORM_TITLE_BY_NAME,
}
MIXED_SYSTEMS = 'mix'
MIXED_PLATFORMS: tuple[FingerprintPlatform, ...] = (
    FingerprintPlatform.WINDOWS,
    FingerprintPlatform.MACOS,
    FingerprintPlatform.WINDOWS,
)
NEW_SYSTEM_TITLE_BY_NAME: dict[str, str] = {
    **FINGERPRINT_PLATFORM_TITLE_BY_NAME,
    MIXED_SYSTEMS: 'Windows and macOS',
}
SYSTEM_HINT = 'Some sites can tell the real system from the network connection.'
FINGERPRINT_CONFIG_PLACEHOLDER = '{"fonts": "all", "battery": "0.82,charging"}'
FINGERPRINT_CONFIG_HINT = (
    'Other keys of the ABS identity file, for example voices, fonts, battery. They win over the '
    'proxy and the fingerprint number, null drops a key.'
)
SAME_MAC_HINT = 'Sites can link profiles that show the same model.'
AUTO_MAC_HINT = f'Picked for this profile: a Mac close to yours. {SAME_MAC_HINT}'
SEARCHED_CELLS: tuple[str, ...] = (
    'name',
    'all_tags',
    'place_text',
    'place_note',
)
PLACE_BY_ACTION: dict[str, int] = {
    'answer': 0,
    'give_back': 0,
    'watch': 1,
    'stop': 1,
    'cancel': 1,
    'stopping': 1,
}
MEMORY_LIMIT_NOTE = ', Chrome never shows more'
HOST_MAC_HINT = 'Every profile with this choice shows the same computer, sites can link them.'
OTHER_PC_HINT = (
    'Sites see its graphics card, processor and memory, and the screen of this computer. '
    f'{SAME_MAC_HINT}'
)
NO_OTHER_PC_HINT = (
    'No other PCs to pick: the app does not know the generation of the graphics card of this '
    'computer.'
)
NO_FIT_PC_HINT = (
    'No other PCs to pick: the graphics card of this computer cannot stand in for any that the app '
    'knows.'
)
OTHER_PC_NOTE = 'Pick another PC in Change device.'
OTHER_CHIP_HINT = (
    'The real chip, {chip}, draws canvas and WebGL. A model with a chip of the same generation is '
    'safer.'
)
OTHER_CHIPS_TITLE = 'Other chips, less safe'
DEVICE_OPTION_DISABLE = f'(option) => option.label === "[[{OTHER_CHIPS_TITLE}]]"'
PICKER_LEFT_HANDLER = """(event) => {
  const next = event.relatedTarget;
  if (next?.closest('.q-menu') || event.target.closest('.q-field').contains(next)) return;
  emit(event.target.value);
}"""
SEVERAL_MATCH_ERROR = 'Several options match "{text}". Pick one from the list.'
# 'NVIDIA GeForce RTX 4060 Laptop GPU' -> 'RTX 4060', 'Mesa Intel UHD Graphics 770' ->
# 'Intel UHD 770', 'Intel Iris Xe Graphics' -> 'Iris Xe', 'Intel Graphics' stays.
GPU_COMMON_PATTERN = (
    r'\b(?:Mesa|NVIDIA|GeForce|AMD) |\bIntel (?=Iris|Arc \w*\d)|(?: Laptop)? GPU\b'
    r'|(?<!\bIntel) Graphics\b'
)
GPU_FORMAT_ERROR = 'This is not in the list. A WebGL renderer starts with "ANGLE (".'
SCREEN_FORMAT_ERROR = 'Write a width and a height from 200 to 10000: 1920 × 1080.'
LANGUAGE_FORMAT_ERROR = 'Write a language code: fr-CA.'
TIMEZONE_FORMAT_ERROR = 'No such time zone. Write one like Europe/Berlin.'
DEVICE_PROBLEM_FIELDS: frozenset[str] = frozenset({'gpu_renderer', 'screen'})
LOCATION_PROBLEM_FIELDS: frozenset[str] = frozenset({'language', 'timezone'})
MORE_PROBLEM_FIELDS: frozenset[str] = frozenset({'fingerprint_config', 'seed', 'window'})
OWN_DEVICE_TEXT = 'Each profile gets a device of its own.'
SAME_COMPUTER_TEXT = 'Shows this computer, the same one in every such profile.'
# 'de-DE' is 'Немецкий (Германия)' in a Russian window, the browser of the window has the names.
LANGUAGE_NAME_TEMPLATE = (
    '{{ new Intl.DisplayNames([window], {type: "language", languageDisplay: "standard",'
    ' style: "short"}).of([shown]) }}'
)
SETTING_TITLE_BY_NAME: dict[str, str] = {
    'logins': 'Logins',
    'pages': 'Opens with',
    'extensions': 'Extensions',
    'cookies': 'Cookies',
    'warm_up': 'Warm-up',
    'tasks': 'AI tasks',
    'window': 'Window',
    'developers': 'For developers',
}
RUN_BUTTON_TITLE_BY_ACTION: dict[str, str] = {
    'watch': 'Watch',
    'answer': 'Answer',
    'give_back': 'Give back',
}
RUN_BUTTON_ICON_BY_ACTION: dict[str, str] = {
    'watch': 'sym_o_visibility',
    'answer': 'sym_o_reply',
    'give_back': 'sym_o_undo',
}
SEED_HINT = 'The device and the noise of canvas and WebGL come from this number.'
SEED_DEVICE_HINT = 'The device comes from this number.'
CANVAS_NOISE_TEXT = 'Noise of this profile'
CANVAS_MAC_TEXT = 'As this Mac model draws it'
CANVAS_HOST_TEXT = 'As this computer draws it'
REAL_HARDWARE_NOTE = (
    '{browser} shows the real hardware of this computer: sites can link the profiles that show it.'
)
NO_GPU_NOTE = 'Without a graphics card, as in Docker or on a VPS, sites see no WebGL.'
SEED_OFF_NOTE = 'The key seed turns the fingerprint off: sites see the real device.'
OWN_PLACE_TEXT = 'Your own IP, time zone and language, as in your usual browser.'
UNCHECKED_PLACE_NOTE = 'Place, time zone and language: known after the first proxy check.'
UNCHECKED_WEBRTC_TEXT = 'The exit IP if the proxy carries UDP, else none'
TIMEZONE_DIFFERS_NOTE = (
    'Sites see {timezone}, the proxy is in {proxy_timezone}. Let the time zone follow the proxy.'
)
SERVER_CLOCK_NOTE = (
    'Sites see UTC, which few people have at home. Choose the time zone of your IP or give the '
    'profile a proxy.'
)
# `time.tzname` of a container and of a rented server, 'GMT' is the one of London.
SERVER_CLOCK_NAMES: frozenset[str] = frozenset({'Coordinated Universal Time', 'UTC'})
CHECK_TEXT = (
    'A copy of the profile starts without a window. It opens no site and has no cookies, logins '
    'or Web Store extensions.'
)
CHECK_GOOD_TEXT = (
    'A page sees the device and the place of this profile. A site also judges the IP and what you '
    'do there.'
)
BROKEN_FILES_TEXT = (
    'Damaged files did not load: {names}. An older copy can be in backups of the data folder.'
)
# A disk that is full or closed for writing, not a site that does not answer.
DISK_ERROR_CODES: frozenset[int] = frozenset({
    errno.EACCES,
    errno.EDQUOT,
    errno.EIO,
    errno.ENOSPC,
    errno.EPERM,
    errno.EROFS,
})
DISK_FULL_TEXT = 'The disk is full, free some space'
OLD_LOGS_TEXT = 'Old logs can hold proxy passwords.'
OLD_LOGS_CONFIRM_TEXT = (
    'Versions before 3.0 could write proxy passwords there. Change these passwords if you sent a '
    'log to anyone.'
)
DELETE_LOGS_TITLE = 'Delete old logs…'
CHECK_LIMIT_TEXT = 'A site also judges the IP and what you do there. This check cannot tell that.'
CHECK_USED_PROXY_TEXT = (
    'An open browser uses this proxy: the check left it alone and took the last known exit IP.'
)
CHECK_RESTART_TEXT = 'The open browser keeps its old settings until a restart.'
CERTAIN_FINDINGS: frozenset[FindingCode] = frozenset({
    FindingCode.PROXY_FAILED,
    FindingCode.WEBRTC_LEAK,
    FindingCode.EXTENSION_PROXY,
    FindingCode.TIMEZONE_DIFFERS,
    FindingCode.KEY_REFUSED,
    FindingCode.PAGE_DIFFERS,
})
FIX_TITLE_BY_NAME: dict[FindingFix, str] = {
    FindingFix.PROXY: 'Change proxy…',
    FindingFix.WEBRTC: 'Only through the proxy',
    FindingFix.EXTENSIONS: 'Turn extensions off',
    FindingFix.TIMEZONE: 'Follow the proxy',
    FindingFix.KEYS: 'Edit keys',
    FindingFix.FINGERPRINT: 'New fingerprint…',
    FindingFix.BROWSER: 'Switch to ABS…',
}
SWITCH_BROWSER_TEXT = (
    'Cookies, logins and tabs stay. Sites see another computer from the next start and can ask to '
    'log in again.'
)
FIX_CHANGES_BY_NAME: dict[FindingFix, dict[str, object]] = {
    FindingFix.WEBRTC: {'webrtc': WebRtcPolicy.PROXY_ONLY},
    FindingFix.EXTENSIONS: {'extensions': False},
    FindingFix.TIMEZONE: {'timezone': None},
    FindingFix.BROWSER: {'browser': BrowserKind.ABS},
}
FIX_DONE_TEXT_BY_NAME: dict[FindingFix, str] = {
    FindingFix.WEBRTC: 'WebRTC of {name} goes only through the proxy.',
    FindingFix.EXTENSIONS: '{name} starts without unpacked extensions.',
    FindingFix.TIMEZONE: 'The time zone of {name} follows the proxy.',
    FindingFix.BROWSER: '{name} runs in ABS.',
}
ALIKE_TEXT = (
    'These profiles show the same device as another one. On one IP sites can take them for one '
    'visitor.'
)
ALIKE_CHROME_TEXT = 'Chrome and Chromium always show this computer. ABS can show another one.'
NEW_DEVICES_TEXT = (
    'Each one gets a device that no other profile shows. Sites see a login from a new computer and '
    'can ask to confirm it. Cookies stay. New fingerprint… in the menu of a profile brings its old '
    'device back.'
)
KEEPS_DEVICE_TEXT = 'The oldest with this device, better leave it'
USED_DEVICE_TEXT = 'Has browser data'
USED_DEVICES_TEXT = (
    'Profiles with browser data are not picked: for an account that works, better leave the device '
    'as it is.'
)
FEW_DEVICES_TEXT = 'This computer has new devices for {count} of these profiles.'
CHROME_LEFT_TEXT = 'Not in the list: {count} on Chrome or Chromium, they always show this computer.'
CDP_ADDRESS = 'ws://127.0.0.1:8188/cdp/shop-1?start=true&headless=true&stop=true'
CDP_ADDRESS_HINT = (
    'The profile opens when a script connects and closes when it leaves. '
    'Pages cannot tell that a script is connected.'
)
CONNECT_STOP_TEXT = 'The profile is open without a CDP port, no script can connect to it now.'
CONNECT_TOKEN_TEXT = 'This app has a token: set ANTIDETECT_TOKEN before you run the script.'
AGENTS_TEXT = (
    'An AI agent is a program like Claude Code, Codex or Cursor: you write what you want, and the '
    'AI does it. Connected, it opens your profiles, reads sites, fills in forms and collects data '
    'there by itself.'
)
AGENTS_FOUND_TEXT = 'Press Connect, then close the program and start it again.'
NO_AGENT_FOUND_TEXT = 'None of them is on this computer yet. Get one, it shows up here by itself.'
AGENT_PHRASE = (
    'Make a profile "Test", open google.com in it and find the weather in Berlin.'
)
AGENT_OTHER_TEXT = (
    'Any other program with MCP: put this into its settings. To disconnect it, take these lines '
    'out again.'
)
AGENT_AWAY_TEXT = (
    'The app runs on another computer or in a container. For Claude Code run this command on the '
    'computer with the agent:'
)
AGENT_ACCESS_TEXT = (
    'A connected agent can do in your profiles what you can, also where you are logged in. It '
    'does not see cookies and proxy passwords. Disconnect works at once.'
)
AGENT_FILES_TEXT = (
    'Sites get files from an AI agent only from here, from the folder where you have started the '
    'agent and from the downloads of the same profile. Those are deleted with the profile.'
)
AGENT_NETWORK_TEXT = (
    'Such as a router or a disk at home. Without this they open only websites and localhost.'
)
NO_WINDOW_TEXT = (
    'In a window sites see the screen of this computer, without one a drawn screen. Use one way '
    'for one account, or ABS: it shows one screen in both.'
)
EXAMPLE_HOST = '127.0.0.1:8188'
EXAMPLE_PROFILE = 'shop-1'
EXAMPLE_HEADLESS_TEXTS: tuple[str, ...] = (
    'headless=true&',
    '?headless=true',
    ' without a window',
)
EXAMPLE_BY_CLIENT: dict[str, ScriptExample] = {
    'Playwright': ScriptExample(
        language='python',
        code="""\
# pip install playwright
import asyncio
import os

from playwright.async_api import async_playwright

ADDRESS = 'ws://127.0.0.1:8188/cdp/shop-1?start=true&headless=true&stop=true'
HEADERS = {'X-Token': os.environ.get('ANTIDETECT_TOKEN', '')}


async def main():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.connect_over_cdp(
            ADDRESS, headers=HEADERS, timeout=120_000,
        )
        page = await browser.contexts[0].new_page()  # this context has the cookies of the profile
        await page.goto('https://example.com')
        print(await page.title())
        await browser.close()


asyncio.run(main())
""",
    ),
    'Playwright for Node': ScriptExample(
        language='javascript',
        code="""\
// npm install playwright
import { chromium } from 'playwright';

const address = 'ws://127.0.0.1:8188/cdp/shop-1?start=true&headless=true&stop=true';
const headers = { 'X-Token': process.env.ANTIDETECT_TOKEN ?? '' };

const browser = await chromium.connectOverCDP(address, { headers, timeout: 120_000 });
const page = await browser.contexts()[0].newPage(); // this context has the cookies of the profile
await page.goto('https://example.com');
console.log(await page.title());
await browser.close();
""",
    ),
    'Puppeteer': ScriptExample(
        language='javascript',
        code="""\
// npm install puppeteer-core
import puppeteer from 'puppeteer-core';

const browser = await puppeteer.connect({
  browserWSEndpoint: 'ws://127.0.0.1:8188/cdp/shop-1?start=true&headless=true&stop=true',
  headers: { 'X-Token': process.env.ANTIDETECT_TOKEN ?? '' },
  defaultViewport: null, // the window size of the profile
});
const page = await browser.newPage();
await page.goto('https://example.com');
console.log(await page.title());
await browser.disconnect();
""",
    ),
    'curl': ScriptExample(
        language='bash',
        code="""\
#!/usr/bin/env bash
# Start a profile without a window, print its state and stop it.
set -euo pipefail

PROFILE=http://127.0.0.1:8188/api/profiles/shop-1
TOKEN="X-Token: ${ANTIDETECT_TOKEN:-}"

curl -sS --fail-with-body -X POST -H "$TOKEN" "$PROFILE/start?headless=true"
echo
curl -sS --fail-with-body -X POST -H "$TOKEN" "$PROFILE/stop"
""",
    ),
}
IDENTITY_CHANGED_TEXT = (
    'New fingerprint: sites see a login from a new computer and can ask to confirm it. Undo if the '
    'account works. The cookies are still the old ones, so sites can link the two.'
)
IDENTITY_CHANGED_IP_TEXT = (
    'New fingerprint: sites see a login from a new computer and can ask to confirm it. Undo if the '
    'account works. The cookies and the IP are still the old ones, so sites can link the two.'
)
RENEW_TEXT = 'Sites see a newly picked device from the next start.'
RENEW_USED_TEXT = (
    'Sites see a login from a new computer and can ask to confirm it. They can link the old and '
    'the new one by the cookies or the IP. For an account that works, better leave the device as '
    'it is. You can bring the old one back here later, unless you delete the cookies.'
)
RENEW_DELETED_TEXT = (
    'Deleted cookies and logins do not come back, nor does what extensions keep, such as a wallet.'
)
RENEW_RUNNING_TEXT = 'Deleting them closes a running browser.'
OLD_FINGERPRINT_TEXT = 'This profile had another fingerprint before.'
RENEW_OWN_VALUES_TEXT = 'Also goes back to Auto: {names}.'
RENEWED_KEYS_BY_TITLE: dict[str, frozenset[str]] = {
    'graphics card': frozenset({
        'gpu_renderer',
        'gpu_vendor',
        'webgl_extensions',
        'webgl_parameters',
        'webgpu_architecture',
        'webgpu_vendor',
    }),
    'CPU cores': frozenset({'hardware_concurrency'}),
    'memory': frozenset({'device_memory'}),
    'screen': SCREEN_KEYS,
    'battery': frozenset({'battery'}),
    'camera and microphone': frozenset({'media_devices'}),
    'system version': frozenset({'platform_version'}),
    'taskbar or Dock': frozenset({'dock_height', 'taskbar_height'}),
}
RENEW_NOTHING_TEXT = 'Sites see no change: the fingerprint keys of the profile turn it off.'
RENEW_NOISE_TEXT = (
    'Only the noise of canvas and WebGL changes, the device stays the real one. Sites can still '
    'link the two.'
)
RENEW_PC_TEXT = (
    'Picks a PC close to yours. If it has as many CPU cores as the one before, sites can link the '
    'two on one IP: pick another one in the profile.'
)
RENEW_MAC_TEXT = (
    'Picks a Mac close to yours. If it is the same model as before, sites can link the two: pick '
    'another model in the profile.'
)
RESET_TEXT = (
    'Cookies, logins, visited pages, saved tabs and what extensions keep, such as a wallet, are '
    'deleted. Settings, proxy, tags and the history of starts stay.'
)
DELETE_TEXT = (
    'Their cookies, logins and what extensions keep, such as a wallet, are deleted from this '
    'computer. There is no undo.'
)
DELETE_ONE_TEXT = (
    'Its cookies, logins and what extensions keep, such as a wallet, are deleted from this '
    'computer. There is no undo.'
)
TRASH_ONE_TEXT = (
    'The profile goes to the trash. It can come back from there for {days} days, with its cookies '
    'and logins.'
)
TRASH_MANY_TEXT = (
    'The profiles go to the trash. They can come back from there for {days} days, with their '
    'cookies and logins.'
)
TRASH_TEXT = (
    'What you delete waits here for {days} days with all that is in it. Then it is deleted for '
    'good.'
)
TRASH_EMPTY_TEXT = (
    'The trash is empty. Deleted profiles, logins, AI tasks, their runs and lists wait here for '
    '{days} days and can come back.'
)
TRASH_KEEPS_TEXT = 'The trash keeps it all for {days} days.'
ERASE_TASK_TEXT = (
    'Its runs, results and screenshots are deleted from this computer. There is no undo.'
)
ERASE_RUNS_TEXT = (
    'Their results and screenshots are deleted from this computer. There is no undo.'
)
ERASE_LIST_TEXT = 'Its lines are deleted from this computer. There is no undo.'
LOGIN_ROW_PREFIX = 'login:'
TASK_ROW_PREFIX = 'task:'
LIST_ROW_PREFIX = 'list:'
TEMPLATE_TEXT = (
    'New profiles can take these settings, but not the cookies, the proxy and the notes. Each one '
    'gets a device of its own.'
)
BOOKMARKS_TEXT = (
    'A new tab shows a folder with these sites on the bookmarks bar. A profile keeps its own '
    'bookmarks. Change the shared ones only here: each start of a profile brings them back.'
)
BOOKMARKS_HINT = 'One link per line. A line without a link starts a folder.'
BOOKMARKS_PLACEHOLDER = (
    'Mail https://mail.example\n\nShops:\nAmazon https://amazon.example\n'
    'https://ebay.example'
)
BOOKMARKS_LIMIT_ERROR = 'Up to 1000 bookmarks and folders.'
BOOKMARKS_LINE_ERROR = '{count} lines are not understood: {numbers}. The first one: {line}'
BOOKMARKS_FILE_ERROR = (
    'No bookmarks in this file. In the browser open the bookmark manager, choose “Export '
    'bookmarks” and take that file.'
)
NO_TEMPLATES_TEXT = 'To make one, open the menu of a profile and choose “Save as a template…”.'
DELETE_QUESTION_COUNT = 5
TRASH_COLUMNS: tuple[dict[str, str], ...] = (
    {'name': 'name', 'label': 'Name', 'field': 'name', 'align': 'left'},
    {
        'name': 'kind',
        'label': 'What it is',
        'field': 'kind',
        'align': 'left',
        'headerStyle': 'width: 96px',
    },
    {
        'name': 'deleted',
        'label': 'Deleted',
        'field': 'deleted',
        'align': 'left',
        'headerStyle': 'width: 104px',
    },
    {
        'name': 'left',
        'label': 'Time left',
        'field': 'left',
        'align': 'left',
        'headerStyle': 'width: 88px',
    },
    {
        'name': 'size',
        'label': 'Size',
        'field': 'size',
        'align': 'left',
        'headerStyle': 'width: 128px',
    },
    {
        'name': 'actions',
        'label': '',
        'field': 'trash_id',
        'align': 'right',
        'classes': 'col-actions',
        'headerClasses': 'col-actions',
        'headerStyle': 'width: 220px',
    },
)
IMPORT_FILE_SIZE_LIMIT = 50_000_000
IMPORT_FILE_SIZE_ERROR = 'This is over 50 MB: split it into smaller parts.'
IMPORT_TEXT = 'Copy the cells of a table and paste them here.'
IMPORT_LINES_TEXT = 'A list of accounts fits too, one on each line: login:password:proxy.'
FILES_INSTEAD_TEXT = (
    'If {title} can save its profiles or their cookies as files, give these files here. You can '
    'also copy the names and the proxies into a table by hand.'
)
IMPORT_TITLES_TEXT = (
    'The first line has the titles: name, proxy, tags, notes, cookies, start pages. Only the name '
    'or the proxy is needed. The titles of AdsPower fit too.'
)
IMPORT_PLACEHOLDER = 'Paste the cells here'
IMPORT_DROP_TEXT = 'Drop a file or a folder here, the app sees what is in it.'
IMPORT_DROP_HINT = (
    'Excel or CSV, the text file of AdsPower, files with cookies, profiles from your other computer'
)
IMPORT_EMPTY_FOLDER_TEXT = 'This folder has no tables and no files with cookies'
IMPORT_LARGE_FOLDER_TEXT = 'This folder has too many files: choose a smaller one inside it'
IMPORT_FILTER_SCRIPT = f"""(files) => {{
  const size = files.reduce((sum, file) => sum + file.size, 0);
  const isSealed = files.length === 1 && /\\.absprofiles$/i.test(files[0].name);
  return isSealed || size <= {IMPORT_FILE_SIZE_LIMIT} ? files : [];
}}"""
# 'Shop 7/cookies.json' gets the name of its folder. Starlette, the server of the window, answers
# 400 to a form with more than 1000 files.
IMPORT_ADD_SCRIPT = """
  const known = /\\.(xlsx|csv|tsv|txt|json|absprofiles)$/i;
  const add = (fileByPath, isWhole) => {
    if (!isWhole || fileByPath.size > 900) return emit(true);
    if (!fileByPath.size) return emit(false);
    getElement(UPLOAD_ID).$refs.qRef.addFiles([...fileByPath].map(([path, file]) => {
      const [name, folder] = path.split('/').reverse();
      const title = folder && name.replace(/^cookies?(?=\\.)/i, folder);
      return new File([file], title || name);
    }));
  };
"""
IMPORT_FOLDER_HANDLER = f"""() => {{{IMPORT_ADD_SCRIPT}
  const input = document.createElement('input');
  input.type = 'file';
  input.webkitdirectory = true;
  input.onchange = () => add(new Map(
    [...input.files]
      .filter((file) => known.test(file.name))
      .map((file) => [file.webkitRelativePath, file])
  ), true);
  input.click();
}}"""
# Chrome gives the entries of a dropped folder by 100, an empty list is their end.
IMPORT_DROP_HANDLER = f"""async (event) => {{{IMPORT_ADD_SCRIPT}
  event.preventDefault();
  const dropped = [...event.dataTransfer.files];
  const entries = [...event.dataTransfer.items]
    .map((item) => item.webkitGetAsEntry())
    .filter(Boolean);
  if (!entries.some((entry) => entry.isDirectory)) {{
    if (dropped.length) getElement(UPLOAD_ID).$refs.qRef.addFiles(dropped);
    return;
  }}
  const fileByPath = new Map();
  let seen = 0;
  while (entries.length && seen < 20000) {{
    const entry = entries.shift();
    seen += 1;
    if (entry.isFile) {{
      if (!known.test(entry.name)) continue;
      const file = await new Promise((resolve, reject) => entry.file(resolve, reject));
      fileByPath.set(entry.fullPath, file);
      continue;
    }}
    const reader = entry.createReader();
    let children;
    do {{
      children = await new Promise((resolve, reject) => reader.readEntries(resolve, reject));
      entries.push(...children);
    }} while (children.length);
  }}
  add(fileByPath, !entries.length);
}}"""
IMPORT_READING_HANDLER = f"""(info) => {{
  if (info.files.some((file) => file.size > {IMPORT_FILE_SIZE_LIMIT})) emit();
}}"""
SOURCE_LOOK_BY_KIND: dict[SourceKind, tuple[str, str]] = {
    SourceKind.DOLPHIN: ('D', '#0f6f8f'),
    SourceKind.ADSPOWER: ('A', '#3a5fb8'),
    SourceKind.OCTO: ('O', '#7a4bb0'),
    SourceKind.GOLOGIN: ('G', '#1f7a52'),
    SourceKind.MULTILOGIN: ('Mu', '#a04668'),
    SourceKind.MORELOGIN: ('Mo', '#9a5a10'),
    SourceKind.VISION: ('V', '#5b6570'),
    SourceKind.UNDETECTABLE: ('U', '#a8432f'),
}
MOVE_COLUMNS: tuple[dict[str, str], ...] = (
    {
        'name': 'name',
        'headerClasses': 'import-name',
        'label': 'Name',
        'field': 'name',
        'align': 'left',
        'headerStyle': 'width: 200px',
    },
    {
        'name': 'tags',
        'classes': 'import-wide',
        'headerClasses': 'import-wide',
        'label': 'Tags',
        'field': 'tags',
        'align': 'left',
        'headerStyle': 'width: 136px',
    },
    {
        'name': 'proxy',
        'classes': 'import-middle',
        'headerClasses': 'import-middle',
        'label': 'Proxy',
        'field': 'proxy',
        'align': 'left',
        'headerStyle': 'width: 232px',
    },
    {
        'name': 'note',
        'classes': 'import-wide',
        'headerClasses': 'import-wide',
        'label': 'Note',
        'field': 'note',
        'align': 'left',
    },
)
MOVE_NOTE_COLUMNS: tuple[dict[str, str], ...] = (
    MOVE_COLUMNS[0],
    MOVE_COLUMNS[-1],
)
MOVE_FINGERPRINT_TEXT = (
    'Each profile gets a new fingerprint here, the old one does not come. Some sites will ask you '
    'to sign in again.'
)
MOVE_NOTHING_TEXT = '{title} shows no profiles to this account.'
MOVE_CHECK_TEXT = (
    'Open a few of them and look at your sites before you delete anything in {title}.'
)
LOST_PROXIES_TEXT = (
    '{count} profiles would come without their proxy, and sites would see your own IP. They are '
    'not ticked.'
)
MISSING_EXTENSIONS_TEXT = (
    'These extensions are not here yet. Add one, and the profiles that had it load it here too.'
)
IMPORT_COLUMNS: tuple[dict[str, str], ...] = (
    {
        'name': 'line',
        'classes': 'import-wide',
        'headerClasses': 'import-wide',
        'label': 'Line',
        'field': 'line',
        'align': 'left',
        'headerStyle': 'width: 56px',
    },
    {
        'name': 'name',
        'headerClasses': 'import-name',
        'label': 'Name',
        'field': 'name',
        'align': 'left',
        'headerStyle': 'width: 180px',
    },
    {
        'name': 'proxy',
        'classes': 'import-middle',
        'headerClasses': 'import-middle',
        'label': 'Proxy',
        'field': 'proxy',
        'align': 'left',
        'headerStyle': 'width: 304px',
    },
    {
        'name': 'cookies',
        'classes': 'import-wide',
        'headerClasses': 'import-wide',
        'label': 'Cookies',
        'field': 'cookies',
        'align': 'left',
        'headerStyle': 'width: 72px',
    },
    {
        'name': 'note',
        'classes': 'import-wide',
        'headerClasses': 'import-wide',
        'label': 'Note',
        'field': 'note',
        'align': 'left',
    },
)
DELETE_OPEN_TEXT = 'Its open browser closes.'
DELETE_MANY_OPEN_TEXT = 'Open browsers that close: {count}.'
ONE_TIME_VANISH_TEXT = '{names} vanish with everything in them.'
DELETE_ONE_TIME_TEXT = '{names} do not go there: they vanish with everything in them.'
DELETE_BUSY_TEXT = 'Unfinished AI tasks stop in it: {names}.'
DELETE_MANY_BUSY_TEXT = 'Unfinished AI tasks stop in them: {names}.'
DELETE_PLANNED_TEXT = 'AI tasks with a schedule lose it: {names}.'
DELETE_MANY_PLANNED_TEXT = 'AI tasks with a schedule lose them: {names}.'
LEGACY_FOLDER_TEXT = 'The 1.x folder stays on disk, the profile gets a new empty one.'
LEAN_HINT = 'About a fifth less with many tabs of one site.'
WEBRTC_TITLE_BY_POLICY: dict[WebRtcPolicy, str] = {
    WebRtcPolicy.PROXY_ONLY: 'Only through the proxy',
    WebRtcPolicy.REAL: 'As is, can show your real IP',
    WebRtcPolicy.DISABLED: 'Off',
}
PROXY_PASTE_PLACEHOLDER = 'Paste a new proxy or a server link'
# An input of one line joins the lines of a pasted WireGuard file, the server gets them whole.
PROXY_PASTE_HANDLER = """(event) => {
  const text = event.clipboardData.getData('text').trim();
  if (/^\\[Interface\\]/im.test(text)) {
    event.preventDefault();
    emit(1, text);
    return;
  }
  emit(text.split('\\n').length, '');
}"""
PROXY_LIST_ERROR = 'These are several proxies. Paste one here, or add the list on the Proxies page.'
PROXY_DELETED_TEXT = (
    'This proxy was deleted. Pick another one, the profile does not start without it.'
)
# 'wrong login or password: 407 Proxy Authentication Required', the words before say the same.
PROXY_LOGIN_CODE_PATTERN = r': 407 [^;]*'
PROXY_FAILED_TEXT = 'The proxy does not answer ({reason}). Check it or pick another one.'
# 'BrowserType.launch_persistent_context: Target page, context or browser has been closed'
DRIVER_CALL_PATTERN = r'BrowserType\.\w+: '
BROWSER_ENDED_ERROR = 'browser has been closed'
# '[pid=7526][err] libnss3.so: cannot open shared object file'
BROWSER_OUTPUT_PATTERN = r'(?m)^\[pid=\d+\]\[err\] (.+)$'
BROWSER_NOT_DOWNLOADED_TEXT = '{title} did not download: {reason}'
BROWSER_ENDED_TEXT = 'The browser closed as soon as it started. Its output is in Logs under ABS.'
BROWSER_ENDED_WORDS_TEXT = (
    'The browser closed as soon as it started: {words}. Its whole output is in Logs under ABS.'
)
# "[Errno 13] Permission denied: '/data/profiles/7945fe87/.tmp-ccpswohk'"
SYSTEM_ERROR_PATTERN = r"\[(?:Errno|WinError) (\d+)\] (.+?)(?:: '(.+)')?"
IDENTITY_REFUSED_PREFIX = 'ABS did not take the identity of this profile: '
IDENTITY_REFUSED_TEXT = 'ABS refused the fingerprint keys: {reason}. Fix them in More settings.'
NO_PROXY_TEXT = 'Sites see your own IP and location.'
NO_PROXY_FORBIDDEN_TEXT = 'Settings never open a profile with your own IP. Choose a proxy.'
PROXY_ROW_EVENTS: tuple[str, ...] = (
    'check',
    'check_children',
    'delete',
    'edit',
    'expand',
    'keep_children',
    'renew_failed',
    'rotate',
    'stop_children',
    'use',
)
PROXY_CHILD_EVENTS: tuple[str, ...] = (
    'check_child',
    'move_child',
    'open_child',
    'renew_child',
)
KEPT_IP_TEXT = '{provider} keeps the IP of this profile.'
KEPT_IP_LIFETIME_TEXT = '{provider} keeps the IP of this profile for {lifetime}.'
PROVIDER_CHANGES_TEXT = '{provider} changes the IP by itself.'
PROVIDER_CHANGES_IPS_TEXT = '{provider} changes the IPs by itself.'
SESSION_REFUSED_TEXT = (
    '{provider} refused the login with a session id. The profile uses the address as you pasted '
    'it.'
)
SESSION_LOGIN_REFUSED_TEXT = (
    '{provider} refused the login with a session id. Turn Keep one IP off.'
)
SESSIONS_REFUSED_TEXT = (
    '{provider} refused the login with a session id. {count} profiles use the address as it is '
    'saved.'
)
IP_STILL_CHANGES_TEXT = (
    'The IP still changes. Paste an address with a sticky session from the dashboard of '
    '{provider}.'
)
IP_CHANGES_TEXT = (
    'The IP changes with each request. Switch on sticky sessions in the dashboard of {provider} '
    'and paste the address it shows.'
)
ADDRESS_IP_TEXT = 'This profile keeps the IP that came with the address.'
PROFILE_IP_TEXT = 'This profile has an IP of its own.'
SAME_IP_NOTICE = '{name} has the same IP.'
PORT_IP_TEXT = 'Port {port} belongs to this profile.'
LINK_IP_TEXT = 'The link of this proxy changes the IP for all its profiles.'
SHARED_LINK_TEXT = 'All its profiles have the same IP. The link changes it.'
OWN_IP_TEXT = 'Each profile gets its own IP.'
FIRST_IP_TEXT = 'The first profile keeps the IP of the address. The others get their own.'
SHARED_IP_TEXT_BY_KIND: dict[FamilyKind, str] = {
    FamilyKind.ROTATION: 'All {count} profiles get the same IP, the link changes it for all.',
    FamilyKind.SINGLE: 'All {count} profiles get the same IP.',
}
SHARED_PROXIES_TEXT = (
    '{count} profiles on {proxy_count} proxies: several of them get the same IP, and sites can '
    'link them.'
)
NO_PORT_TEXT = 'Every port of this proxy has another profile. Add ports or pick another proxy.'
USED_PROXY_TEXT = '{count} profiles use it. They will not start until you pick another one.'
USED_PROXIES_TEXT = (
    '{count} profiles use these proxies. They will not start until you pick another one.'
)
REPLACED_PROXY_TEXT = '{count} of them have another proxy now, it is replaced.'
REPLACED_PROXIES_TEXT = 'All of them have another proxy now, it is replaced.'
SAME_EXIT_TEXT = (
    '{count} of these proxies have the same exit IP: sites can link their profiles.'
)
SAME_EXITS_TEXT = (
    '{count} of these proxies have only {exit_count} exit IPs: sites can link their profiles.'
)
PORTS_SHORT_TEXT = (
    'No free port for {left_count} of {count} profiles. Add ports or pick fewer profiles.'
)
PROXY_LINES_PLACEHOLDER = (
    'socks5://user:pass@203.0.113.7:1080\n203.0.113.8:8080:user:pass\n'
    '203.0.113.9:10000-10099:user:pass\nvless://…\nhttps://provider.example/sub/…'
)
PROXY_LINKS_HINT = 'VPN links, WireGuard files and subscriptions work too.'
TUNNEL_NEEDED_TEXT = 'Links of VPN servers need Mihomo, a free program.'
TUNNEL_SOURCE_TEXT = (
    'The app gets it from the page of its authors on GitHub and checks the file. It runs only '
    'while a profile needs it and does not change the network of this computer.'
)
TUNNEL_SOURCE_URL = 'https://github.com/MetaCubeX/mihomo'
TUNNEL_WAITS_TEXT = 'Download Mihomo first, this link needs it.'
SERVERS_LEFT_TEXT = 'Not in the subscription any more, but profiles use them: {names}.'
WIDEVINE_MISSING_TEXT = 'Widevine is missing: protected video does not play.'
MODEL_MISSING_TEXT = (
    'A part of Google Chrome {major} is missing: sites see a browser unlike Chrome.'
)

# Vue templates of NiceGUI see no navigator: the copy runs in the click itself. Without a secure
# context (the app on http://server:8188) there is no Clipboard API, execCommand still copies.
COPY_SCRIPT = """
<script>
document.addEventListener('click', (event) => {
  const source = event.target.closest('[data-copy]');
  if (!source) return;
  let text = source.dataset.copy;
  if (source.dataset.copyOrigin === 'ws') text = location.origin.replace(/^http/, 'ws') + text;
  const report = (isCopied) => emitEvent('clipboard', {
    ok: isCopied,
    note: source.dataset.copyNote || '[[Copied]]',
  });
  const copyByCommand = () => {
    const area = document.createElement('textarea');
    area.value = text;
    (source.closest('.q-dialog, .q-menu') || document.body).appendChild(area);
    area.select();
    const isCopied = document.execCommand('copy');
    area.remove();
    report(isCopied);
  };
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(() => report(true), copyByCommand);
  } else {
    copyByCommand();
  }
}, true);
</script>
"""

# Both clicks of a double click reach the app before its dialog is on the screen: two dialogs, one
# above the other. `event.detail` is 2 for the second click and 0 for Enter.
DOUBLE_CLICK_SCRIPT = """
<script>
document.addEventListener('click', (event) => {
  if (event.detail < 2) return;
  const button = event.target.closest('button, .q-item');
  const isOnce = button?.matches('.page-main-action, .cell-button, .dialog-buttons button');
  const texts = [button?.innerText.trim(), button?.title];
  if (!isOnce && !texts.some((text) => text?.endsWith('…'))) return;
  event.preventDefault();
  event.stopImmediatePropagation();
}, true);
</script>
"""

# Quasar closes a dialog on 'mousedown' of its backdrop and on 'keyup' of Esc, and the typed text
# goes with it.
KEEP_TYPED_SCRIPT = """
<script>
(() => {
  const typed = new WeakSet();
  const isTyped = (field) => (
    typed.has(field) && field.value.trim() && !field.closest('.search, .palette')
  );
  const keep = (event, dialog) => {
    const card = dialog?.querySelector('.dialog:not(.saves-itself)');
    if (!card || document.querySelector('.q-menu')) return;
    if (![...card.querySelectorAll('input, textarea')].some(isTyped)) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    card.animate([{transform: 'none'}, {transform: 'scale(1.02)'}, {transform: 'none'}], 180);
  };
  document.addEventListener('input', (event) => typed.add(event.target), true);
  window.addEventListener('mousedown', (event) => {
    if (!event.target.matches?.('.q-dialog__backdrop')) return;
    keep(event, event.target.closest('.q-dialog'));
  }, true);
  window.addEventListener('keyup', (event) => {
    if (event.key === 'Escape') keep(event, [...document.querySelectorAll('.q-dialog')].at(-1));
  }, true);
})();
</script>
"""

# The address of a tab leaves these out: '/?page=tasks&tab=results', '/' for the first page.
USUAL_PLACE: PagePlace = PagePlace(
    page='profiles',
    tab='tasks',
    shown_filter='all',
    table_page='1',
    view='steps',
)

# WKWebView of the app window has no window.Notification, and a page that comes by http from another
# computer gets 'denied' without a question.
# The pages of NiceGUI stay open without the app: 'Connection lost. Trying to reconnect...'.
APP_END_SCRIPT = """
const box = document.createElement('div');
box.className = 'app-end';
box.setAttribute('role', 'alert');
box.textContent = {text};
for (const element of document.body.children) element.inert = true;
document.body.append(box);
"""
APP_CLOSED_TEXT = 'ABS is closed. You can close this tab.'
APP_IN_USE_TEXT = (
    'Windows cannot update the app while another program runs it. Quit the AI agents, such as '
    'Claude Code or Codex, and the terminals that use it, then press Update to {version} on the '
    'left again.'
)
APP_UPDATES_TEXT = 'ABS updates itself. This page opens again in a minute.'
PAGE_CLOSED_SCRIPT = """
<script>
addEventListener('pagehide', (event) => {
  if (!event.persisted) emitEvent('page_closed');
});
</script>
"""
# Trap: the first frame after a sleep counts the sleep too. The 2 s that the styles of NiceGUI wait
# with 'Connection lost' are over at once then, a timer starts at the end of the sleep.
CONNECTION_LOST_SCRIPT = """
<script>
addEventListener('DOMContentLoaded', () => {
  const popup = document.getElementById('popup');
  let timer = 0;
  new MutationObserver(() => {
    clearTimeout(timer);
    popup.classList.remove('shown');
    if (popup.ariaHidden === 'true') return;
    timer = setTimeout(() => popup.classList.add('shown'), 5000);
  }).observe(popup, {attributeFilter: ['aria-hidden']});
});
</script>
"""
# Trap: '@media' does not know how long the words of a header are in the language of the window.
HEADER_FIT_SCRIPT = """
<script>
(() => {
  const steps = ['split', 'counts', 'title', 'main', 'wrap'];
  const isFull = (header) => {
    const padding = parseFloat(getComputedStyle(header).paddingRight);
    const right = header.getBoundingClientRect().right - padding;
    const boxes = [...header.children].map((part) => part.getBoundingClientRect());
    const shown = boxes.filter((box) => box.height);
    // A header of a narrow window goes on in a second line.
    return shown.some((box) => box.right > right + 1 || box.top >= shown[0].bottom);
  };
  const fit = (header) => {
    if (!header.offsetParent) return;
    for (let count = 0; count <= steps.length; count += 1) {
      header.dataset.tight = steps.slice(0, count).join(' ');
      if (!isFull(header)) return;
    }
  };
  const sizes = new ResizeObserver((changes) => {
    const headers = new Set(changes.map((change) => change.target.closest('.page-header')));
    requestAnimationFrame(() => headers.forEach((header) => header && fit(header)));
  });
  new MutationObserver(() => {
    for (const header of document.querySelectorAll('.page-header:not([data-tight])')) {
      for (const part of [header, ...header.children]) sizes.observe(part);
      header.dataset.tight = '';
      fit(header);
    }
  }).observe(document.documentElement, {childList: true, subtree: true});
})();
</script>
"""
# Trap: a scrollbar of macOS takes 0 px until a mouse is plugged in, then '11px' or '13px'.
SCROLLBAR_SCRIPT = """
<script>
(() => {
  const measure = () => {
    const probe = document.body.appendChild(document.createElement('div'));
    probe.style.cssText = `position: fixed; visibility: hidden; width: 50px; height: 50px;
      overflow: auto; scrollbar-gutter: stable; scrollbar-width: thin;`;
    const width = probe.offsetWidth - probe.clientWidth;
    document.documentElement.style.setProperty('--bar', `${width}px`);
    probe.remove();
  };
  measure();
  addEventListener('focus', measure);
})();
</script>
"""
TAG_ROW_SCRIPT = """
<script>
(() => {
  const isPicked = (tag) => tag.ariaPressed === 'true';
  const isUseful = (tag) => isPicked(tag) || tag.querySelector('.count').textContent !== '0';
  const fit = (row) => {
    if (!row.offsetParent) return;
    const more = row.querySelector('.tag-more');
    const tags = [...row.querySelectorAll('.tag-pick')];
    for (const tag of tags) tag.hidden = false;
    const widths = new Map(tags.map((tag) => [tag, tag.offsetWidth + 2]));
    let left = row.clientWidth - 64 - 12;
    let hiddenCount = Number(row.dataset.rest);
    for (const tag of tags.toSorted((one, other) => isPicked(other) - isPicked(one))) {
      if (isUseful(tag)) left -= widths.get(tag);
      tag.hidden = left < 0 || !isUseful(tag);
      hiddenCount += tag.hidden;
    }
    more.dataset.count = hiddenCount ? `+${hiddenCount}` : '';
  };
  const sizes = new ResizeObserver((changes) => changes.forEach((change) => fit(change.target)));
  new MutationObserver(() => {
    for (const row of document.querySelectorAll('.tag-row:not([data-fit])')) {
      row.dataset.fit = '';
      sizes.observe(row);
      new MutationObserver(() => fit(row)).observe(row, {
        childList: true, characterData: true, subtree: true,
        attributeFilter: ['aria-pressed', 'data-rest'],
      });
    }
  }).observe(document.documentElement, {childList: true, subtree: true});
})();
</script>
"""
NOTICE_SCRIPT = """
<script>
function showNotice(notice) {
  if (document.visibilityState === 'visible' && document.hasFocus()) return;
  if (window.Notification?.permission === 'granted') {
    const message = new Notification(notice.title, {body: notice.text, tag: notice.tag});
    message.onclick = () => {
      window.focus();
      message.close();
      emitEvent('open_notice', notice);
    };
  } else if (window.pywebview) {
    emitEvent('system_notice', notice);
  }
}

function offerNotices() {
  if (window.Notification?.permission !== 'default' || localStorage.getItem('notices')) return;
  Quasar.Notify.create({
    message: '[[Get a message when a run needs you or all of them have ended?]]',
    position: 'bottom-left',
    timeout: 20000,
    group: 'notices',
    actions: [
      {label: '[[Turn on]]', noCaps: true, handler: () => Notification.requestPermission()},
      {label: '[[No]]', noCaps: true, handler: () => localStorage.setItem('notices', 'no')},
    ],
  });
}
</script>
"""
# Slack reads '{"text": "…"}' and Discord '{"content": "…"}', a server of a person can use it all.
WEBHOOK_TEXT_FIELD_BY_HOST: dict[str, str] = {
    'chat.googleapis.com': 'text',
    'discord.com': 'content',
    'discordapp.com': 'content',
    'hooks.slack.com': 'text',
}
WEBHOOK_HELP_URL_BY_NAME: dict[str, str] = {
    'Slack': 'https://docs.slack.dev/messaging/sending-messages-using-incoming-webhooks/',
    'Discord': 'https://support.discord.com/hc/en-us/articles/228383668-Intro-to-Webhooks',
}
WEBHOOK_NOTE = 'To Slack, Discord or your server when a task ends, fails or waits for you'
WEBHOOK_TEXT = (
    'The app writes to this address when an AI task ends, fails, does not start or waits for you: '
    'Slack, Discord, n8n or your own server. It sends the profile, the task and the state, '
    'nothing else.'
)
WEBHOOK_IP_HINT = (
    'It goes from this computer with your own IP, not through the proxy of the profile.'
)
WEBHOOK_ADDRESS_ERROR = 'The address starts with https:// or http://.'
WEBHOOK_MOVED_ERROR = (
    'Not delivered: this address only leads to another one. Often the right one is the same with '
    'https:// at its start.'
)
WEBHOOK_SILENCE_ERROR = 'No answer from this address.'
WEBHOOK_STATUS_ERROR = 'The address answered with the error {status}.'
WEBHOOK_CHECK_TEXT = 'ABS writes here when an AI task ends or waits for you.'
NOTICE_COMMAND_BY_PLATFORM: dict[str, tuple[str, ...]] = {
    'darwin': (
        'osascript',
        '-e', 'on run argv',
        '-e', 'display notification (item 2 of argv) with title (item 1 of argv)',
        '-e', 'end run',
        '--',
    ),
    'linux': ('notify-send', '--app-name=ABS', '--'),
}

# event.key depends on the keyboard layout, event.code finds "/" and "N" in any of them.
SHORTCUTS_SCRIPT = """
<script>
// The pages that were open before stay in the document, hidden.
const findShown = (selector) => (
  [...document.querySelectorAll(selector)].find((element) => element.offsetParent)
);
document.addEventListener('keydown', (event) => {
  const step = {ArrowDown: 1, ArrowUp: -1}[event.code];
  const menu = event.target.closest('.q-menu:not(.form-menu)');
  if (!step || !menu) return;
  event.preventDefault();
  const items = [...menu.querySelectorAll('.q-item[tabindex="0"]')];
  const index = items.indexOf(document.activeElement);
  items.at((Math.max(index, step > 0 ? -1 : 0) + step) % items.length)?.focus();
});
let openedItem = null;
document.addEventListener('click', (event) => {
  openedItem = event.target.closest('.submenu-item') ?? openedItem;
}, true);
document.addEventListener('keydown', (event) => {
  const isOpened = event.code === 'ArrowRight' && event.target.matches('.submenu-item');
  const isClosed = event.code === 'ArrowLeft' && event.target.closest('.submenu');
  if (isOpened) event.target.click();
  if (isClosed) openedItem?.click();
});
document.addEventListener('keydown', (event) => {
  if (event.ctrlKey || event.metaKey || event.altKey || event.repeat) return;
  if (document.querySelector('.q-dialog, .q-menu')) return;
  if (event.code === 'Escape') {
    findShown('.bulk-clear')?.click();
    const back = findShown('.page-back');
    if (!back || event.target.closest('.screen') || document.querySelector('.screen.large')) return;
    if (event.target.matches('input, textarea')) event.target.blur();
    else back.click();
    return;
  }
  if (event.target.closest('input, textarea, select, [contenteditable="true"]')) return;
  if (event.code === 'Slash') {
    const search = findShown('.search input');
    if (search) { event.preventDefault(); search.focus(); }
  } else if (event.code === 'KeyN') {
    const button = findShown('.page-main-action');
    if (button) { event.preventDefault(); button.click(); }
  }
});
</script>
"""
# Trap: a word that is picked with two clicks gives a 'click' first, text that the mouse drags over
# gives one at its end. On text the row waits for the second click.
ROW_CLICK_HANDLER = """(event, row) => {
  const cell = event.target.closest('td');
  const isTool = event.target.closest('a, button, input, [role=button], .tag');
  if (isTool || cell.matches('.col-actions') || cell.querySelector('.q-checkbox')) return;
  clearTimeout(window.rowClickTimer);
  const isWord = (node) => node.nodeType === 3 && node.data.trim();
  const isText = [...event.target.childNodes].some(isWord);
  const open = () => { if (getSelection().isCollapsed) emit(row); };
  if (event.detail === 1) window.rowClickTimer = setTimeout(open, isText ? 250 : 0);
}"""
# Trap: Chrome on macOS selects the word under a right click before 'contextmenu'.
# Shift+F10 and the menu key send 'contextmenu' too, to the focused element.
ROW_MENU_SCRIPT = """
<script>
(() => {
  let isTextPicked = false;
  document.addEventListener('mousedown', (event) => {
    const selection = getSelection();
    isTextPicked = !selection.isCollapsed && selection.containsNode(event.target, true);
  }, true);
  document.addEventListener('keydown', () => { isTextPicked = false; }, true);
  document.addEventListener('contextmenu', (event) => {
    const button = event.target.closest('.ledger tbody tr')?.querySelector('.row-menu');
    if (!button || isTextPicked) return;
    if (event.target.closest('a, input, textarea, [contenteditable="true"]')) return;
    event.preventDefault();
    getSelection().empty();
    button.click();
    requestAnimationFrame(() => {
      const menu = [...document.querySelectorAll('.q-menu')].at(-1);
      if (!menu) return;
      menu.classList.add('at-pointer');
      const left = Math.min(event.clientX, innerWidth - menu.offsetWidth - 8);
      const top = Math.min(event.clientY, innerHeight - menu.offsetHeight - 8);
      menu.style.setProperty('--pointer-left', `${Math.max(left, 8)}px`);
      menu.style.setProperty('--pointer-top', `${Math.max(top, 8)}px`);
    });
  });
})();
</script>
"""
# Pictures come only while the card is on the screen of a visible tab: the server takes none before.
LIVE_PICTURES_SCRIPT = """
<script>
async function loadLivePicture(image) {
  image.isLoading = true;
  try {
    const answer = await fetch(image.dataset.live, {cache: 'no-store'});
    if (answer.status !== 200) return;
    const old = image.src;
    image.src = URL.createObjectURL(await answer.blob());
    await image.decode();
    URL.revokeObjectURL(old);
  } catch (error) {
    console.debug('No picture', error);
  } finally {
    image.isLoading = false;
    image.nextAt = Date.now() + 4000;
  }
}
setInterval(() => {
  if (document.visibilityState !== 'visible') return;
  for (const image of document.querySelectorAll('img[data-live]')) {
    const box = image.parentElement.getBoundingClientRect();
    const isSeen = box.width > 0 && box.bottom > 0 && box.top < innerHeight;
    if (isSeen && !image.isLoading && Date.now() >= (image.nextAt ?? 0)) loadLivePicture(image);
  }
}, 500);
</script>
"""
# Chrome makes a picture of a window of 3200 pixels smaller before it compresses it.
SCREEN_SIDE_BY_SIZE: dict[ScreenSize, int] = {
    ScreenSize.SMALL: 960,
    ScreenSize.FULL: 1600,
}
# The server answers when the page or the mouse of the AI has changed, or after 5 s without news. A
# window that looks away ends its question, and the pictures of the tab stop 2 s later.
EMPTY_TAB_URL = 'about:blank'
# 500 MB, a video for a site.
GIVEN_FILE_SIZE_LIMIT = 1024 * 1024 * 500
HAND_MODES: frozenset[ScreenMode] = frozenset({
    ScreenMode.DRIVEN,
    ScreenMode.FINISHING,
})
RECENT_COMMANDS_FILE = 'recent-commands.json'
TABLE_COLUMNS_FILE = 'table-columns.json'
# The window alone knows whether a column of the usual ones fits it: '@media' of theme.css.
COLUMN_CHOICE_HANDLER = """(event) => {
  const item = event.target.closest('.q-item');
  const isSeen = (part) => getComputedStyle(item.querySelector(part)).display !== 'none';
  emit([isSeen('.column-mark'), isSeen('.column-room')]);
}"""
ACCENTS_PATTERN = '[\u0300-\u036f]'
# NFKD takes 'ü' apart and leaves 'ı' of Turkish and 'đ' of Vietnamese whole.
PLAIN_LETTERS: dict[int, str] = str.maketrans({'ı': 'i', 'đ': 'd'})
# Chinese and Japanese have no spaces between words: '导入cookie' is '导入' and 'cookie'.
JOINED_SIGN_PATTERN = '[々\u3040-\u30ff\u3400-\u9fff]'
JOINED_PARTS_PATTERN = rf'{JOINED_SIGN_PATTERN}|(?:(?!{JOINED_SIGN_PATTERN}).)+'
JOINED_PARTICLES: frozenset[str] = frozenset('をのにでがはと的')
DEVELOPER_PARTS: frozenset[str] = frozenset({'api', 'agent-files', 'folders', 'paths'})
PALETTE_WORDS: dict[str, str] = {
    'open': 'start open run launch',
    'show': 'show window open focus front',
    'stop': 'stop close end',
    'restart': 'restart reload again',
    'edit': 'settings edit change rename name color tags notes',
    'check': 'check test detect what sites see',
    'history': 'history starts log changes',
    'start_headless': 'start open run hidden headless background',
    'ai_task': 'ai task automation agent do robot',
    'warm_up': 'warm up schedule search youtube',
    'proxy': 'proxy ip country location change replace',
    'renew_ip': 'ip change rotate another address',
    'connect': 'connect script code api playwright python automation agent',
    'cookies': 'cookies import export session login accounts',
    'logins': 'logins passwords 2fa code two factor authenticator otp passkey',
    'code': '2fa code two factor authenticator otp login copy',
    'sign-in': 'sign in log in login password open site',
    'add-login': 'add new login password account 2fa key qr',
    'import-logins': 'import logins passwords csv chrome bitwarden google authenticator',
    'recovery': 'recovery password master forgot lock logins another computer',
    'visits': 'import browsing history visits',
    'export': 'export save move backup file logins cookies computer',
    'fingerprint': 'fingerprint device identity new change',
    'reset': 'reset clear clean wipe delete cookies cache',
    'clone': 'clone copy duplicate',
    'template': 'save template preset settings',
    'keep': 'keep save one time throwaway',
    'delete': 'delete remove erase',
    'cdp': 'copy cdp address port websocket',
    'new-profile': 'new create add profile account browser',
    'one-time': 'one time temporary throwaway disposable incognito private clean profile browser',
    'several-profiles': 'new create add several many bulk template profiles accounts',
    'bookmarks': 'shared bookmarks links sites favorites',
    'list': 'list table all profiles',
    'wall': 'wall grid live pictures screens running',
    'warm-ups': 'warm up schedule plan calendar timer automatic traffic',
    'import-profiles': (
        'import add bring move profiles accounts excel csv table file folder logins computer '
        'dolphin anty adspower octo gologin multilogin morelogin vision undetectable'
    ),
    'trash': (
        'trash bin deleted removed profiles logins passkeys tasks results restore undo recover'
    ),
    'stop-all': 'stop close all everything browsers',
    'add-proxies': (
        'add import paste new proxy list vpn link subscription vless vmess trojan shadowsocks '
        'hysteria wireguard'
    ),
    'check-proxies': 'check test proxy working dead',
    'new-task': 'new create task ai automation agent',
    'edit-task': 'edit change rename task',
    'task-notes': 'experience memory remembers knows learned task',
    'share-task': 'share send export file task',
    'import-task': 'import open task automation shared file',
    'config': 'import export backup save transfer move settings proxies tasks computer file',
    'save-table': 'save download export csv excel table list profiles',
    'columns': 'columns table width size reset show hide',
    'arrange-windows': 'arrange order tile grid windows',
    'help': 'help support guide manual question how docs telegram contact',
    'news': 'news what is new changelog version release update',
    'report': 'report problem bug complaint support doctor broken does not work',
    'agents': (
        'ai agent claude code codex cursor opencode gemini desktop vs code mcp connect automation'
    ),
    'quit': 'quit exit close app',
    'theme': 'theme dark light night black white colors look',
    'profiles': 'profiles accounts browsers',
    'proxies': 'proxies proxy vpn ip servers',
    'extensions': 'extensions addons plugins wallet chrome web store update',
    'extension': 'extension addon plugin',
    'tasks': 'ai automation tasks agent robot results',
    'settings': 'settings options preferences language theme update tabs start page',
    'own-ip': 'own real ip address without proxy never kill switch',
    'webhook': 'webhook messages notify notifications slack discord n8n',
    'ai': 'connect ai model key api openai openrouter gemini ollama',
    'phone-numbers': 'phone numbers sms code 5sim',
    'agent-files': 'ai agents files folders network router',
    'browsers': 'browser abs google chrome chromium',
    'api': 'api scripts token port python curl developers',
    'folders': 'folder data path disk developers',
    'paths': 'path binary own build abs google chrome developers',
    'logs': 'logs errors problems debug',
    'task': 'task ai automation',
}
ARRANGE_WINDOWS_NOTE = 'Open the windows of two profiles to arrange them'
# 'delete' and Enter in the palette hit the first profile of the alphabet.
ASKED_EVENTS: frozenset[str] = frozenset({'restart', 'renew_ip', 'delete'})
PALETTE_THEMES: dict[GuiTheme, str] = {
    GuiTheme.DARK: 'Dark theme',
    GuiTheme.LIGHT: 'Light theme',
    GuiTheme.SYSTEM: 'Theme of the system',
}
# Ctrl+K in a text field of macOS deletes the rest of the line. A fast hand types before the field
# is on the screen: the letters wait for it, or 'n' would open a new profile. A text goes to the
# clipboard only while the page handles a key or a click, an answer of the server comes too late.
PALETTE_SCRIPT = """
<script>
(() => {
  let early = null;
  let timer = null;
  window.addEventListener('keydown', (event) => {
    const isAsked = navigator.platform.startsWith('Mac') ? event.metaKey : event.ctrlKey;
    if (event.code === 'KeyK' && isAsked && !event.altKey && !event.shiftKey) {
      event.preventDefault();
      const isOpen = Boolean(document.querySelector('.palette'));
      if (event.repeat || (!isOpen && document.querySelector('.q-dialog'))) return;
      early = isOpen ? null : '';
      clearTimeout(timer);
      timer = setTimeout(() => { early = null; }, 2000);
      emitEvent('toggle_palette');
    } else if (early !== null && !event.metaKey && !event.ctrlKey) {
      event.preventDefault();
      event.stopImmediatePropagation();
      if (event.key.length === 1) early += event.key;
    } else if (event.key === 'Enter' && event.target.matches('.palette input')) {
      document.querySelector('.palette-row.chosen:is([data-copy], [data-code-login])')?.click();
    }
  }, true);
  document.addEventListener('focusin', (event) => {
    if (!event.target.matches('.palette input')) return;
    if (early) {
      event.target.value = early;
      event.target.dispatchEvent(new Event('input', {bubbles: true}));
    }
    early = null;
  });
})();
</script>
"""
PROFILE_COLOR_TITLE_BY_NAME: dict[str, str] = {
    'teal': 'Teal',
    'orange': 'Orange',
    'violet': 'Violet',
    'green': 'Green',
    'pink': 'Pink',
    'blue': 'Blue',
    'yellow': 'Yellow',
    'red': 'Red',
    'brown': 'Brown',
    'gray': 'Gray',
    'none': 'No color',
}
HISTORY_HINT = 'What sites saw at each start. After a change they often ask to confirm a login.'
HISTORY_EMPTY_TEXT = 'The history begins with the next start of this profile.'
HISTORY_NO_END_TITLE = 'The app or the script quit before the browser closed.'
HISTORY_TEXT_BY_EVENT: dict[HistoryEventKind, str] = {
    HistoryEventKind.EXIT_CHANGED: 'The IP changed while the browser was open',
    HistoryEventKind.RESET: 'Browser data deleted: cookies, logins and tabs',
}
HISTORY_CELL_BY_CODE: dict[HistoryChangeCode, str] = {
    HistoryChangeCode.COUNTRY: 'exit_changes',
    HistoryChangeCode.OWN_IP: 'exit_changes',
    HistoryChangeCode.PROXY: 'exit_changes',
    HistoryChangeCode.DEVICE: 'device_changes',
    HistoryChangeCode.FINGERPRINT: 'device_changes',
    HistoryChangeCode.BROWSER: 'browser_changes',
    HistoryChangeCode.WINDOW: 'browser_changes',
    HistoryChangeCode.EXTENSIONS: 'extension_changes',
}
START_PAGE_TITLE_BY_KIND: dict[StartPageKind, str] = {
    StartPageKind.PROFILE: 'Profile page',
    StartPageKind.NEW_TAB: 'New tab',
    StartPageKind.ADDRESSES: 'My pages',
}
START_PAGE_HINT_BY_KIND: dict[StartPageKind, str] = {
    StartPageKind.PROFILE: 'What sites see of the profile. No site can read this page.',
    StartPageKind.NEW_TAB: 'The new tab page of the browser.',
    StartPageKind.ADDRESSES: 'One address on each line. Without one the profile page opens.',
}
API_LOCAL_TEXT = 'The local API runs on port {port}, only for programs on this computer.'
API_TOKEN_TEXT = 'The local API runs on port {port}, with the X-Token header.'
START_PAGE_ORDER_HINT = 'Saved tabs and the start pages of a profile come first.'
START_NOTE_TONES: tuple[str, ...] = ('bad', 'warn', 'ok', 'hint')
START_READY_TITLE = 'Ready to use'
START_READY_TEXT = 'The proxy works.'
START_SAME_TEXT = 'Sites see the same IP, place and device as last time.'
START_FIRST_TEXT = 'This is the first start of this profile.'
START_OWN_NOTE = SummaryNote(
    title='Ready to use, without a proxy',
    text='Sites see your real IP and place, as in your usual browser.',
)
START_VANISH_NOTE = SummaryNote(
    title='This profile vanishes when you close it',
    text='To keep it, press Keep beside its name in the ABS app.',
)
START_DEAD_NOTE = SummaryNote(
    title='The proxy does not work',
    text='Pages will not load until it does. Check it or pick another proxy in the ABS app.',
    tone='bad',
)
START_SILENT_NOTE = SummaryNote(
    title='The proxy stopped answering',
    text='Pages do not load now. Wait for it or check it in the ABS app.',
    tone='bad',
)
START_WEBRTC_NOTE = SummaryNote(
    title='Sites can see your real IP',
    text=(
        'WebRTC (video calls) goes past the proxy. Pick “Only through the proxy” in the ABS app, '
        'then start the profile again.'
    ),
    tone='bad',
)
START_IP_CHANGES_NOTE = SummaryNote(
    title='The IP changes all the time',
    text='The proxy gives another IP with each request. Sites end logins for that.',
    tone='warn',
)
START_DATA_CENTER_NOTE = SummaryNote(
    title='Data center IP',
    text='Some sites trust it less than a home IP.',
    tone='warn',
)
START_EXIT_TEXT = 'Last time {place}, {ip}. Sites may ask you to confirm the login.'
START_OPEN_EXIT_TEXT = 'At the start {place}, {ip}. Sites may ask you to confirm the login.'
START_RESTART_TEXT = 'Start the profile again to fix this.'
START_CHANGE_NOTE_BY_CODE: dict[HistoryChangeCode, SummaryNote] = {
    HistoryChangeCode.OWN_IP: SummaryNote(
        title='No proxy this time',
        text='Sites see your real IP. Last time {place}, {ip}.',
        tone='warn',
    ),
    HistoryChangeCode.PROXY: SummaryNote(
        title='With a proxy now',
        text='Last time sites saw your real IP.',
        tone='warn',
    ),
    HistoryChangeCode.DEVICE: SummaryNote(
        title='Another device',
        text='Last time {before}. Sites may ask you to confirm the login.',
        tone='warn',
    ),
    HistoryChangeCode.FINGERPRINT: SummaryNote(
        title='New fingerprint',
        text='Sites may take this profile for a new visitor and ask you to confirm the login.',
        tone='warn',
    ),
    HistoryChangeCode.BROWSER: SummaryNote(
        title='Another browser',
        text='Last time {before}.',
        tone='warn',
    ),
    HistoryChangeCode.WINDOW: SummaryNote(
        title='Another screen',
        text='Sites see the screen of this computer. Last time the browser had no window.',
        tone='warn',
    ),
    HistoryChangeCode.EXTENSIONS: SummaryNote(
        title='Other extensions',
        text='Last time {before}.',
        tone='warn',
    ),
}
COOKIES_READ_TEXT = (
    'The browser starts for a moment without a window. It opens no site and sends nothing to the '
    'network.'
)
COOKIES_SECRET_TEXT = (
    'Cookies are logins: whoever has them is in your accounts. Keep the file like a password and '
    'delete it after use.'
)
COOKIE_FORMAT_TITLE_BY_NAME: dict[CookieFormat, str] = {
    CookieFormat.JSON: 'JSON',
    CookieFormat.PLAYWRIGHT: 'Playwright',
    CookieFormat.NETSCAPE: 'cookies.txt',
}
COOKIE_FORMAT_HINT_BY_NAME: dict[CookieFormat, str] = {
    CookieFormat.JSON: (
        'For Cookie-Editor, EditThisCookie and most other browsers. Keeps everything.'
    ),
    CookieFormat.PLAYWRIGHT: 'For storage_state of a script. It has no localStorage.',
    CookieFormat.NETSCAPE: (
        'For curl, wget and yt-dlp. It has no SameSite: take JSON to move a login.'
    ),
}
PROFILE_COUNT_ERROR = 'Write a number from 1 to 500.'
IMPORT_STOPS_TEXT = 'An import into {title} is not finished. Quitting stops it.'
IMPORTS_STOP_TEXT = 'An import into {count} profiles is not finished. Quitting stops it.'
COOKIE_SITE_ERROR = 'The profile has no cookies of this site.'
COOKIE_FILE_SIZE_LIMIT = 50_000_000
COOKIE_FILE_SIZE_ERROR = 'The file is over 50 MB. Export only the sites that you need.'
COOKIE_FOLDER_ERROR = 'This is a folder: drop the file with the cookies.'
COOKIES_PLACEHOLDER = 'Paste cookies here or drop a file'
COOKIES_HINT = (
    'JSON of Cookie-Editor or EditThisCookie, a Playwright storage state, or cookies.txt.'
)
OLD_COOKIES_TEXT = (
    '{profile} has cookies of {sites} already. The same ones are replaced, so its login there '
    'changes.'
)
DELETE_OLD_COOKIES_HINT = 'Turn it on when a site still shows the old login.'
OLD_COOKIES_KEPT_TEXT = '{profile} keeps the cookies it had.'
RELOAD_TABS_TEXT = 'Reload its open tabs to use them.'
UNKNOWN_ERROR_TEXT = (
    'An error that the app does not know: {reason}. Logs under ABS has its details.'
)
REPORT_TITLE = 'Problem report'
REPORT_BUTTON_TITLE = f'{REPORT_TITLE}…'
REPORT_WAIT_TEXT = 'ABS starts once without a window, this takes some seconds.'
REPORT_HIDDEN_TEXT = (
    'This is the whole report, the app sends it to nobody. Names of profiles, logins, proxies, IPs '
    'and your folders are not in it.'
)
REPORT_NEXT_TEXT = 'Copy it, add what went wrong and send it to us:'
MOVED_LOGIN_TEXT = (
    'Sites see this login from another device and IP and can ask to confirm it. A proxy in the old '
    'country helps.'
)
OWN_IP_LOGIN_TEXT = (
    '{profile} has no proxy: sites will see this login from the IP of this computer.'
)
# Workaround: NiceGUI drops a text over 1 MB from a field without an error, a file has no limit.
COOKIE_PASTE_HANDLER = """(event) => {
  const text = event.clipboardData.getData('text');
  if (text.length < 200000) return;
  event.preventDefault();
  getElement(UPLOAD_ID).$refs.qRef.addFiles([new File([text], 'cookies.txt')]);
}"""
FILE_DROP_HANDLER = """(event) => {
  const files = event.dataTransfer.files;
  if (!files.length) return;
  event.preventDefault();
  const first = [...event.dataTransfer.items].find((item) => item.kind === 'file');
  if (first?.webkitGetAsEntry()?.isDirectory) return emit('');
  if (files.length > 1) emit(files[0].name);
  getElement(UPLOAD_ID).$refs.qRef.addFiles(files);
}"""
VISIT_FILE_SIZE_ERROR = (
    'The file is over 500 MB. Unpack the archive and choose only the file with the history.'
)
VISIT_FILE_LOST_ERROR = (
    'The file did not arrive. Close the browser that it belongs to, check the free space of the '
    'disk and try again.'
)
VISITS_HINT = (
    'The pages come up in the address bar and on the history page of the browser. Sites cannot '
    'read them: they know you by your cookies.'
)
VISITS_OPEN_TEXT = 'An open browser keeps its history file to itself. Close it for the import.'
OLD_VISITS_TEXT = 'Left out: {number} older than 90 days. The browser keeps nothing older.'
WRONG_VISITS_TEXT = 'Left out: {number} without a web address or a right time.'
KNOWN_VISITS_TEXT = 'Already there: {visits}.'
FILE_PICK_HANDLER = '() => getElement(UPLOAD_ID).$refs.qRef.pickFiles()'
UPLOAD_RESET_HANDLER = '() => getElement(UPLOAD_ID).$refs.qRef.reset()'

WARM_UP_HINT = (
    'The browser searches, reads sites and watches videos by itself. Cookies and history stay in '
    'the profile.'
)
WARM_UP_NEW_TEXT = '{profile} is new and empty. A warm-up gives it cookies and history.'
WARM_UP_NEW_ONES_TEXT = (
    'Created {count} profiles. They are empty, a warm-up gives them cookies and history.'
)
WARM_UP_OPEN_TEXT = (
    'A warm-up opens the browser itself and closes it at the end. Close this one first.'
)
# Sites, Google and YouTube sent 164, 251 and 308 MB to three profiles in 10 minutes, and
# 115 and 135 MB to two without videos.
WARM_UP_MB_PER_MINUTE = 25
WARM_UP_MB_WITHOUT_VIDEOS = 13
DEED_TEXT_BY_VERB: dict[str, str] = {
    'Searched': 'Searched {text}',
    'Read': 'Read {text}',
    'Watched': 'Watched {text}',
}
WARM_UP_NO_PROXY_TEXT = 'Yours: the profile has no proxy'
WARM_UP_NO_PROXIES_TEXT = 'Yours: these profiles have no proxy'
WARM_UP_NEW_EXIT_TEXT = 'Known after the first check of the proxy'
WARM_UP_EXITS_TEXT = 'Each profile has its own: {counts}'
WARM_UP_LOGIN_TEXT = (
    'This profile is signed in to Google. The searches and videos will be in the history of that '
    'account.'
)
WARM_UP_LOGINS_TEXT = (
    '{names}: signed in to Google. The searches and videos will be in the history of those '
    'accounts.'
)
WARM_UP_WISHES_HINT = (
    'One per line, each takes about a minute. The profile adds them to its own.'
)
WARM_UP_NUMBER_ERROR = 'Write a number from 1 to {limit}.'
WARM_UP_LINES_ERROR = 'At most 50 lines.'
WARM_UP_LONG_ERROR = 'At most 200 characters in a line.'
WARM_UP_WAITS_TEXT = 'Warm-up waits for its turn'
WARM_UP_CHECK_TEXT = 'Checking the proxy…'
WARM_UP_CHECKS_TEXT = 'Checking the proxies: {checked_count} of {proxy_count}'
WARM_UP_BLOCKED_TEXT = 'Warm-up waits: close the browser first'
WARM_UP_STARTS_TEXT = 'Warm-up starts'
WARM_UPS_STOP_TEXT = 'Quitting ends the warm-up of {names}.'

CONFIG_WORDS = 'Settings, proxies and AI tasks in one file'
CONFIG_TEXT = (
    'Export the settings, AIs, proxies, AI tasks, lists and extensions into one file and import it '
    'in the app on another computer. The profiles and the runs of the tasks stay here.'
)
CONFIG_LOGINS_TEXT = (
    'Profiles with their logins go into a file of their own: select them on the Profiles page and '
    'choose Export with logins… under More. Import… here takes that file too.'
)
CONFIG_EXPORT_TEXT = (
    'The file has the passwords of your proxies, the keys of your AIs and all of your lists.'
)
CONFIG_PASSWORD_TEXT = (
    'It is the password that the export asked for. If you have lost it, export the file again.'
)
CONFIG_FILE_SIZE_LIMIT = 500_000_000
CONFIG_FILE_SIZE_ERROR = 'The file is over 500 MB: this is no export of the app.'
TRANSFER_FILE_SIZE_LIMIT = 100_000_000_000
EXPORT_LOGINS_TEXT = (
    'Take the file to another computer with Windows, macOS or Linux. It has the cookies, the data '
    'of sites, extensions, history, tabs, proxy, device and 2FA keys.'
)
EXPORT_LOGINS_SITES_TEXT = (
    'Sites can notice another system or graphics card and ask you to confirm the login.'
)
EXPORT_LOGINS_SECRET_TEXT = 'Whoever has the file and its password gets into your accounts.'
EXPORT_PASSWORD_HINT = 'Nobody can open the file without the password, and nobody can restore it.'
EXPORT_READY_TEXT = (
    'On the other computer open Settings, choose Import… under Another computer and pick this file.'
)
EXPORT_OPEN_TEXT = 'Close these profiles first: {names}'
EXPORT_ONE_TIME_TEXT = '{names} vanish when they close. Press Keep beside their names first.'
IMPORT_LOGINS_TEXT = (
    'The profiles of the file come with their logins, those that are here stay as they are. Import '
    'only a file that you trust: its extensions see every page.'
)
OTHER_SYSTEM_TEXT = (
    'The file comes from a computer with another system. Sites can notice the change and ask you '
    'to confirm the login.'
)
TWO_COMPUTERS_TEXT = 'Use a profile on one computer at a time: sites see two at once.'
CONFIG_IMPORT_TEXT = (
    'Import only a file that you have exported yourself. Its settings replace those here, the rest '
    'is added. Proxies and tasks that you have imported from the same computer before are replaced.'
)
CONFIG_PLANS_TITLE = 'Start the tasks by their schedule on this computer too'
CONFIG_PROFILES_TEXT = 'Choose profiles of this computer in these tasks: {titles}'
CONFIG_BACKUP_TEXT = 'What was here before is in {path}, you can import it too.'
SHARE_TEXT = (
    'Another person adds it with “Import a task…” and gets the same task. Your keys, proxies '
    'and profiles stay here.'
)
SHARE_EXPERIENCE_HINT = (
    'Your rules for all tasks, what the AI remembers about the task and its sites, and the steps '
    'of the last good run.'
)
SHARE_VALUES_TITLE = 'With its values and lists: {names}'
SHARE_VALUES_WARNING = 'Accounts and passwords in them go to the other person too.'
SHARE_PREVIEW_TEXT = 'This is what the other person reads:'
SHARE_LONG_CODE_TEXT = (
    'Download the file and send it: this one has {count} letters, many messengers cut such a text.'
)
# Trap: Telegram splits a text over 4096 letters into two messages, 'abs-aut…' and '…x4Kz'.
SHARE_CODE_LIMIT = 4000
SHARED_TASK_PLACEHOLDER = 'Paste the task here: abs-automation:…'
SHARED_TASK_WARNING = (
    'Import it only from a person you trust: the AI does what this text says, with your values.'
)
SHARED_TASK_SIZE_LIMIT = 20_000_000
SHARED_TASK_SIZE_ERROR = 'The file is over 20 MB: this is no task.'
RESULT_FORMAT_TITLES: dict[ResultFormat, str] = {
    ResultFormat.CSV: 'CSV',
    ResultFormat.EXCEL: 'Excel',
    ResultFormat.JSON: 'JSON',
    ResultFormat.LINES: 'Lines',
}
RESULT_FORMAT_HINT_BY_NAME: dict[ResultFormat, str] = {
    ResultFormat.CSV: 'A table for any program, with commas between the cells.',
    ResultFormat.EXCEL: 'For Excel, Numbers and Google Sheets. Long numbers stay as they are.',
    ResultFormat.JSON: 'For a script, one object per run.',
    ResultFormat.LINES: 'One run per line without titles, such as email:password.',
}
RESULT_MEDIA_TYPE_BY_FORMAT: dict[ResultFormat, str] = {
    ResultFormat.CSV: 'text/csv',
    ResultFormat.EXCEL: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    ResultFormat.JSON: 'application/json',
    ResultFormat.LINES: 'text/plain',
}
RESULT_SEPARATOR_TITLES: dict[str, str] = {
    ':': ':',
    ';': ';',
    ',': ',',
    '|': '|',
    '\t': 'Tab',
}
RESULT_FIELDS_HINT = 'They go into the file in the order in which you press them.'
RARE_RESULT_FIELDS = frozenset({'used', 'cost', 'duration'})
RESULT_ROWS_HINT = 'Select runs in the table to export only these.'
RESULT_SECRET_TEXT = 'The file has the passwords in plain text.'
EXTENSION_FILE_SIZE_LIMIT = 100_000_000
EXTENSION_FILE_SIZE_ERROR = 'The file is over 100 MB. Unpack it and write the path of its folder.'
EXTENSION_FOLDER_ERROR = 'A folder cannot be dropped here: write its path or drop a .zip of it.'
EXTENSION_PLACE_TEXT = (
    'Or paste its link in the Chrome Web Store, or the path of its folder on this computer.'
)
EXTENSION_ICON_SIZE_LIMIT = 200_000
EXTENSION_ICON_TYPE_BY_SUFFIX: dict[str, str] = {
    '.png': 'image/png',
    '.svg': 'image/svg+xml',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.webp': 'image/webp',
    '.gif': 'image/gif',
}
EXTENSIONS_PAGE_HINT = (
    'Each extension is here once. Every profile keeps its own data in it, such as a wallet or a '
    'login.'
)
EXTENSION_DROP_HINT = 'A .zip or .crx file can be dropped anywhere on this page.'
EXTENSION_PLACE_TITLES: dict[str, str] = {
    'all': 'Every profile',
    'tags': 'By tag',
    'profiles': 'Chosen profiles',
    'none': 'No profile',
}
VISIBLE_EXTENSION_TEXT = (
    'Any site can see this extension. In several profiles it can link them.'
)
STORE_WINDOW_TEXT = (
    'Find an extension in the window that opens and press “Add to Chrome” there. The window closes '
    'by itself, then you choose where the extension loads.'
)
STORE_WINDOW_HINT = 'The window works without your profiles and without a proxy.'
# Each id is from the site of its author: a fake wallet in the store takes the money.
EXTENSION_SHELF: tuple[ShelfEntry, ...] = (
    ShelfEntry(
        extension_id='ddkjiahejlhfcafbddmgiahcphecmpfh',
        title='uBlock Origin Lite',
        text='Blocks ads',
        icon='sym_o_block',
    ),
    ShelfEntry(
        extension_id='nngceckbapebfimnlniiiahkandclblb',
        title='Bitwarden',
        text='Keeps passwords',
        icon='sym_o_key',
    ),
    ShelfEntry(
        extension_id='bhghoamapcdpbohphigoooaddinpkbai',
        title='Authenticator',
        text='Codes of two-step login',
        icon='sym_o_pin',
    ),
    ShelfEntry(
        extension_id='nkbihfbeogaeaoehlefnkodbefgpgknn',
        title='MetaMask',
        text='Crypto wallet',
        icon='sym_o_account_balance_wallet',
    ),
    ShelfEntry(
        extension_id='bfnaelmomeimhlpmgjnjophhpkkoljpa',
        title='Phantom',
        text='Crypto wallet',
        icon='sym_o_account_balance_wallet',
    ),
    ShelfEntry(
        extension_id='hlkenndednhfkekhgcdicdfddnkalmdm',
        title='Cookie-Editor',
        text='Shows and changes cookies',
        icon='sym_o_cookie',
    ),
    ShelfEntry(
        extension_id='cofdbpoegempjloogbagkncekinflcnj',
        title='DeepL',
        text='Translates pages',
        icon='sym_o_translate',
    ),
    ShelfEntry(
        extension_id='eimadpbcbfnmbkopoojfekhnkhdbieeh',
        title='Dark Reader',
        text='Dark theme for every site',
        icon='sym_o_dark_mode',
    ),
)
EXTENSION_LINK_TEXT = 'Or paste its link in the Chrome Web Store.'
EXTENSION_LINK_ERROR = 'This is not a link of an extension in the Chrome Web Store.'
REMOTE_EXTENSION_FOLDER_ERROR = 'A folder cannot be dropped here: drop a .zip of it.'
EXTENSIONS_HINT = (
    'Checked ones load in this profile. A site can notice an extension that changes its pages.'
)
EXTENSION_TRUST_TEXT = (
    'An extension sees everything in its profile. Take it from its author or the Chrome Web Store.'
)
UNSIGNED_EXTENSION_TEXT = (
    'A .zip or a folder has no signature: nothing shows that the author made it. The new version '
    'gets the data of this extension in every profile.'
)
EXTENSION_TEXT_BY_PERMISSION: dict[str, str] = {
    EXTENSION_PROXY_PERMISSION: (
        'It can switch the proxy off. ABS does not let it, Google Chrome and Chromium do.'
    ),
    EXTENSION_WEBRTC_PERMISSION: (
        'It can open WebRTC past the proxy and show your real IP. ABS does not let it, Google '
        'Chrome and Chromium do.'
    ),
}
EXTENSION_LEAK_TEXT = (
    'This browser lets any extension open WebRTC past the proxy and see your real IP. ABS does not.'
)
EXTENSION_NOTE_BY_PERMISSION: dict[str, str] = {
    EXTENSION_PROXY_PERMISSION: 'It can switch the proxy off.',
    EXTENSION_WEBRTC_PERMISSION: 'It can open WebRTC past the proxy.',
}
MANIFEST_V2_TEXT = 'It has the old Manifest V2: only ABS loads it.'
OLDER_EXTENSION_TEXT = (
    'The file is older: {new_version}. An older version may not read the data of {old_version}.'
)
MISSING_FOLDER_NOTE = 'Its folder is gone: add it again or take it out.'
EXTENSIONS_FOLDER_HINT = (
    'Each profile without a choice of its own loads the extensions from that folder.'
)
DELETE_EXTENSION_TEXT = (
    'It {users}.\nWhat it saved in the profiles, such as a wallet or a login, can be lost.'
)
SHARED_EXTENSION_HINT = 'New profiles load it too.'
EXAMPLE_TASK_ID = 'c81e728d'
EXAMPLE_TASK_TITLE = 'Check the balance'
TASK_SCRIPT_HINT = (
    'It starts the task with its own profiles and values. Give others with profiles and values: '
    'the task here stays as it is.'
)
TASK_SCRIPT_BY_CLIENT: dict[str, ScriptExample] = {
    'Python': ScriptExample(
        language='python',
        code="""\
# pip install antidetect
import asyncio

from antidetect import AiTasks


async def main():
    async with AiTasks('http://127.0.0.1:8188') as ai:
        # Check the balance
        for run in await ai.start(task='c81e728d'):
            run = await ai.wait(run)
            print(run.profile, run.status, run.result)


asyncio.run(main())
""",
    ),
    'curl': ScriptExample(
        language='bash',
        code="""\
# Check the balance
curl -X POST http://127.0.0.1:8188/api/runs -H "X-Token: $ANTIDETECT_TOKEN" \\
  -H 'content-type: application/json' -d '{"task": "c81e728d"}'
# Take a run_id from the answer, wait for its end and see the result.
curl -H "X-Token: $ANTIDETECT_TOKEN" \\
  'http://127.0.0.1:8188/api/runs/<run_id>/wait?timeout_s=600'
""",
    ),
}
DRIVEN_STEP_HINT = 'The steps go on when you give the browser back.'
# Texts of the steps as the agent writes them: 'type lamp in textbox "Search" (Name) near: Shop'.
STEP_TITLE_BY_START: dict[str, str] = {
    r'^click [\w ]+? "(?P<name>.+?)"(?= \(| near: |$)': 'Clicked “{name}”',
    r'^click ': 'Clicked on the page',
    r'^type (?P<text>.+) in [\w ]+ "(?P<name>.+?)"(?= \(| near: |$)': (
        'Typed “{text}” into “{name}”'
    ),
    r'^type (?P<text>.+) in ': 'Typed “{text}”',
    r'^select (?P<text>.+) in ': 'Chose “{text}”',
    r'^upload (?P<text>.+) in ': 'Gave the site {text}',
    r'^open (?P<address>\S+)$': 'Opened {address}',
    r'^press (?P<key>\S+)$': 'Pressed {key}',
    r'^scroll up': 'Scrolled up',
    r'^scroll': 'Scrolled down',
    r'^find (?P<text>.+)$': 'Looked for “{text}” on the page',
    r'^look closer at [\w ]+? "(?P<name>.+?)"': 'Looked closer at “{name}”',
    r'^look closer at ': 'Looked closer at the page',
    r'^wait': 'Waited',
    r'^back$': 'Went back',
    r'^tab \d+$': 'Went to another tab',
    r'^dialog (accept|ok)': 'Pressed OK in the window of the site',
    r'^dialog dismiss': 'Pressed Cancel in the window of the site',
    r'^new number$': 'Took another phone number',
}
