import ast
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from antidetect.ai import actions
from antidetect.constants import (
    ABS_MISSING_HINT,
    ENGINE_MISSING_TEXT,
    HEADLESS_ABS_WARNING,
    HEADLESS_TRACE_ABS_WARNING,
)
from antidetect.gui.constants import DISK_FULL_TEXT, MODEL_ADVICE_STARTS
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import LANGUAGE, say_finished
from antidetect.structures import GeoInfo, Proxy, ProxyCheck, ProxyEntry, utc_now


@pytest.mark.parametrize(
    ('elapsed', 'text'),
    [
        (timedelta(seconds=20), 'Just now'),
        (timedelta(minutes=5), '5 min'),
        (timedelta(hours=2, minutes=10), '2 h 10 min'),
        (timedelta(hours=1, seconds=40), '1 h'),
        (timedelta(days=3, minutes=9), '3 d'),
        (timedelta(days=3, hours=4), '3 d 4 h'),
    ],
)
def test_uptime_by_elapsed_time(elapsed: timedelta, text: str):
    """Сколько работает браузер — в строке профиля: минуты, часы, дни."""
    assert Formatter().uptime(utc_now() - elapsed) == text


@pytest.mark.parametrize(('text', 'line'), [
    ('Check the shop', 'Check the shop'),
    ('Check the prices of the sofas', 'Check the prices…'),
    ('https://shop.example/sofas/arno', 'https://shop.exam…'),
    ('Open the shop.\n\nFind', 'Open the shop. Fi…'),
])
def test_long_text_is_cut(text: str, line: str):
    """Длинное имя задачи обрезано многоточием, в том числе один длинный адрес, а строки её текста стоят в одну."""
    assert Formatter.cut(text=text, limit=18) == line


def test_names_with_numbers_are_in_order():
    """Профиль 10 стоит после профиля 2, а не перед ним, регистр не важен."""
    names = ['Shop 10', 'shop 2', 'Ads DE 3b', 'Shop', 'ads DE 03a', 'Shop 1']
    assert sorted(names, key=Formatter.sort_name) == ['ads DE 03a', 'Ads DE 3b', 'Shop', 'Shop 1', 'shop 2', 'Shop 10']


def test_day_by_local_midnight():
    """Дни в истории профиля считаются по местной полуночи, год виден только у прошлых лет."""
    midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    evening = midnight - timedelta(seconds=1)
    assert [Formatter.day(moment.astimezone()) for moment in (midnight, evening)] == ['Today', 'Yesterday']
    assert Formatter.day(datetime(2024, 11, 18).astimezone()) == '18 November 2024'


@pytest.mark.parametrize(('asn', 'latency_ms', 'text'), [
    (3320, 401, 'Works · 401 ms · checked just now'),
    (24940, 401, 'Works · 401 ms · checked just now · data\u00a0center\u00a0IP'),
    (None, None, 'Works · checked just now'),
])
def test_check_names_data_center(asn: int | None, latency_ms: int | None, text: str):
    """Строка проверки прокси называет дата-центр, а про обычную или неизвестную сеть молчит."""
    geo = GeoInfo(ip='198.51.100.7', country_code='DE', timezone='Europe/Berlin', asn=asn)
    assert Formatter().describe_check(ProxyCheck(is_ok=True, geo=geo, latency_ms=latency_ms)) == text


@pytest.mark.parametrize(
    ('elapsed', 'age', 'ago'),
    [
        (timedelta(seconds=20), 'now', 'Just now'),
        (timedelta(minutes=5), '5 min', '5 min ago'),
        (timedelta(hours=3), '3 h', '3 h ago'),
    ],
)
def test_age_is_shorter_than_ago(elapsed: timedelta, age: str, ago: str):
    """В узкой колонке время без «ago», в остальных местах — словами."""
    moment = utc_now() - elapsed
    assert (Formatter().age(moment), Formatter().ago(moment)) == (age, ago)


@pytest.mark.parametrize(
    ('label', 'mac_label'),
    [
        ('MacBook Pro 16 · M4 Pro · 48 GB', 'MacBook Pro 16″ · M4 Pro · 48 GB'),
        ('MacBook Air 13.6″ · M2 · 8 GB', 'MacBook Air 13.6″ · M2 · 8 GB'),
        ('Mac mini · M4 · 16 GB · 2560 × 1440 display', 'Mac mini · M4 · 16 GB'),
    ],
)
def test_mac_label_has_inch_sign(label: str, mac_label: str):
    """Маки подписаны одинаково, со знаком дюйма и без экрана: в окне сайт видит настоящий экран компьютера."""
    assert Formatter.mac_label(label) == mac_label


@pytest.mark.parametrize(
    ('text', 'word', 'excerpt'),
    [
        ('Warm up', 'up', 'Warm up'),
        ('Warm up until 28 Dec, then ads', 'Dec', '…28 Dec, then ads'),
        ('http://customer-acme-cc-de-sessid-1@gate', 'de', '…cc-de-sessid-1@gate'),
    ],
)
def test_excerpt_starts_before_word(text: str, word: str, excerpt: str):
    """Из длинной заметки видно найденное слово и слово перед ним, короткая показана целиком."""
    assert Formatter.excerpt(text=text, position=text.index(word)) == excerpt


def test_refused_identity_names_field():
    """abs не принял файл отпечатка: причина сохраняется, а поле названо так, как оно подписано на странице."""
    error = (
        'ABS did not take the identity of this profile: unknown platform "windws", use windows, macos or linux. '
        'Fix the identity keys of the profile'
    )
    assert Formatter().start_error(error) == (
        'ABS refused the fingerprint keys: unknown platform "windws", use windows, macos or linux. '
        'Fix them in More settings.'
    )


