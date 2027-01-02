import json
import re
from collections.abc import Iterator

import pytest

from antidetect.gui.constants import TEMPLATE_TEXT_PATTERN, TEXT_HINT_MARK
from antidetect.gui.language import LANGUAGE, say_finished
from tests.window_texts import (
    ENGLISH_FILES,
    GUI_PATH,
    CodeTexts,
    has_english_rest,
    list_core_texts,
    list_template_texts,
    list_window_texts,
)

WINDOW_FILES = sorted(path.name for path in GUI_PATH.glob('*.py') if path.name not in ENGLISH_FILES)
# Здесь английский хвост перевода видно по буквам.
OTHER_SCRIPT_LANGUAGES = frozenset({'ja', 'ko', 'ru', 'uk', 'zh-CN', 'zh-TW'})
OTHER_LANGUAGES = [code for code in LANGUAGE.title_by_code if code != 'en']
# Строки кода окна, похожие на текст, которые остаются английскими.
ENGLISH_TEXTS = frozenset({
    # Имена, которые одинаковы на всех языках.
    'WebRTC', 'Canvas, WebGL', 'Id', 'YouTube', 'Google Chrome', '{title} · Language',
    '{value} Windows, {mac_count} macOS. {value_2}',
    # Имя нового профиля и слова, которые уходят модели: это данные, а не окно.
    'Profile', 'One-time', 'Go on',
    # Хранится по-английски, переводится при показе.
    '{reason}. Try again.', 'Unknown error, see Logs under ABS.',
    # Куски ошибок и имён, по которым код ищет.
    ' does not work: ', 'Apple ?', 'Contents', 'MacOS', 'AppleInterfaceStyle', 'AppleLanguages',
    # Поле столбца таблицы Quasar.
    'headerClasses',
    # Примеры кода, ключа и пути.
    'JBSW Y3DP EHPK 3PXP', '~/Downloads/my-extension', ' -H "X-Token: $ANTIDETECT_TOKEN"',
    # Журнал, терминал и ответы сервера.
    'Port is busy: the app runs there already, or start it with --port', 'No such screenshot',
    'Profile not checked', 'Cookies not read', 'Extension not added', 'AI task not saved',
    'Browsing history not imported', 'Profiles not moved', 'Cache-Control', 'private, max-age=3600',
    'Cross-Origin-Resource-Policy',
    # Разметка, команды браузеру и поля таблиц.
    'title="{url}" target="_blank" rel="noopener noreferrer"', 'hint bad', 'hint warn',
    '<div class="change-section"><h3 class="{look}">{value}</h3><div>{notes_html}</div></div>',
    'runMethod({id}, "scrollTo", [{index}, "center"])', 'Page.getNavigationHistory',
    'emitEvent("{event_name}")', '{label: {value}, noCaps: true, handler: () => {script}}',
    'noCaps', 'rowsPerPage', 'sortBy', 'Page.captureScreenshot', 'optimizeForSpeed',
    'Browser.getWindowForTarget', 'Browser.setWindowBounds', 'Emulation.getScreenInfos', 'windowId',
    'windowState',
})
# Константы, которые проходят через say() не там, где взяты: в общей функции или строкой ниже.
SAID_LATER = frozenset({
    'ABS_UNSUPPORTED_ERROR', 'API_LOCAL_TEXT', 'API_TOKEN_TEXT', 'APP_CLOSED_TEXT',
    'APP_IN_USE_TEXT', 'APP_UPDATES_TEXT', 'AUTOMATION_TAB_TITLES', 'BROWSER_NOT_DOWNLOADED_TEXT',
    'COOKIE_FILE_SIZE_ERROR', 'COOKIE_FOLDER_ERROR', 'DEED_TEXT_BY_VERB', 'DELETE_BIG_RUNS_TEXT',
    'DELETE_BIG_RUN_TEXT', 'DELETE_BUSY_TEXT', 'DELETE_MANY_BUSY_TEXT', 'DELETE_MANY_PLANNED_TEXT',
    'DELETE_ONE_TIME_TEXT',
    'DELETE_PLANNED_TEXT', 'DELETE_RUNS_TEXT',
    'DELETE_RUN_TEXT', 'DISK_FULL_TEXT', 'EXAMPLE_TASK_TITLE', 'EXTENSION_FOLDER_ERROR',
    'EXTENSION_ICON_TYPE_BY_SUFFIX', 'EXTENSION_NOTE_BY_PERMISSION', 'EXTENSION_PLACE_TITLES',
    'EXTENSION_SHELF',
    'EXTENSION_TEXT_BY_PERMISSION', 'HELP_LINKS', 'IMPORT_COLUMNS', 'LIST_PART_TITLES',
    'LOGIN_COLUMN_TITLES', 'PASSKEYS_CHROME_OFF_TEXT', 'PASSKEYS_CHROME_ON_TEXT', 'PASSKEYS_OFF_TEXT',
    'PASSKEYS_TRACE_TEXT',
    'LONG_MONTH_TITLES', 'MAC_MENU_TEXT_BY_NAME', 'MONTH_TITLES', 'NEAR_DAY_TITLE_BY_SHIFT',
    'NO_PROXY_TEXT', 'NO_ROW_FILTERED_TEXT_BY_NOUN', 'NO_ROW_FOUND_TEXT_BY_NOUN',
    'NUMBER_LIMIT_ROWS', 'ONE_TIME_VANISH_TEXT', 'OTHER_CHIPS_TITLE', 'OWN_IP_TEXT', 'PALETTE_THEMES', 'PALETTE_WORDS',
    'PROFILE_ACTIONS_SLOT', 'PROFILE_COLOR_TITLE_BY_NAME', 'PROFILE_COLUMNS',
    'PROFILE_LOCATION_SLOT', 'PROFILE_NAME_SLOT', 'PROXY_COLUMNS',
    'REMOTE_EXTENSION_FOLDER_ERROR', 'RENEWED_KEYS_BY_TITLE',
    'RUN_COUNT_TEXT_BY_GROUP',
    'RUN_GROUP_TITLES', 'SOURCE_INFO_BY_KIND', 'START_CHANGE_NOTE_BY_CODE', 'STEP_TITLE_BY_START',
    'START_DATA_CENTER_NOTE',
    'START_DEAD_NOTE', 'START_EXIT_TEXT', 'START_IP_CHANGES_NOTE', 'START_OPEN_EXIT_TEXT',
    'START_OWN_NOTE', 'START_SILENT_NOTE', 'START_STOPPED_NOTE', 'START_VANISH_NOTE',
    'START_WEBRTC_NOTE', 'TASK_EXAMPLES',
    'TRASH_COLUMNS', 'TRASH_MANY_TEXT', 'TRASH_ONE_TEXT', 'USED_PROXIES_TEXT', 'USED_PROXY_TEXT',
    'VISIT_FILE_LOST_ERROR', 'VISIT_FILE_SIZE_ERROR', 'WEBHOOK_ADDRESS_ERROR',
    'WEBHOOK_MOVED_ERROR', 'WEBHOOK_SILENCE_ERROR', 'WEBHOOK_STATUS_ERROR', 'WEEK_DAY_TITLES',
})
# Слова поиска, строки журнала версий и незнакомое, английское начало сообщения.
GLUED_WORDS = frozenset({
    "f'{words} {say(words)} {extra}'", "f'{notes[-1].text} {text}'",
    "f'{text[:ends[0]]} {self.say_finished(text[ends[0] + 1:])}'",
})
# Готовые слова ядра, которые на этом языке пишутся так же, как по-английски.
SAME_WORDS_BY_CODE: dict[str, set[str]] = {'de': {'Laptop', 'NAME'}, 'es': {'No'}}
CODE_START = re.compile(r'curl -X POST|from antidetect import ')


