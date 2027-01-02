import json
import re
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic

import pytest

from antidetect.gui.constants import (
    COUNTRIES_PATH,
    LANGUAGE_TITLE_BY_CODE,
    LANGUAGES_PATH,
    LANGUAGES_WITHOUT_PLURAL,
    SLAVIC_LANGUAGES,
    ZERO_IS_ONE_LANGUAGES,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import LANGUAGE, Catalog, Language
from antidetect.gui.warm_up_costs import WarmUpCosts
from antidetect.structures import GeoInfo


def make_language(tmp_path: Path, texts: dict[str, str | dict[str, str]], code: str = 'ru') -> Language:
    """Язык со словарём теста вместо словаря приложения."""
    catalog = Catalog.__new__(Catalog)
    catalog.code = code
    catalog.finished_by_text = {}
    catalog.path = tmp_path / f'{code}.json'
    catalog.path.write_text(json.dumps(texts), encoding='utf-8')
    catalog.read()
    language = Language()
    language.catalog = catalog

    return language


def list_forms(code: str) -> set[str]:
    """Формы числа, которые нужны языку."""
    if code in LANGUAGES_WITHOUT_PLURAL:
        return {'other'}

    return {'one', 'few', 'many', 'other'} if code in SLAVIC_LANGUAGES else {'one', 'other'}


@pytest.mark.parametrize(('accepted', 'code'), [
    ('ru-RU,ru;q=0.9,en;q=0.8', 'ru'),
    ('zh-TW,zh;q=0.9', 'zh-TW'),
    ('zh-Hant-HK', 'zh-TW'),
    ('zh-HK;q=0.8', 'zh-TW'),
    ('zh-Hans-SG', 'zh-CN'),
    ('zh', 'zh-CN'),
    ('pt-PT,pt;q=0.9', 'pt-BR'),
    ('uk,ru;q=0.5', 'uk'),
    ('es-419', 'es'),
    ('it,ru;q=0.5', 'ru'),
    ('it', 'en'),
    ('', 'en'),
])
def test_language_of_browser(accepted: str, code: str):
    """Без выбора в настройках окно берёт первый знакомый язык браузера."""
    language = Language()
    language.title_by_code = LANGUAGE_TITLE_BY_CODE

    assert language.find_code(accepted) == code


@pytest.mark.parametrize(('accepted', 'code'), [
    ('uk,ru;q=0.5', 'ru'),
    ('uk', 'en'),
    ('zh-TW,zh;q=0.9', 'zh-CN'),
])
def test_languages_with_texts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, accepted: str, code: str):
    """Языка без словаря нет ни в списке, ни среди подходящих языку браузера."""
    monkeypatch.setattr('antidetect.gui.language.LANGUAGES_PATH', tmp_path)
    for name in ('zh-CN', 'ru', 'en', 'eo'):
        (tmp_path / f'{name}.json').write_text('{}', encoding='utf-8')
    language = Language()

    assert language.title_by_code == {'en': 'English', 'ru': 'Русский', 'zh-CN': '简体中文'}
    assert language.find_code(accepted) == code


@pytest.mark.parametrize(('count', 'text'), [
    (1, '1 профиль'),
    (3, '3 профиля'),
    (5, '5 профилей'),
    (11, '11 профилей'),
    (12, '12 профилей'),
    (21, '21 профиль'),
    (104, '104 профиля'),
])
def test_russian_plural(count: int, text: str):
    """Форма слова в русском зависит от числа."""
    language = Language()
    language.choose('ru')

    assert language.say('{count} profiles', count=count) == text


@pytest.mark.parametrize(('code', 'forms'), [
    ('uk', ['many', 'one', 'few', 'many', 'many', 'one']),
    ('fr', ['one', 'one', 'other', 'other', 'other', 'other']),
    ('pt-BR', ['one', 'one', 'other', 'other', 'other', 'other']),
    ('de', ['other', 'one', 'other', 'other', 'other', 'other']),
    ('es', ['other', 'one', 'other', 'other', 'other', 'other']),
    ('tr', ['other'] * 6),
    ('vi', ['other'] * 6),
    ('ja', ['other'] * 6),
    ('ko', ['other'] * 6),
    ('zh-TW', ['other'] * 6),
])
def test_plural_of_languages(code: str, forms: list[str]):
    """Форма слова после 0, 1, 2, 5, 11 и 21 в каждом языке своя."""
    catalog = Catalog(code)
    assert [catalog.determine_plural(count) for count in (0, 1, 2, 5, 11, 21)] == forms


def test_english_plural():
    """Английский тоже берёт форму из словаря, а не из условия в коде."""
    language = Language()

    assert language.say('{count} profiles', count=1) == '1 profile'
    assert language.say('{count} profiles', count=2) == '2 profiles'