def test_proxy_parts_hide_password():
    """Для таблицы адрес делится на хост и логин без пароля."""
    proxy = Proxy(scheme='socks5', host='203.0.113.7', port=1080, username='alice', password='secret')
    assert Formatter.host_port(proxy) == '203.0.113.7:1080'
    assert Formatter.address(proxy) == 'socks5://alice@203.0.113.7:1080'


@pytest.mark.parametrize(
    ('ip', 'short_ip'),
    [
        ('203.0.113.77', '203.0.113.77'),
        ('2001:db8::7', '2001:db8::7'),
        ('2001:db8:85a3:8d3:1319:8a2e:370:7348', '2001:db8:…:7348'),
    ],
)
def test_short_ip_keeps_both_ends(ip: str, short_ip: str):
    """Длинный IPv6 режется в середине и занимает столько же, сколько IPv4."""
    assert Formatter.short_ip(ip) == short_ip


@pytest.mark.parametrize(
    ('error', 'text'),
    [
        ('', ''),
        ('Proxy http://u:***@203.0.113.7:1 does not work: Timed out', 'The proxy does not answer (timed out). Check it or pick another one.'),
        (
            'Proxy http://bob-s-1:***@gate.example:1 does not work: the proxy refused: 407 No. '
            'gate.example refused the login with a session id: turn the sticky session off.',
            'gate.example refused the login with a session id. Turn Keep one IP off.',
        ),
        ('The saved proxy 12ab34cd does not exist', 'This proxy was deleted. Pick another one, the profile does not start without it.'),
        ('Google Chrome is not installed\nstack of the driver', 'Google Chrome is not installed'),
        ("[Errno 13] Permission denied: '/data/profiles/7945fe87/.tmp-ccpswohk'", f'Permission denied: {Path("/data/profiles/7945fe87")}'),
        ('[Errno 28] No space left on device', DISK_FULL_TEXT),
        (
            'BrowserType.launch_persistent_context: Target page, context or browser has been closed\nBrowser logs:\n\n'
            '<launched> pid=7\n[pid=7][err] chrome: libnss3.so: cannot open shared object file\nCall log:\n  - [pid=7][err] chrome',
            'The browser closed as soon as it started: chrome: libnss3.so: cannot open shared object file. Its whole output is in Logs under ABS.',
        ),
        (
            'BrowserType.launch_persistent_context: Target page, context or browser has been closed',
            'The browser closed as soon as it started. Its output is in Logs under ABS.',
        ),
        ('BrowserType.launch_persistent_context: Timeout 180000ms exceeded.\nCall log:', 'Timeout 180000ms exceeded.'),
    ],
)
def test_start_error_says_what_to_do(error: str, text: str):
    """Строка под профилем говорит, что случилось и что делать, без стека драйвера."""
    assert Formatter().start_error(error) == text


def test_describe_proxy_first_line_for_picker():
    """В списке прокси первая строка — место и метка, вторая — адрес без пароля."""
    geo = GeoInfo(ip='198.51.100.1', country_code='DE', city='Berlin', timezone='Europe/Berlin')
    entry = ProxyEntry(url='socks5://alice:secret@203.0.113.7:1080', label='Mobile', check=ProxyCheck(is_ok=True, geo=geo))
    proxy = Proxy(scheme='socks5', host='203.0.113.7', port=1080, username='alice', password='secret')
    first_line, second_line = Formatter().describe_proxy(entry=entry, proxy=proxy, exits_text='').split('\n')
    assert first_line == 'DE  Berlin  198.51.100.1  ·  Mobile'
    assert second_line == 'socks5://alice@203.0.113.7:1080'


@pytest.mark.parametrize('code', ['en', 'ru'])
@pytest.mark.parametrize('text', [
    ABS_MISSING_HINT, HEADLESS_ABS_WARNING, HEADLESS_TRACE_ABS_WARNING, ENGINE_MISSING_TEXT.format(megabytes=23),
])
def test_window_names_no_command(text: str, code: str):
    """Скрипту нужна команда установки, а в окне для этого кнопка: команды там нет ни на одном языке."""
    assert ' install' in text
    LANGUAGE.choose(code)
    shown = say_finished(text)
    LANGUAGE.choose('en')
    assert 'antidetect' not in shown


@pytest.mark.parametrize(('outcome', 'text'), [
    ('ok, but to look for words use find: one find goes over the whole page', 'ok'),
    (
        'the field holds "Ann" after it. Go on if that is right, else type it in another form',
        'the field holds "Ann" after it',
    ),
    ("did not work: no line of the list has 'Rome', look at what it shows now", "did not work: no line of the list has 'Rome'"),
    ('did not work: no number is rented: type {phone} into the site first', 'did not work: no number is rented'),
    ('the page now shows alert "Saved. Go on, then wait"', 'the page now shows alert "Saved. Go on, then wait"'),
])
def test_advice_for_model_is_hidden(outcome: str, text: str):
    """Совет модели в конце шага отрезан, а слова страницы целы."""
    assert Formatter.hide_advice(outcome) == text


def test_hidden_advice_is_still_given():
    """Слова для модели поменяли, а окно ищет прежние, и совет снова виден человеку: каждое начало из списка есть в коде."""
    folder = Path(actions.__file__).parent
    trees = [ast.parse(path.read_text(encoding='utf-8')) for path in folder.glob('*.py')]
    texts = [
        node.value
        for tree in trees
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]
    assert [start for start in MODEL_ADVICE_STARTS if not any(start in text for text in texts)] == []