@pytest.fixture
def used_keys() -> set[str]:
    """Ключи словаря, которые понадобились для сообщений ядра."""
    return set()


@pytest.fixture(params=OTHER_LANGUAGES)
def code(request: pytest.FixtureRequest) -> Iterator[str]:
    """Окно на этом языке до конца теста."""
    LANGUAGE.choose(request.param)
    yield request.param

    LANGUAGE.choose('en')


def test_every_text_of_window_is_in_catalogs(code: str):
    """Каждый текст, который окно отдаёт в say(), есть в словаре."""
    missing = [
        f'{text.place}: {text.text}'
        for text in list_window_texts()
        if text.text not in LANGUAGE.catalog.text_by_english
    ]
    assert not missing


def test_messages_of_core_are_translated(code: str, used_keys: set[str], monkeypatch: pytest.MonkeyPatch):
    """Сообщения ядра узнаются по словарю, и лишних текстов в нём нет."""
    # Готовый перевод из другого теста этого процесса ключей уже не спросит.
    LANGUAGE.catalog.finished_by_text.clear()
    find = LANGUAGE.catalog.find

    def find_and_remember(english: str, count: object) -> str:
        used_keys.add(english)
        return find(english=english, count=count)

    monkeypatch.setattr(LANGUAGE.catalog, 'find', find_and_remember)
    # Сообщение, которое уже перевёл другой тест, словарь берёт из памяти.
    monkeypatch.setattr(LANGUAGE.catalog, 'finished_by_text', {})
    core_texts = list_core_texts()
    same_words = {text.text for text in core_texts if LANGUAGE.catalog.text_by_english.get(text.text) == text.text}
    assert same_words == SAME_WORDS_BY_CODE.get(code, set())

    english = [
        f'{text.place}: {text.text}'
        for text in core_texts
        if text.text not in same_words and say_finished(text.text) == text.text
    ]
    assert not english

    half_translated = [
        f'{text.place}: {say_finished(text.text)}'
        for text in core_texts
        if code in OTHER_SCRIPT_LANGUAGES and has_english_rest(say_finished(text.text))
    ]
    assert not half_translated

    known = used_keys | same_words | {text.text for text in list_window_texts()}
    assert not LANGUAGE.catalog.text_by_english.keys() - known