def test_missing_translation(tmp_path: Path):
    """Текст без перевода виден по-английски, подсказка для переводчика не видна никогда."""
    language = make_language(tmp_path, {'verb|Open': 'Открыть'})

    assert language.say('verb|Open') == 'Открыть'
    assert language.say('state|Open') == 'Open'
    assert language.say('Port {port} is busy', port=8188) == 'Port 8188 is busy'
    assert language.say('{count} profiles', count=1) == '1 profile'


@pytest.mark.parametrize(('code', 'text', 'lower_text', 'upper_text'), [
    ('ru', 'Только что', 'только что', 'Только что'),
    ('de', 'Montag', 'Montag', 'Montag'),
    ('tr', 'İki saat', 'iki saat', 'İki saat'),
    ('tr', 'iki saat', 'iki saat', 'İki saat'),
    ('ja', 'たった今', 'たった今', 'たった今'),
    ('ja', 'IDが違います', 'IDが違います', 'IDが違います'),
    ('en', 'ABS refused', 'ABS refused', 'ABS refused'),
    ('ru', 'Mihomo не запускается', 'Mihomo не запускается', 'Mihomo не запускается'),
    ('en', '', '', ''),
])
def test_first_letter_of_text(
    monkeypatch: pytest.MonkeyPatch,
    code: str,
    text: str,
    lower_text: str,
    upper_text: str,
):
    """В середине фразы немецкое слово, сокращение и имя остаются с большой буквы, турецкая «i» становится «İ»."""
    monkeypatch.setattr(LANGUAGE, 'catalog', LANGUAGE.load(code))

    assert Formatter.lower_start(text) == lower_text
    assert Formatter.upper_start(text) == upper_text


@pytest.mark.parametrize(('code', 'short_day', 'long_day'), [
    ('en', '18 Nov 2025', '18 November 2025'),
    ('es', '18 nov 2025', '18 de noviembre de 2025'),
    ('pt-BR', '18 nov 2025', '18 de novembro de 2025'),
    ('de', '18. Nov. 2025', '18. November 2025'),
    ('ja', '2025年11月18日', '2025年11月18日'),
])
def test_day_of_another_year(monkeypatch: pytest.MonkeyPatch, code: str, short_day: str, long_day: str):
    """В испанском короткий месяц стоит без «de», полный с ним: у коротких и длинных дат свои образцы."""
    monkeypatch.setattr(LANGUAGE, 'catalog', LANGUAGE.load(code))
    moment = datetime(2025, 11, 18, 12, tzinfo=UTC)

    assert Formatter.age(moment) == short_day
    assert Formatter.day(moment) == long_day


@pytest.mark.parametrize(('code', 'country_code', 'city', 'place'), [
    ('en', 'DE', 'Berlin', 'DE Berlin'),
    ('de', 'DE', 'Berlin', 'Berlin, Deutschland'),
    ('ja', 'DE', None, 'ドイツ'),
    ('fr', 'MC', 'Monaco', 'Monaco'),
    ('ru', 'ZZ', 'Berlin', 'ZZ Berlin'),
])
def test_country_of_place(
    monkeypatch: pytest.MonkeyPatch,
    code: str,
    country_code: str,
    city: str | None,
    place: str,
):
    """Страна названа на языке окна, по-английски остаётся код, как в таблицах."""
    monkeypatch.setattr(LANGUAGE, 'catalog', LANGUAGE.load(code))

    assert Formatter.place(GeoInfo(ip='203.0.113.7', country_code=country_code, city=city, timezone='UTC')) == place


def test_countries_are_the_same_in_every_language():
    """Названия одних и тех же стран есть на всех языках, кроме английского."""
    countries = json.loads(COUNTRIES_PATH.read_text(encoding='utf-8'))

    assert countries.keys() == LANGUAGE_TITLE_BY_CODE.keys() - {'en'}
    assert len({frozenset(names) for names in countries.values()}) == 1


