"""Собирает из кода все тексты окна: по ним тесты сверяют словари languages/*.json."""
import ast
import re
from collections.abc import Iterable, Iterator
from functools import lru_cache
from pathlib import Path
from types import ModuleType
from typing import NamedTuple

import antidetect.ai.constants
import antidetect.constants
import antidetect.gui.constants
import antidetect.gui.login_texts
import antidetect.gui.slots
import antidetect.moving.constants
import antidetect.warm_up.constants
from antidetect.gui.constants import TEMPLATE_TEXT_PATTERN
from antidetect.gui.language import LANGUAGE
from antidetect.moving.constants import SOURCE_INFO_BY_KIND

PACKAGE_PATH = Path(antidetect.__file__).parent
GUI_PATH = PACKAGE_PATH / 'gui'

# Файлы окна, чьи тексты уходят в API, журнал или файлы и остаются английскими.
ENGLISH_FILES = frozenset({
    '__init__.py', 'agent_gate.py', 'ai_routes.py', 'api.py', 'api_constants.py', 'api_errors.py',
    'api_structures.py', 'app_routes.py', 'cdp_relay.py', 'changelog.py', 'constants.py',
    'guard.py', 'language.py', 'login_texts.py', 'mcp_routes.py', 'page_routes.py',
    'profile_routes.py', 'proxy_routes.py', 'slots.py', 'structures.py', 'warm_up_routes.py',
})
# Константы gui/constants.py, которых нет на экране, или они там как есть.
ENGLISH_CONSTANT_PATTERN = (
    r'.*_(SCRIPT|PATTERN|CSS|URL|HANDLER|COLOR|PREFIX|ENV|KEY|HTML|FIELDS?|EVENTS|DISABLE|CELLS)'
    r'|.*_(COMMAND|CSS|SCRIPT|LOOK|CELL|FIELD|OPENER)_BY_.*|LANGUAGES?_.*|[A-Z_]+_(LANGUAGES|TAGS)|QUASAR_.*|BRAND_.*'
    r'|EXAMPLE_(PROFILE|HEADLESS_TEXTS|BY_CLIENT)|CDP_ADDRESS|CHANGELOG_FILE|RECENT_COMMANDS_FILE|MIXED_.*|USUAL_PLACE'
    r'|SILENT_FAILURES|MODEL_ADVICE_STARTS|RUN_GROUP_BY_STATUS|START_NOTE_TONES'
    r'|SERVER_CLOCK_NAMES|BROWSER_ENDED_ERROR|CERTAIN_FINDINGS|RESULT_MEDIA_TYPE_BY_FORMAT'
    r'|MESSAGE_HINT|STICKY_TEMPLATE_PLACEHOLDER|PROXY_LINES_PLACEHOLDER|FINGERPRINT_CONFIG_PLACEHOLDER'
    r'|FIX_CHANGES_BY_NAME|DOCUMENT_ELEMENTS|MAC_MENU_NAME_BY_ACTION|(PLACE|SAID)_VALUES'
    r'|EXTENSION_ICON_TYPE_BY_SUFFIX'
)
# Имена, которые одинаковы на всех языках.
SAME_TEXTS = frozenset({
    '5sim', 'ABS', 'API', 'CSV', 'Canvas, WebGL', 'Chromium', 'Excel', 'Google Chrome', 'HTTP',
    'Host', 'Id', 'JSON', 'Linux', 'OpenRouter', 'Playwright', 'Telegram', 'Venice', 'WebRTC',
    'Windows', 'YouTube', 'cookies.txt', 'macOS',
})

# Вызовы, чьих строк на экране нет: стили, события, журнал, разбор текста и сам перевод.
QUIET_CALLS = frozenset({
    'BaseModel', 'CodeBlock', 'Field', 'JavaScript', 'Path', 'TypeVar', '_run', 'add_api_route',
    'add_body_html', 'add_head_html', 'add_resource', 'add_slot', 'bind_enabled_from',
    'bind_value', 'bind_visibility_from', 'classes', 'code', 'compile', 'count', 'debug',
    'default_props', 'element', 'emit', 'encode', 'endswith', 'evaluate', 'exception', 'findall',
    'fullmatch', 'get', 'getattr', 'html', 'info', 'isEnabledFor', 'match', 'on', 'open',
    'partition', 'pop', 'props', 'removeprefix', 'removesuffix', 'replace', 'rpartition',
    'run_javascript', 'run_method', 'say', 'say_columns', 'say_finished', 'say_template',
    'say_titles', 'search', 'setdefault', 'split', 'startswith', 'strftime', 'strip', 'style',
    'sub', 'warning',
})
SAY_CALLS = frozenset({'say', 'say_columns', 'say_finished', 'say_template', 'say_titles'})
QUIET_KEYWORDS = frozenset({
    'js_handler', 'language', 'look', 'media_type', 'tone', 'code', 'field_name', 'extra_props',
})