def test_english_catalog_has_only_forms():
    """В английском словаре только формы числа, и каждая для живого текста."""
    english_texts = json.loads((GUI_PATH / 'languages' / 'en.json').read_text(encoding='utf-8'))
    russian_texts = json.loads((GUI_PATH / 'languages' / 'ru.json').read_text(encoding='utf-8'))
    for text, forms in english_texts.items():
        assert forms.keys() == {'one', 'other'}
        assert forms['other'] == text.rpartition(TEXT_HINT_MARK)[2]
        assert text in russian_texts


def test_texts_of_templates_are_safe(code: str):
    """Перевод внутри HTML и JavaScript не закрывает чужую кавычку и не открывает тег."""
    for text in list_template_texts():
        assert not re.search(r'[\'"<>`\\]', LANGUAGE.say_template(f'[[{text.text}]]')), text


@pytest.mark.parametrize('name', WINDOW_FILES)
def test_window_has_no_bare_texts(name: str):
    """Новый текст окна идёт через say(), иначе он останется английским."""
    bare = [
        f'{text.place}: {text.text}'
        for text in CodeTexts(GUI_PATH / name).list_unsaid()
        if text.text not in ENGLISH_TEXTS and not CODE_START.match(text.text)
    ]
    assert not bare


@pytest.mark.parametrize('name', WINDOW_FILES)
def test_constants_are_translated(name: str):
    """Текст из констант виден на языке окна: константа стоит внутри say() или дойдёт до него позже."""
    unsaid = [
        f'{text.place}: {text.text}'
        for text in CodeTexts(GUI_PATH / name).list_unsaid_constants()
        if text.text not in SAID_LATER
    ]
    assert not unsaid


@pytest.mark.parametrize('name', WINDOW_FILES)
def test_sentences_are_joined_in_one_place(name: str):
    """Предложения соединяет Formatter.sentences(): после «。» в китайском и японском пробела нет."""
    glued = [
        f'{text.place}: {text.text}'
        for text in CodeTexts(GUI_PATH / name).list_glued()
        if text.text not in GLUED_WORDS
    ]
    assert not glued


@pytest.mark.parametrize('name', ['slots.py', 'start_page.html'])
def test_templates_have_no_bare_texts(name: str):
    """В HTML окна текст между тегами и подписи кнопок помечены [[…]]."""
    template = re.sub(TEMPLATE_TEXT_PATTERN, '', (GUI_PATH / name).read_text(encoding='utf-8'))
    template = re.sub(r'\{\{.*?\}\}|<style.*?</style>|<script.*?</script>', '', template, flags=re.DOTALL)
    shown = re.findall(r'>\s*([A-Z][a-z]+[^<>{}\'=]*)<', template)
    shown += re.findall(r'\s(?:aria-label|title|placeholder)="([A-Z][^"]+)"', template)
    assert not set(shown) - {'ABS', 'User agent', 'WebRTC'}