def test_marks_of_language(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Точка и запятая списка у китайского свои, вторая точка в конце не появляется."""
    chinese = make_language(tmp_path, {'full stop|.': '。', 'list|, ': '、'}, code='zh-CN')
    monkeypatch.setattr(LANGUAGE, 'catalog', chinese.catalog)

    assert Formatter.sentence('代理没有响应。') == Formatter.sentence('代理没有响应') == '代理没有响应。'
    assert Formatter.join(['Shop', 'Ads']) == 'Shop、Ads'


@pytest.mark.parametrize(('texts', 'line'), [
    (['已启动 2 个。', '“Shop”没有响应。'], '已启动 2 个。“Shop”没有响应。'),
    (['続けますか？', '', '戻せません。'], '続けますか？戻せません。'),
    (['', 'It is open.', 'Close it first.'], 'It is open. Close it first.'),
    (['Профиль открыт.', ''], 'Профиль открыт.'),
])
def test_sentences_in_one_line(texts: list[str], line: str):
    """Между предложениями один пробел, после знака китайского и японского его нет."""
    assert Formatter.sentences(texts) == line


@pytest.mark.parametrize(('code', 'size'), [
    ('en', '2.2 GB'), ('ja', '2.2 GB'), ('zh-CN', '2.2 GB'), ('ko', '2.2 GB'),
    ('de', '2,2 GB'), ('uk', '2,2 ГБ'), ('ru', '2,2 ГБ'), ('fr', '2,2 Go'), ('es', '2,2 GB'), ('pt-BR', '2,2 GB'),
    ('tr', '2,2 GB'), ('vi', '2,2 GB'),
])
def test_fraction_in_language(monkeypatch: pytest.MonkeyPatch, code: str, size: str):
    """Дробь пишется с запятой там, где так принято, а локальный API говорит с точкой."""
    monkeypatch.setattr(LANGUAGE, 'catalog', LANGUAGE.load(code))

    assert Formatter.size(2_240_000_000) == WarmUpCosts.describe_size(2240.0) == size
    with LANGUAGE.speak_english():
        assert Formatter.size(2_240_000_000) == '2.2 GB'


def test_english_answer_stays_in_api(monkeypatch: pytest.MonkeyPatch):
    """Скрипт получил сообщение по-английски: окно, где его видят следом, говорит на своём языке."""
    monkeypatch.setattr(LANGUAGE, 'catalog', LANGUAGE.load('ru'))
    with LANGUAGE.speak_english():
        assert LANGUAGE.say_finished('This Mac') == 'This Mac'

    assert LANGUAGE.say_finished('This Mac') == 'Этот Mac'


def test_column_without_title(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Столбец без заголовка назван на языке окна, заголовок человека остаётся как есть."""
    russian = make_language(tmp_path, {'column {number}': 'столбец {number}'})
    monkeypatch.setattr(LANGUAGE, 'catalog', russian.catalog)

    assert [Formatter.column(title) for title in ('column 3', 'column', 'Note')] == ['столбец 3', 'column', 'Note']


def test_fraction_in_message_of_core(tmp_path: Path):
    """В сообщении ядра запятую получает дробь, а версия и адрес остаются с точками."""
    language = make_language(tmp_path, {
        'The disk needs {lacking_gb} GB.': 'Диску нужно ещё {lacking_gb} ГБ.',
        'Sites know the IP {ip}.': 'Сайты знают IP {ip}.',
    })

    assert language.say_finished('The disk needs 1.5 GB.') == 'Диску нужно ещё 1,5 ГБ.'
    assert language.say_finished('Sites know the IP 203.0.113.7.') == 'Сайты знают IP 203.0.113.7.'


def test_catalog_without_some_texts(tmp_path: Path):
    """Перевода, его формы или слов в нём нет: виден английский текст."""
    language = make_language(tmp_path, {
        '{count} profiles': {'one': '{count} профиль'},
        'Delete': '',
        'The proxy of {name} is saved': '',
    })

    assert language.say('{count} profiles', count=5) == '5 profiles'
    assert language.say('Delete') == 'Delete'
    assert language.say_finished('The proxy of Shop is saved') == 'The proxy of Shop is saved'


def test_language_without_catalog():
    """Словаря ещё нет: окно говорит по-английски, а не падает."""
    language = Language()
    language.choose('eo')

    assert language.say('{count} profiles', count=1) == '1 profile'
    assert language.say('verb|Check') == 'Check'
    assert language.say_finished('The browser of Shop was closed') == 'The browser of Shop was closed'


def test_braces_without_values(tmp_path: Path):
    """Скобки в тексте без подстановок остаются как есть."""
    assert make_language(tmp_path, {}).say('Only the name {password}') == 'Only the name {password}'


@pytest.mark.parametrize(('english', 'text'), [
    ('The proxy does not answer (timeout).', 'Прокси не отвечает (нет ответа).'),
    ('The proxy does not answer (refused). Port 8188 is busy already.', 'Прокси не отвечает (refused). Порт 8188 уже занят.'),
    ('Something new happened.', 'Something new happened.'),
    ('', ''),
])
def test_finished_message(tmp_path: Path, english: str, text: str):
    """Сообщение программы с готовыми значениями узнаётся по образцу, незнакомое остаётся английским."""
    language = make_language(tmp_path, {
        'The proxy does not answer ({reason}).': 'Прокси не отвечает ({reason}).',
        'Port {port} is busy already.': 'Порт {port} уже занят.',
        'timeout': 'нет ответа',
    })

    assert language.say_finished(english) == text


@pytest.mark.parametrize('code', LANGUAGE_TITLE_BY_CODE)
def test_language_has_its_catalog(code: str):
    """Обещанный язык есть в окне: без словаря он молча пропал бы из списка в настройках."""
    assert (LANGUAGES_PATH / f'{code}.json').is_file()


@pytest.mark.parametrize('code', [code for code in LANGUAGE.title_by_code if code != 'en'])
def test_catalog_is_whole(code: str):
    """В каждом языке одни и те же тексты, подстановки и все формы числа."""
    texts = {name: json.loads((LANGUAGES_PATH / f'{name}.json').read_text(encoding='utf-8')) for name in ('ru', code)}
    assert texts[code].keys() == texts['ru'].keys()

    for english, translated in texts[code].items():
        forms = translated if isinstance(translated, dict) else {'other': translated}
        if isinstance(translated, dict):
            assert set(translated) == list_forms(code), english
        for form, text in forms.items():
            # «Слова в {braces}» - образец для глаз, а не подстановка, и слово в нём тоже переведено.
            names = set(re.findall(r'\{([a-z\d_]+)\}', text))
            wanted = set(re.findall(r'\{([a-z\d_]+)\}', english)) - {'braces'}
            # «Один профиль» вместо «1 профиль» можно, если эта форма только для единицы: в русском она и для 21.
            is_only_one = form == 'one' and code not in SLAVIC_LANGUAGES | ZERO_IS_ONE_LANGUAGES
            assert names == wanted or (is_only_one and names | {'count'} == wanted), english


@pytest.mark.parametrize(('english', 'text'), [
    ('The browser of Shop was closed', 'Браузер профиля Shop закрыли'),
    ('OpenRouter has no money left: Insufficient credits', 'У OpenRouter закончились деньги: Insufficient credits'),
    ('Exit IP 203.0.113.7 (DE).', 'Внешний IP 203.0.113.7 (DE).'),
    ('Shop keeps one exit IP for this profile, up to 30 minutes.', 'Shop держит один внешний IP для этого профиля, до 30 минут.'),
    (
        'The IP of modem does not change, it is still 203.0.113.7. shop keeps 203.0.113.7.',
        'IP у modem не меняется, он всё ещё 203.0.113.7. shop остаётся с 203.0.113.7.',
    ),
    ('3 other profiles show the same device on the same IP', 'У 3 других профилей то же устройство на том же IP'),
    ('Profile St. Pauli is running already', 'Профиль St. Pauli уже запущен'),
    ('Profile Desktop is running already', 'Профиль Desktop уже запущен'),
    ('The browser of Settings was closed', 'Браузер профиля Settings закрыли'),
    ('Shop 1, Shop 2 and 7 more', 'Shop 1, Shop 2 и ещё 7'),
    (
        'The exit of Shop is in DE Berlin now, and sites know it from SG: check the proxy or allow a new exit',
        'Внешний IP профиля Shop сейчас в другом месте: Berlin, Германия. Сайты знают прежнее: Сингапур. '
        'Проверьте прокси или разрешите новый IP',
    ),
    ('Delete everything', 'Delete everything'),
    ('price: 749 €', 'price: 749 €'),
])
def test_message_is_made_of_known_texts(english: str, text: str):
    """Сообщение ядра собирается из известных частей, слова человека и сайта остаются как есть."""
    language = Language()
    language.choose('ru')

    assert language.say_finished(english) == text


@pytest.mark.parametrize(('english', 'text'), [
    ('This proxy has 0 free ports for 1 profiles', 'This proxy has 0 free ports for 1 profile'),
    ('This proxy has 0 free ports for 21 profiles', 'This proxy has 0 free ports for 21 profiles'),
    ('Profile St. Pauli  is running: {name} at 9:00.', 'Profile St. Pauli  is running: {name} at 9:00.'),
])
def test_english_message_has_form_for_one(english: str, text: str):
    """В английском окне сообщение ядра меняет только форму числа, остальное остаётся как есть."""
    assert Language().say_finished(english) == text


def test_long_text_of_site_is_quick():
    """Длинный ответ сайта в сообщении не останавливает окно: он остаётся как есть."""
    language = Language()
    language.choose('ru')
    answer = 'The proxy of Shop does not answer, 3 sites and 2 videos: try. ' * 65

    started_at = monotonic()
    assert language.say_finished(answer) == answer
    assert monotonic() - started_at < 1.0