# Ошибки этих модулей ядра окно показывает через say_finished.
CORE_ERROR_FILES = (
    'abs_install.py', 'browser.py', 'browsing_history.py', 'cookie_files.py', 'cookie_jar.py',
    'exit_renewal.py', 'extension_files.py', 'launcher.py', 'login_files.py', 'login_trash.py', 'login_vault.py',
    'logins.py', 'manager.py', 'profile_check.py', 'profile_export.py', 'profile_import.py',
    'profile_list.py', 'profile_parts.py', 'proxy.py', 'qr_codes.py', 'sealed_file.py',
    'sign_in.py', 'sticky.py', 'store.py', 'structures.py', 'tunnel_engine.py', 'two_factor.py',
    'agents/connector.py', 'ai/agent.py', 'ai/catalog.py', 'ai/cells.py', 'ai/config_files.py',
    'ai/five_sim.py', 'ai/login_values.py', 'ai/model.py', 'ai/profile_maker.py',
    'gui/profile_form.py', 'gui/state.py', 'gui/task_form.py', 'moving/mover.py',
    'ai/service.py', 'ai/shared_tasks.py', 'ai/value_lists.py', 'ai/value_maker.py',
    'warm_up/structures.py',
)
# По этим вызовам и именам видно, что значение - предложение целиком.
SENTENCE_CALLS = frozenset({'say', 'say_finished', 'sentence', 'save_error'})
SENTENCE_NAME_ENDS = (
    'text', 'texts', 'hint', 'hints', 'note', 'notes', 'reason', 'reasons', 'problem', 'problems', 'changes', 'warnings',
    'sentences',
)
# Эти ошибки читает модель, драйвер или журнал.
ENGLISH_ERRORS = frozenset({'ActionError', 'PhoneLineError', 'PlaywrightError', 'StopAsyncIteration'})
# Функции ядра, чьи готовые предложения показывает окно.
CORE_FUNCTIONS: dict[str, tuple[str, ...]] = {
    'abs_install.py': ('describe_failure',),
    'browser.py': ('check_browser', '_find_value_problem'),
    'exit_renewal.py': ('forecast',),
    'history.py': ('_find_exit_change', '_find_window_change', '_find_extension_change'),
    'manager.py': ('install_chromium',),
    'profile_check.py': ('_find_value_problems', '_find_network_problems', '_find_exit'),
    'profile_export.py': ('_describe_export', '_write_profile'),
    'profile_import.py': ('_take_cookies', '_take_profile'),
    'sealed_file.py': ('generate_damage',),
    'sign_in.py': ('_generate_stop',),
    'sticky.py': (
        'describe_lifetime', 'report', '_generate_report', 'describe_exit', '_generate_warnings',
    ),
    'ai/agent.py': ('_check_limits', '_ask_verdict', '_find_doubt'),
    'ai/config_files.py': ('export', '_pack_extensions', '_take_lists', '_take_extensions'),
    'ai/model.py': ('_parse_failure', '_post'),
    'ai/phone_line.py': ('_generate_question', '_rent'),
    'ai/profile_maker.py': ('find_name_problem',),
    'ai/service.py': ('_generate_error_text', '_fail'),
    'ai/shared_tasks.py': (
        '_describe_missing_value', '_describe_lines', '_describe_sources', 'describe',
        'list_missing',
    ),
    'ai/start_planner.py': ('_start',),
    'ai/value_lists.py': ('find_problem',),
}
CORE_CONSTANT_PATTERN = (
    r'.*(_TEXTS?|_HINT|_WARNING|_REASON|_ANSWERS)'
    r'|.*_(TEXT|TITLE|ADVICE|WARNING|FAILURE|ERROR|PROBLEM)_BY_[A-Z_]+|WORDS_BY_[A-Z_]+'
    r'|PASSKEY_(?!FEATURE|WORKER_NAME|VALUE_TEXT|.*_ERROR).*'
)
# Эти константы ядра видят модель, командная строка, API или библиотека.
ENGLISH_CORE_CONSTANTS = frozenset({
    'ABS_COMMAND_HINT', 'ABS_FOLDER_HINT', 'ABS_OFFLINE_HINT', 'ABS_VERSION_HINT', 'ASKED_NAMES_TEXT',
    'BROWSER_SHORT_TITLE_BY_KIND', 'CDP_MISSING_NAME_HINT', 'CDP_NO_SCREENSHOT_TEXT',
    'CHANGED_LINES_TEXT', 'CLOSED_DATA_TEXT', 'CLOSED_FILE_TEXT', 'COMES_FROM_EXIT_HINT',
    'COMES_FROM_PC_HINT', 'DRIVER_ENDED_TEXT', 'ENGINE_COMMAND_HINT', 'EXIT_FAILURE_BY_STATUS', 'HIDDEN_PASSWORD_TEXT',
    'HINT_BY_FOREIGN_ARGUMENT', 'HTTP_IDENTITY_MISSING_HINT', 'HUMANIZE_MISSING_HINT',
    'LATER_WORDS_TEXT', 'LINK_TITLE_BY_SCHEME', 'LOOKS_TEXT', 'MISSING_EXECUTABLE_TEXT', 'MORE_LINES_TEXT',
    'NETWORK_WINDOW_TEXT', 'NO_INPUT_TEXT', 'ONLY_ABS_FINGERPRINT_TEXT', 'OPEN_HOST_HINT',
    'OWN_DEVICE_HINT', 'OWN_WINDOW_TEXT', 'PASSKEY_VALUE_TEXT', 'PLANNED_START_TEXT',
    'PLATFORM_TITLE_BY_NAME', 'PROXY_FORMATS_HINT', 'PROXY_FORMATS_TEXT', 'RARE_PC_HINT', 'SAME_LINES_TEXT',
    'SAVED_PROFILE_HINT', 'SILENT_SITE_TEXT', 'TOO_LONG_TEXT', 'TRASHED_PROFILE_HINT',
    'VISIBLE_PLATFORM_WARNING',
})
# Строки этих функций и ошибок до окна не доходят.
ENGLISH_CORE_TEXTS = frozenset({
    'Bearer {key}', 'HTTP {status}', 'no JSON object', 'nothing to add', 'No browser of a start.',
    'Invalid {value}', '{raw_code} {value} {reason}', '{country_code} {value}', '{name}: {value}',
    '{name}: {text}', '{error}. {PROXY_FORMATS_HINT}', '{problem} {UNREADABLE_IMPORT_TEXT}',
    '5sim: {value}',
    'The browser did not read a page in {read_timeout_s} seconds',
    'attach_humanize', 'User-Agent',
    'the person rents no number: ask for a number of their own',
    'the profile has no 2FA key for {host}, or several without the account of this task: ask the person for the code',
    'Stopped.', 'The number is too long', 'The message is cut',
})
# Ядро клеит эти тексты из частей: здесь то, что из них получается.
GLUED_TEXTS: dict[str, tuple[str, ...]] = {
    '{left_count} planned action{ending} left out: {change}': (
        '1 planned action left out: new page', '3 planned actions left out: new page',
    ),
    '{name} has no value{place}': (
        '{city} has no value', '{city} has no value in 2 of 5 runs',
    ),
    '{error}. {provider}{SESSION_LOGIN_REFUSED}': (
        'Shop refused the login with a session id: turn the sticky session off.',
    ),
    '{provider} keeps one exit IP for this profile{lifetime}.': (
        'Shop keeps one exit IP for this profile.',
        'Shop keeps one exit IP for this profile, up to 30 minutes.',
    ),
    'The exit IP changed: {ip} ({country_code}) → {ip_2} ({country_code_2}).{stop_text}': (
        'The exit IP changed: 203.0.113.7 (DE) → 198.51.100.4 (FR).',
        'The exit IP changed: 203.0.113.7 (DE) → 198.51.100.4 (FR). Pages are stopped.',
    ),
    '{neighbours} the same device on the same IP': (
        'Shop shows the same device on the same IP',
        '3 other profiles show the same device on the same IP',
    ),
    'Sites see your real {computer}': ('Sites see your real Mac', 'Sites see your real computer'),
    '{neighbours} it too, sites can link them.{cause}': (
        'Shop shows it too, sites can link them.',
        '3 other profiles show it too, sites can link them. If this account works, leave it: '
        'a new device can bring a login check.',
    ),
    'Not the same: {values}.{cause}': (
        'Not the same: time zone.',
        'Not the same: time zone. An unpacked extension can do that: Wallet.',
    ),
    'Sites can take them for one visitor.{cause}': ('Sites can take them for one visitor.',),
    ' {profile} keeps {ip}.': ('Shop keeps 203.0.113.7.',),
    'The link that changes the IP of {value} {reason}.': (
        'The link that changes the IP of modem does not answer.',
        'The link that changes the IP of modem answered 503.',
    ),
}
# Готовые слова, которые приходят от системы, из данных и из одиночных строк ядра.
SYSTEM_TEXTS = (
    'Permission denied', 'No such file or directory', 'No space left on device', 'File exists',
    'Read-only file system', 'Connection refused', 'Is a directory', 'Directory not empty',
    'Operation not permitted', 'timed out', '3 other profiles', 'Shop 1, Shop 2 and 7 more',
    '10 cores, 16 GB', 'Desktop', 'Laptop', 'Downloading', 'Unpacking',
    'Adding Widevine from Google Chrome', 'Waiting for another program that downloads ABS',
    'Mihomo does not start', 'Mihomo does not take this link', 'an unknown answer', 'no answer', 'GitHub: timed out', 'answered 503',
    'a length of codes', 'a period',
    'NAME', 'TASK', 'VALUES', 'made up by the AI', '… and 5 more', 'its address changed',
    'ABS was closed or the computer slept', 'Skipped shop.example: asks for a captcha',
    'The file price.pdf is downloaded', 'The file price.pdf is not downloaded: timed out',
    'The file price.pdf is not downloaded, the run has ended', 'Unknown error, see Logs.',
    'timed out. Try again.',
)

# Английское внутри перевода: ответ Google.
QUOTED_TEXTS = (
    'Your data is encrypted and cannot be exported',
)


class ShownText(NamedTuple):
    """Текст окна, место, где он написан, и образец в коде, из которого он получился."""
    text: str
    place: str
    source: str = ''


class CodeTexts:
    """Тексты одного файла: чистые строки и f-строки с именами подстановок."""

    def __init__(self, path: Path):
        self.path = path
        self.lines = path.read_text(encoding='utf-8').splitlines()
        self.tree = ast.parse('\n'.join(self.lines))
        self.parent_by_node = {
            child: node
            for node in ast.walk(self.tree)
            for child in ast.iter_child_nodes(node)
        }

    @staticmethod
    def _name_value(node: ast.expr) -> str:
        """Имя подстановки: 'head.version' -> 'version', 'len(names)' -> 'count'."""
        if isinstance(node, ast.Name):
            return node.id

        if isinstance(node, ast.Attribute):
            return node.attr

        if isinstance(node, ast.Call):
            called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, 'id', '')
            return {'len': 'count', 'join': 'names'}.get(called, 'value')

        return 'value'

    @classmethod
    def read_text(cls, node: ast.expr) -> str | None:
        """Текст строки или f-строки: f'Port {self.port} is busy' -> 'Port {port} is busy'."""
        if isinstance(node, ast.Constant):
            return node.value if isinstance(node.value, str) else None

        if not isinstance(node, ast.JoinedStr):
            return None

        text = ''
        source_by_name: dict[str, str] = {}
        for part in node.values:
            if isinstance(part, ast.Constant):
                text += part.value
                continue

            source = ast.unparse(part.value)
            name = base_name = cls._name_value(part.value)
            number = 1
            while source_by_name.setdefault(name, source) != source:
                number += 1
                name = f'{base_name}_{number}'
            text += f'{{{name}}}'

        # Имя значения в скобках, '{password}', - это одна подстановка.
        return re.sub(r'\{(\{\w+\})\}', r'\1', text)

    def _list_parents(self, node: ast.AST) -> Iterator[tuple[ast.AST, ast.AST]]:
        """Узел с его родителем, потом родитель со своим, до самого файла."""
        while node in self.parent_by_node:
            parent = self.parent_by_node[node]
            yield node, parent
            node = parent

    @staticmethod
    def get_call_name(node: ast.AST) -> str:
        """Имя вызванной функции: 'ui.label(…)' -> 'label'."""
        if not isinstance(node, ast.Call):
            return ''

        return node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, 'id', '')

    def list_strings(self, tree: ast.AST) -> Iterator[ast.expr]:
        """Строки кода без докстрингов и частей f-строк."""
        for node in ast.walk(tree):
            if self.read_text(node) is None:
                continue

            parent = self.parent_by_node[node]
            if not isinstance(parent, (ast.Expr, ast.JoinedStr, ast.FormattedValue)):
                yield node

    def _is_counted(self, node: ast.AST) -> bool:
        """Ключ с формой числа: {'{count} failed': 3} идёт в say() вместе с числом."""
        if not isinstance(node, ast.Constant) or '{count}' not in str(node.value):
            return False

        return isinstance(self.parent_by_node[node], ast.Dict)

    def list_said(self) -> Iterator[ShownText]:
        """Тексты внутри say(…), также оба текста 'a' if x else 'b' и текст в скобках [[…]]."""
        for node in ast.walk(self.tree):
            if self.get_call_name(node) != 'say' or not node.args:
                continue

            for string in ast.walk(node.args[0]):
                text = self.read_text(string)
                if text and isinstance(self.parent_by_node[string], (ast.Call, ast.IfExp)):
                    yield ShownText(text=text, place=f'{self.path.name}:{string.lineno}')
        for string in ast.walk(self.tree):
            if self._is_counted(string):
                yield ShownText(text=string.value, place=f'{self.path.name}:{string.lineno}')

    def _is_quiet(self, node: ast.AST) -> bool:
        """Строка, которой нет на экране, судя по месту в коде."""
        for child, parent in self._list_parents(node):
            if isinstance(parent, ast.Call) and child is not parent.func:
                if self.get_call_name(parent) in QUIET_CALLS:
                    return True

            if isinstance(parent, ast.keyword) and parent.arg in QUIET_KEYWORDS:
                return True

            if isinstance(parent, (ast.Compare, ast.Raise, ast.arguments)):
                return True

            if isinstance(parent, ast.Subscript) and child is parent.slice:
                return True

            if isinstance(parent, ast.AnnAssign) and child is parent.annotation:
                return True

            if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return child is parent.returns

        return False

    def list_unsaid(self) -> Iterator[ShownText]:
        """Строки, похожие на текст для человека, которые никто не переводит."""
        for string in self.list_strings(self.tree):
            text = self.read_text(string)
            place = f'{self.path.name}:{string.lineno}'
            # props('placeholder="Any tag"') - разметка, но подпись внутри читает человек.
            for title in re.findall(r'(?:placeholder|label|title|prefix|suffix)="([A-Z][^"]+)"', text):
                yield ShownText(text=title, place=place)

            words = re.sub(r'\{\w+\}', '', text)
            if not re.search(r'[A-Z][a-z]+|[^\W\d_]{2,}[.,:]? [^\W\d_]{2,}', words):
                continue

            if not self._is_quiet(string) and not self._is_counted(string):
                yield ShownText(text=text, place=place)

    def _is_sentence(self, node: ast.AST) -> bool:
        """Готовое предложение окна: say(…), Formatter.sentence(…) или значение по имени count_text."""
        if isinstance(node, ast.Call):
            return self.get_call_name(node) in SENTENCE_CALLS

        name = node.attr if isinstance(node, ast.Attribute) else getattr(node, 'id', '')

        return name.endswith(SENTENCE_NAME_ENDS)

    def list_glued(self) -> Iterator[ShownText]:
        """Предложения, склеенные пробелом: f'{count_text} {text}' и ' '.join(hints)."""
        for node in ast.walk(self.tree):
            glued: list[ast.AST] = []
            if isinstance(node, ast.JoinedStr):
                for before, space, after in zip(node.values, node.values[1:], node.values[2:], strict=False):
                    if isinstance(space, ast.Constant) and space.value == ' ':
                        glued += [before.value, after.value]
            elif isinstance(node, ast.Call) and ast.unparse(node.func) == "' '.join" and node.args:
                parts = [node.args[0], *getattr(node.args[0], 'elts', [])]
                glued = [part for part in parts if isinstance(part, (ast.Call, ast.Name))]
            if any(self._is_sentence(part) for part in glued):
                yield ShownText(text=ast.unparse(node), place=f'{self.path.name}:{node.lineno}')

    def list_unsaid_constants(self) -> Iterator[ShownText]:
        """Константы с текстом окна вне say(…): text здесь - имя константы."""
        shown = {text.place for text in list_constant_texts() if text.text not in SAME_TEXTS}
        for node in ast.walk(self.tree):
            if not isinstance(node, ast.Name) or node.id not in shown or isinstance(node.ctx, ast.Store):
                continue

            if isinstance(self.parent_by_node[node], ast.Compare):
                continue

            calls = {self.get_call_name(parent) for _, parent in self._list_parents(node)}
            if not calls & SAY_CALLS:
                yield ShownText(text=node.id, place=f'{self.path.name}:{node.lineno}')

    def list_raised(self) -> Iterator[ShownText]:
        """Тексты ошибок, которые код бросает."""
        for node in ast.walk(self.tree):
            if not isinstance(node, ast.Raise) or not isinstance(node.exc, ast.Call):
                continue

            name = self.get_call_name(node.exc)
            if name in ENGLISH_ERRORS:
                continue

            for string in self.list_strings(node.exc):
                parent = self.parent_by_node[string]
                text = self.read_text(string)
                if parent is node.exc or isinstance(parent, (ast.keyword, ast.IfExp)):
                    yield ShownText(text=text, place=f'{self.path.name}:{string.lineno}')

    def list_function_texts(self, names: tuple[str, ...]) -> Iterator[ShownText]:
        """Тексты нескольких функций ядра, без журнала и частей предложений."""
        for function in ast.walk(self.tree):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue

            if function.name not in names:
                continue

            for string in self.list_strings(function):
                text = self.read_text(string).strip()
                calls = [self.get_call_name(parent) for _, parent in self._list_parents(string)]
                if ' ' not in text or {'debug', 'info', 'warning', 'exception', 'get'} & set(calls):
                    continue

                yield ShownText(text=text, place=f'{self.path.name}:{string.lineno}')

    def list_entries(self) -> Iterator[ShownText]:
        """Заметки и вопросы запуска, которые пишет программа: RunEntry(kind=…, text='…')."""
        for node in ast.walk(self.tree):
            if self.get_call_name(node) != 'RunEntry':
                continue

            for keyword in node.keywords:
                text = self.read_text(keyword.value) if keyword.arg == 'text' else None
                if text:
                    yield ShownText(text=text, place=f'{self.path.name}:{node.lineno}')


def list_values(value: object) -> Iterator[str]:
    """Все строки значения: словарей, кортежей и наборов полей."""
    if isinstance(value, str):
        yield str(value)
    elif isinstance(value, dict):
        for item in value.values():
            yield from list_values(item)
    elif isinstance(value, (tuple, list, set, frozenset)):
        for item in value:
            yield from list_values(item)


def list_own_constants(module: ModuleType) -> Iterator[tuple[str, object]]:
    """Константы, которые модуль объявляет сам, без взятых из других."""
    tree = ast.parse(Path(module.__file__).read_text(encoding='utf-8'))
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, 'target', None)]
        for target in targets:
            if isinstance(target, ast.Name) and target.id.isupper():
                yield target.id, getattr(module, target.id)


def list_marked(template: str, place: str) -> Iterator[ShownText]:
    """Помеченные тексты шаблона: '<b>[[Stop]]</b>' -> 'Stop'."""
    for mark in re.finditer(TEMPLATE_TEXT_PATTERN, template):
        yield ShownText(text=mark['text'], place=place)


def list_template_texts() -> list[ShownText]:
    """Помеченные тексты в HTML и JavaScript окна."""
    shown: list[ShownText] = []
    for module in (antidetect.gui.constants, antidetect.gui.slots):
        for name, value in list_own_constants(module):
            for part in list_values(value):
                shown += list_marked(part, name)
    for file_name in ('start_page.html', 'start_page.js'):
        template = (GUI_PATH / file_name).read_text(encoding='utf-8')
        shown += list_marked(template, file_name)

    return shown


@lru_cache
def list_constant_texts() -> list[ShownText]:
    """Тексты констант окна и названия столбцов."""
    shown: list[ShownText] = []
    constants = [
        constant
        for module in (antidetect.gui.constants, antidetect.gui.login_texts)
        for constant in list_own_constants(module)
    ]
    for name, value in constants:
        if re.fullmatch(ENGLISH_CONSTANT_PATTERN, name):
            continue

        parts: Iterable[str] = list_values(value)
        if name == 'TASK_EXAMPLES':
            # Пример задачи уходит модели, на экране переводится только его название.
            parts = [example.title for example in value]
        elif name == 'EXTENSION_SHELF':
            # Названия расширений одинаковы на всех языках, переводится пояснение.
            parts = [entry.text for entry in value]
        elif name == 'RENEWED_KEYS_BY_TITLE':
            parts = value
        elif name.endswith('_COLUMNS'):
            parts = [column['label'] for column in value]
        shown += [
            ShownText(text=text, place=name)
            for text in parts
            if re.search(r'[^\W\d_]{2}', text)
            and not re.fullmatch(r'https://.*|[a-z]+(_[a-z]+)+|hint|bad|warn|ok|muted', text)
        ]
    for name, value in list_own_constants(antidetect.gui.slots):
        if isinstance(value, list):
            shown += [
                ShownText(text=column['label'], place=name)
                for column in value
                if column.get('label')
            ]
    for info in SOURCE_INFO_BY_KIND.values():
        shown += [
            ShownText(text=text, place='SOURCE_INFO_BY_KIND')
            for text in (info.need, *info.steps, info.note)
            if text
        ]

    return shown


def list_window_texts() -> list[ShownText]:
    """Тексты, которые окно отдаёт в say(): это ключи словарей."""
    shown: list[ShownText] = [*list_template_texts(), *list_constant_texts()]
    for path in sorted(GUI_PATH.glob('*.py')):
        shown += CodeTexts(path).list_said()

    return [text for text in shown if text.text not in SAME_TEXTS]


def fill_sample(text: str) -> tuple[str, ...]:
    """Готовые сообщения из образца: 'Port {port} is busy' -> 'Port 20 is busy'."""
    if text in GLUED_TEXTS:
        return GLUED_TEXTS[text]

    names = list(dict.fromkeys(re.findall(r'(?<!\{)\{(\w+)\}(?!\})', text)))
    for index, name in enumerate(names):
        text = text.replace(f'{{{name}}}', str(20 + index * 10))

    return (text.replace('{{', '{').replace('}}', '}'),)


def has_english_rest(text: str) -> bool:
    """Перевод обрывается на английском: 'Список Shop пропущен: it has 2FA keys and this file…'."""
    for quoted in QUOTED_TEXTS:
        text = text.replace(quoted, '')

    return bool(re.search(r'\b[a-z]{2,} [a-z]{2,} [a-z]{2,}\b', text))


def list_core_texts() -> list[ShownText]:
    """Готовые английские сообщения ядра, которые окно переводит через say_finished."""
    shown: list[ShownText] = []
    for file_name in CORE_ERROR_FILES:
        shown += CodeTexts(PACKAGE_PATH / file_name).list_raised()
    for file_name, functions in CORE_FUNCTIONS.items():
        shown += CodeTexts(PACKAGE_PATH / file_name).list_function_texts(functions)
    for path in sorted((PACKAGE_PATH / 'ai').glob('*.py')):
        shown += CodeTexts(path).list_entries()
    core_modules = (
        antidetect.constants, antidetect.ai.constants, antidetect.moving.constants,
        antidetect.warm_up.constants,
    )
    for module in core_modules:
        for name, value in list_own_constants(module):
            if re.fullmatch(CORE_CONSTANT_PATTERN, name) and name not in ENGLISH_CORE_CONSTANTS:
                shown += [
                    ShownText(text=LANGUAGE.hide_commands(text), place=name)
                    for text in list_values(value)
                ]
    shown += [
        ShownText(text=probe.reason, place='SCHEME_PROBE_BY_SCHEME')
        for probe in antidetect.constants.SCHEME_PROBE_BY_SCHEME.values()
    ]
    samples = [
        ShownText(text=sample, place=place, source=text)
        for text, place, _ in shown
        if text not in ENGLISH_CORE_TEXTS and text not in SAME_TEXTS
        for sample in fill_sample(text)
    ]
    samples += [ShownText(text=text, place='SYSTEM_TEXTS') for text in SYSTEM_TEXTS]

    return [text for text in samples if re.search(r'[^\W\d_]{2}', text.text)]
