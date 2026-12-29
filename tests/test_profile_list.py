import asyncio
import csv
import io
import json
from time import monotonic

import pytest

from antidetect.ai.result_files import ExcelWriter
from antidetect.constants import (
    HIDDEN_KEY_TEXT,
    IMPORT_HIDDEN_PASSWORD_TEXT,
    IMPORT_LOST_PROXY_TEXT,
    IMPORT_PROFILE_LIMIT,
    IMPORT_SAVED_PROXY_TEXT,
    IMPORT_TAKEN_TEXT,
    PACKED_LINE_TEXT,
    PACKED_REST_TEXT,
    PACKED_WORDS_TEXT,
    PROXY_FORMAT_ERROR,
    UNTITLED_PROXY_TEXT,
)
from antidetect.manager import ProfileManager
from antidetect.profile_list import ProfileImporter, ProfileListParser
from antidetect.profile_table import ProfileTable
from antidetect.spreadsheet import CellFileError
from antidetect.store import Store
from antidetect.structures import (
    GeoInfo,
    Profile,
    ProfileFields,
    ProfileList,
    ProxyCheck,
    SavedCookies,
)
from tests.test_store import add_proxy

COOKIES = '[{"name": "sid", "value": "a=b", "domain": ".shop.example", "path": "/"}]'
NETSCAPE = '.shop.example\tTRUE\t/\tFALSE\t0\tsid\t7'
ADSPOWER = f"""Delete this text before the import.

acc_id=7
id=k1abc
group=Shops
name=Shop DE
remark=paid until March
name of the card: Ann
tab=https://shop.example/a,https://mail.example/b?x=1,2
platform=facebook.com
username=ann
password=Kq7=x
fakey=
cookie={COOKIES}
proxytype=socks5
ipchecker=ip2location
proxy=203.0.113.5:8000:bob:p@ss
proxyurl=https://proxy.example/change?key=1
ua=Mozilla/5.0
************************************
acc_id=8
id=k1abd
group=Ungrouped
name=
remark=
tab=
platform=facebook.com
cookie=
proxytype=noproxy
proxy=
************************************
"""


@pytest.fixture
def parser(store: Store) -> ProfileListParser:
    """Разборщик списков с пустым хранилищем."""
    return ProfileListParser(store)


@pytest.fixture
def importer(store: Store) -> ProfileImporter:
    """Импорт в пустую папку данных."""
    return ProfileImporter(ProfileManager(store.data_path))


def test_parse_adspower_text(parser):
    """Текстовая выгрузка AdsPower: поля на своих местах, заметка из двух строк, пароль остался."""
    profile_list = parser.parse_file(ADSPOWER.encode())

    first, second = profile_list.profiles
    assert first.name == 'Shop DE'
    assert first.line == 3
    assert first.fields.notes == 'paid until March\nname of the card: Ann'
    assert first.fields.tags == ['Shops']
    assert first.fields.start_urls == ['https://shop.example/a', 'https://mail.example/b?x=1,2']
    assert first.fields.proxy == (
        'socks5://bob:p%40ss@203.0.113.5:8000 https://proxy.example/change?key=1'
    )
    assert first.proxy == 'socks5://bob:***@203.0.113.5:8000'
    assert [cookie.name for cookie in first.cookies.cookies] == ['sid']
    assert first.warnings == []
    assert (second.name, second.fields.proxy, second.cookies) == ('8', None, None)
    assert second.fields.start_urls == ['https://facebook.com']
    assert second.fields.tags == []
    assert profile_list.left_out == []
    assert profile_list.unknown_columns == ['username', 'password', 'ipchecker', 'ua']


@pytest.mark.parametrize(('text', 'is_lost'), [
    ('Name,My proxy\nShop,Berlin 7', True),
    ('Name,Proxy name\nShop,Berlin', True),
    ('Name,Proxy type,Proxy name\nShop,noproxy,Berlin', False),
    ('Name,Proxy\nShop,no proxy', False),
    ('Name,Proxy,Proxy ID\nShop,,0', False),
    ('Name,My proxy\nShop,', False),
    ('Name,Notes\nShop,my proxy is late', False),
])
async def test_table_without_known_proxy(importer, text, is_lost):
    """Прокси в столбце, которого приложение не знает: об этом сказано, и первый запуск спросит про свой IP."""
    manager = importer.manager
    planned = importer.plan(importer.parser.parse_text(text))
    [listed] = planned.profiles
    [_] = [group async for group in importer.add(planned.profiles)]

    assert listed.needs_proxy is is_lost
    assert (IMPORT_LOST_PROXY_TEXT in listed.warnings) is is_lost
    assert manager.own_ip.has_lost_proxy(manager.store.get_profile('Shop')) is is_lost


def test_parse_adspower_without_stars(parser):
    """Без строк из звёздочек новый профиль начинается с повтора первого поля."""
    text = f'name=A\ncookie=# Netscape\n{NETSCAPE}\nname=B\nproxy=203.0.113.5:80\n'

    first, second = parser.parse_text(text).profiles

    assert (first.name, len(first.cookies.cookies)) == ('A', 1)
    assert (second.name, second.proxy) == ('B', 'http://203.0.113.5:80')


@pytest.mark.parametrize('text', [
    'Name,Proxy,Tags\nShop,203.0.113.5:80:bob:pw,"a, b"\n',
    'name;proxy;tags\nShop;203.0.113.5:80:bob:pw;a|b\n',
    'Имя\tПрокси\tТеги\r\nShop\t203.0.113.5:80:bob:pw\t"a\nb"\r\n',
    'proxy_type,proxy host,proxy_port,proxy-user,Proxy Password,name,tag,group\n'
    'HTTP,203.0.113.5,80,bob,pw,Shop,a,b\n',
    '\ufeffname,proxy,tags\r\n\r\nShop,http://bob:pw@203.0.113.5:80,"a,b"\r\n',
])
def test_parse_table(parser, text):
    """Одна и та же строка из разных программ даёт один и тот же профиль."""
    profile_list = parser.parse_text(text)

    assert [
        (listed.name, listed.fields.proxy, listed.fields.tags)
        for listed in profile_list.profiles
    ] == [('Shop', 'http://bob:pw@203.0.113.5:80', ['a', 'b'])]
    assert profile_list.unknown_columns == []


def test_parse_excel(parser):
    """Лист Excel с cookies длиннее предела модуля csv и с CSV той же длины."""
    long_cookies = json.dumps([
        {'name': f'sid{number}', 'value': 'x' * 200, 'domain': 'shop.example', 'path': '/'}
        for number in range(100)
    ])
    excel = ExcelWriter().write([['Name', 'Cookie'], ['Shop', long_cookies]])
    table = io.StringIO()
    csv.writer(table).writerows([['Name', 'Cookie'], ['Shop', long_cookies.replace('x', 'y' * 9)]])

    assert len(parser.parse_file(excel).profiles[0].cookies.cookies) == 100
    assert len(parser.parse_file(table.getvalue().encode()).profiles[0].cookies.cookies) == 100


def test_parse_table_without_titles(parser):
    """Столбцы без заголовков узнаются по содержимому."""
    text = f'shop-a\t203.0.113.5:80\t{COOKIES}\thttps://shop.example\nshop-b\t203.0.113.6:80\t\t\n'

    profile_list = parser.parse_text(text)

    first, second = profile_list.profiles
    assert (first.name, first.proxy) == ('shop-a', 'http://203.0.113.5:80')
    assert first.fields.start_urls == ['https://shop.example']
    assert len(first.cookies.cookies) == 1
    assert (second.name, second.proxy) == ('shop-b', 'http://203.0.113.6:80')


@pytest.mark.parametrize(('text', 'names'), [
    ('shop-1\nАнна\nann@mail.example\n+4915112345678', ['shop-1', 'Анна', 'ann@mail.example', '+4915112345678']),
    ('name\nShop A\nann: #2', ['Shop A', 'ann: #2']),
])
def test_parse_names_only(parser, text, names):
    """Одних имён достаточно, из нескольких слов они бывают только под заголовком."""
    assert [listed.name for listed in parser.parse_text(text).profiles] == names


@pytest.mark.parametrize('line', [
    'ann@mail.example:secret:203.0.113.5:80:bob:pw',
    'ann@mail.example|secret|203.0.113.5|80|bob|pw',
    'ann@mail.example:secret:bob:pw@203.0.113.5:80',
    'ann@mail.example:secret:http://bob:pw@203.0.113.5:80',
    'ann@mail.example:secret 203.0.113.5:80:bob:pw',
    'ann@mail.example secret 203.0.113.5 80 bob pw',
    'ann@mail.example;secret;203.0.113.5;80;bob;pw',
    'ann@mail.example,secret,203.0.113.5,80,bob,pw',
    'ann@mail.example:secret;203.0.113.5:80:bob:pw',
    'ann@mail.example:secret:2FA:ann@mail.example:secret:203.0.113.5:80:bob:pw',
])
def test_parse_account_with_proxy(parser, line):
    """Купленный аккаунт одной строкой: логин стал именем, прокси на месте, пароля нигде нет."""
    profile_list = parser.parse_text(line)

    [listed] = profile_list.profiles
    assert (listed.name, listed.fields.proxy) == (
        'ann@mail.example',
        'http://bob:pw@203.0.113.5:80',
    )
    assert listed.warnings == [PACKED_REST_TEXT]
    assert 'secret' not in str(profile_list)


@pytest.mark.parametrize('line', [
    'ann:secret',
    'ann|secret|2FA|ann@mail.example|secret',
    'ann:secret:ann@mail.example:secret',
])
def test_parse_account_without_proxy(parser, line):
    """Логин с паролем без прокси: в имени остаётся только логин."""
    profile_list = parser.parse_text(line)

    assert profile_list.profiles[0].name == 'ann'
    assert 'secret' not in str(profile_list)


@pytest.mark.parametrize('line', [
    # Порт больше 65535, прокси без порта и лишнее поле после прокси.
    'ann:secret:203.0.113.5:99999:bob:secret',
    'ann:secret:gw.example',
    'ann:secret:203.0.113.5:80:bob:secret:2FA',
    # Логин с паролем перед прокси могут быть и от прокси, и от почты.
    'ann:secret:bob:secret:203.0.113.5:80',
    'ann:secret:gateway:8000:bob:secret',
    'ann:secret:[2001:db8::5]:80:bob:secret',
    'ann;secret;gw.example;99999;bob;secret',
    'ann,secret,socks4://bob:secret@203.0.113.5:80',
    # Пароль из цифр похож на порт.
    'ann:12345',
    'ann;https://shop.example;203.0.113.5:99999:bob:secret',
    'ann|secret|[{"name": "sid", "value": "secret"}]',
    'ann:secret:sid=1;lang=secret',
    'ann\tTRUE\t/\tFALSE\t0\tsid\tsecret',
    'ann login: ann password: secret',
    # Пароль бывает и рядом с логином через пробел, и на первом месте.
    'https://shop.example/login:ann:secret',
    'https://shop.example/login:ann:secret:203.0.113.5:80:bob:secret',
    'https://shop.example/login,ann,secret',
    'ann secret ann@mail.example',
    'ann secret1',
    'ann secret,203.0.113.5:80:bob:secret',
    'secret#1:ann',
    'secret!',
    # Почта и год рождения похожи на прокси 'bob:pw@gw.example:1990'.
    'ann:secret:secret:ann@mail.example:1990',
])
def test_parse_unclear_line(parser, line):
    """Строка, в которой неясно, где имя, остаётся за бортом, и её текста не видно нигде."""
    profile_list = parser.parse_text(line)

    assert profile_list.profiles == []
    [left_out] = profile_list.left_out
    assert left_out == (1, '', PACKED_LINE_TEXT, False)
    assert 'secret' not in str(profile_list)


def test_parse_other_line_among_accounts(parser):
    """Одна строка в другом порядке не мешает остальным и не показывает пароль в причине."""
    profile_list = parser.parse_text(
        '203.0.113.5:80:bob:pw,ann,secret\n'
        '203.0.113.6:80:bob:pw,eva,secret\n'
        'kim,secret,203.0.113.7:80:bob:pw\n',
    )

    assert [listed.name for listed in profile_list.profiles] == ['ann', 'eva']
    assert profile_list.left_out == [(3, '', PACKED_LINE_TEXT, False)]
    assert 'secret' not in str(profile_list)


@pytest.mark.parametrize('line', ['Shop Berlin', 'Shop 2', 'Магазин Москва 3'])
def test_parse_words_without_title(parser, line):
    """Имена из нескольких слов просят одну строку «Name», с ней они входят."""
    assert parser.parse_text(line).left_out == [(1, '', PACKED_WORDS_TEXT, False)]
    assert [listed.name for listed in parser.parse_text(f'Name\n{line}').profiles] == [line]


@pytest.mark.parametrize(('titles', 'column'), [
    ('Name', 'column 2'),
    ('Name,', 'column 2'),
    ('Name,Exit', 'Exit'),
])
def test_parse_proxy_without_title(parser, titles, column):
    """Прокси в столбце без знакомого заголовка не теряется молча: профиль вышел бы со своим IP."""
    profile_list = parser.parse_text(f'{titles}\nShop,203.0.113.5:80:bob:secret\nMail,https://shop.example\n')

    assert [listed.name for listed in profile_list.profiles] == ['Mail']
    assert profile_list.left_out == [(2, 'Shop', UNTITLED_PROXY_TEXT.format(title=column), False)]
    assert profile_list.unknown_columns == [column]
    assert 'secret' not in str(profile_list)


@pytest.mark.parametrize('cell', [
    'gateway:8000:bob:secret',
    'gateway:8000',
    'bob:secret@gateway:8000',
    '203.0.113.5:108000:bob:secret',
    'gw.example:10000-10099:bob:secret',
    '[2001:db8::1]:99999',
    'vless://secret@gw.example:443?type=ws',
    '203.0.113.5,8000',
    'gw.example,8000,bob,secret',
])
@pytest.mark.parametrize('titles', ['Name,Exit,A,B,C,Proxy type', 'Name,Exit'])
def test_parse_odd_proxy_without_title(parser, titles, cell):
    """Прокси, который приложение не прочитает, в незнакомом столбце тоже не теряется молча."""
    cells = f'{cell},,,'.split(',')[:4]
    profile_list = parser.parse_text(f'{titles}\nShop,{",".join(cells)},socks5\n')

    assert profile_list.profiles == []
    assert profile_list.left_out == [(2, 'Shop', UNTITLED_PROXY_TEXT.format(title='Exit'), False)]


@pytest.mark.parametrize('cell', [
    'https://shop.example:8443/login',
    'ann@mail.example:12345',
    'otpauth://totp/Shop?secret=JBSWY3DPEHPK3PXP',
    'Mozilla/5.0 (X11; Linux x86_64; rv:109.0) Gecko/20100101',
    'a4:83:e7:11:22:33',
    '2026-12-29T10:30:00',
    '203.0.113.5,DE',
    '120.0.6099.109,1920',
    'Europe,80',
])
def test_parse_other_columns(parser, cell):
    """Почта, адрес страницы, IP выхода и версия в чужих столбцах не похожи на прокси."""
    profile_list = parser.parse_text(f'Name,Exit,More\nShop,{cell}\n')

    assert [listed.proxy for listed in profile_list.profiles] == ['']


@pytest.mark.parametrize(('titles', 'cells', 'proxy'), [
    ('IP,Port', '203.0.113.5,8000', 'http://203.0.113.5:8000'),
    ('Host,Port', 'gw.example,8000', 'http://gw.example:8000'),
    ('Port,IP', '8000,203.0.113.5', 'http://203.0.113.5:8000'),
    ('IP,Country,Port', '203.0.113.5,DE,8000', 'http://203.0.113.5:8000'),
    ('Server IP,Server port,Login,Pass', '203.0.113.5,8000,bob,p@w', 'http://bob:p%40w@203.0.113.5:8000'),
    ('Proxy type,Server,Port', 'socks5,203.0.113.5,1080', 'socks5://203.0.113.5:1080'),
    ('Type,Host,Port,User,Password', 'SOCKS5,gw.example,1080,bob,pw', 'socks5://bob:pw@gw.example:1080'),
    ('IP,Port,Login,Password,Protocol', '203.0.113.5,1080,bob,pw,socks5', 'socks5://bob:pw@203.0.113.5:1080'),
    ('Хост,Порт,Логин,Пароль', 'gw.example,8000,bob,pw', 'http://bob:pw@gw.example:8000'),
    ('Proxy type', 'socks5://bob:pw@203.0.113.5:1080', 'socks5://bob:pw@203.0.113.5:1080'),
    ('Proxy,Port,Login,Password', '203.0.113.5,8000,bob,pw', 'http://bob:pw@203.0.113.5:8000'),
    ('Proxy,IP,Port', 'US 1,203.0.113.5,8000', 'http://203.0.113.5:8000'),
    ('Proxy,Proxy login,Proxy password', '203.0.113.5:80,bob,pw', 'http://bob:pw@203.0.113.5:80'),
    ('IP,Proxy host,Proxy port', '198.51.100.7,203.0.113.5,8000', 'http://203.0.113.5:8000'),
    ('Login,Password,IP,Port', 'ann,secret,203.0.113.5,8000', 'http://203.0.113.5:8000'),
    ('Login,Password,IP,Port,Login,Password', 'ann,secret,203.0.113.5,8000,bob,pw', 'http://bob:pw@203.0.113.5:8000'),
    ('IP,Port,Password', '203.0.113.5,8000,secret', 'http://203.0.113.5:8000'),
    ('IP,Port,Login,Password,Proxy login,Proxy password', '203.0.113.5,8000,ann,secret,bob,pw', 'http://bob:pw@203.0.113.5:8000'),
    ('Proxy IP,Proxy port,Proxy login,Password', '203.0.113.5,8000,bob,pw', 'http://bob:pw@203.0.113.5:8000'),
])
def test_parse_proxy_in_columns(parser, titles, cells, proxy):
    """Прокси собирается из столбцов, логин и пароль аккаунта в него не попадают."""
    profile_list = parser.parse_text(f'Name,{titles}\nShop,{cells}\n')

    assert [listed.fields.proxy for listed in profile_list.profiles] == [proxy]
    assert 'secret' not in str(profile_list)


@pytest.mark.parametrize('text', [
    'Name,Proxy type\nShop,luminati\nMail,noproxy',
    'Name,Proxy type,Server,Port\nShop,socks5,,\nMail,,,',
    'Name,IP,Port,Login,Password\nShop,,8000,bob,secret\nMail,,,,',
    'Name,IP,Port,Login,Password\nShop,,,bob,secret\nMail,,,,',
    'acc_id=1\nname=Shop\nproxytype=luminati\nproxy=\n\n*****\nacc_id=2\nname=Mail\nproxytype=noproxy\nproxy=',
])
def test_parse_proxy_without_address(parser, text):
    """Строка с типом, портом или логином прокси, но без адреса остаётся за бортом с причиной."""
    profile_list = parser.parse_text(text)

    assert [(listed.name, listed.proxy) for listed in profile_list.profiles] == [('Mail', '')]
    assert [
        (left_out.name, left_out.reason)
        for left_out in profile_list.left_out
    ] == [('Shop', PROXY_FORMAT_ERROR)]


def test_parse_account_in_proxy_column(parser):
    """Аккаунт среди одних прокси не становится логином прокси, слова «без прокси» остаются."""
    profile_list = parser.parse_text(
        '203.0.113.5:80:bob:pw\n'
        '203.0.113.6:80:bob:pw\n'
        'ann|secret|bob:pw@203.0.113.7:80\n',
    )

    assert len(profile_list.profiles) == 2
    assert profile_list.left_out == [(3, '', PACKED_LINE_TEXT, False)]
    text = 'ann,203.0.113.5:80\neva,203.0.113.6:80\nkim,noproxy\n'
    assert [listed.proxy for listed in parser.parse_text(text).profiles][2:] == ['']


def test_parse_proxy_in_name_column(parser):
    """Столбец Name с паролем прокси внутри не становится именем, двоеточие в имени остаётся."""
    profile_list = parser.parse_text('name\nann:secret:203.0.113.5:80:bob:pw\nShop: Berlin\n')

    assert [listed.name for listed in profile_list.profiles] == ['Shop: Berlin']
    assert profile_list.left_out == [(2, '', PACKED_LINE_TEXT, False)]


def test_parse_bad_cookies_without_title(parser):
    """Без заголовков нечитаемые cookies оставляют строку за бортом."""
    profile_list = parser.parse_file(ExcelWriter().write([['Shop', '[{"name": "sid"']]))

    assert profile_list.profiles == []
    assert profile_list.left_out[0].reason.startswith('Its cookies cannot be read. ')


@pytest.mark.parametrize(('row', 'reason'), [
    ('Shop,ssh,203.0.113.5:22:bob:pw,', 'Unsupported proxy type ssh'),
    ('Shop,http,no address at all,', 'Unknown proxy format'),
    ('Shop,,,15', IMPORT_SAVED_PROXY_TEXT),
    ('Shop,,http://bob:***@203.0.113.5:80,', IMPORT_HIDDEN_PASSWORD_TEXT),
    ('Shop,,trojan://***@203.0.113.5:443,', HIDDEN_KEY_TEXT),
])
def test_parse_unknown_proxy(parser, row, reason):
    """Профиль с нечитаемым прокси не добавляется: без него сайты увидели бы свой IP человека."""
    profile_list = parser.parse_text(f'name,proxytype,proxy,proxyid\n{row}\n')

    assert profile_list.profiles == []
    assert profile_list.left_out[0].name == 'Shop'
    assert reason in profile_list.left_out[0].reason
    assert 'pw' not in profile_list.left_out[0].reason


def test_parse_link_without_key(parser):
    """Своя таблица показывает ссылку без ключа: сохранённый здесь сервер находится по ней."""
    [entry] = parser.store.add_proxies(
        proxies=[parser.store.parser.parse('trojan://secret@203.0.113.5:443')],
        tags=[],
    )
    [listed] = parser.parse_text('name,proxy\nShop,trojan://***@203.0.113.5:443\n').profiles

    assert listed.fields.proxy == entry.proxy_id


@pytest.mark.parametrize('proxy_type', ['noproxy', 'No proxy', 'Local', 'direct'])
def test_parse_no_proxy(parser, proxy_type):
    """Профиль, который жил без прокси, добавляется без него."""
    listed = parser.parse_text(f'name,proxytype,proxy\nShop,{proxy_type},\n').profiles[0]

    assert (listed.fields.proxy, listed.proxy) == (None, '')


@pytest.mark.parametrize(('cookies', 'warning'), [
    ('sid=1; lang=de', 'Without cookies. '),
    ('Cookie is too long, please export txt', 'Without cookies. AdsPower puts no long cookies'),
    ('[{"name": "sid", "value": "1", "domain": "a.example", "expirationDate": 1}]', 'expired'),
])
def test_parse_bad_cookies(parser, cookies, warning):
    """Нечитаемые cookies не мешают добавить профиль, человек видит причину."""
    text = ExcelWriter().write([['name', 'cookie'], ['Shop', cookies]])

    listed = parser.parse_file(text).profiles[0]

    assert listed.cookies is None
    assert warning in listed.warnings[0]


def test_parse_wrong_page(parser):
    """Адрес, который не открыть, назван в предупреждении, остальные страницы остаются."""
    listed = parser.parse_text('name,tabs\nShop,shop.example notapage\n').profiles[0]

    assert listed.fields.start_urls == ['https://shop.example']
    assert listed.warnings == ['Not a web address: notapage']


@pytest.mark.parametrize(('text', 'message'), [
    ('', 'no profiles here'),
    ('name,proxy\n', 'no profiles here'),
    ('name\n' + 'Shop\n' * (IMPORT_PROFILE_LIMIT + 1), 'at most 2000'),
])
def test_parse_nothing(parser, text, message):
    """Пустой и слишком длинный список отвечают текстом, а не пустым окном."""
    with pytest.raises(CellFileError, match=message):
        parser.parse_text(text)


def list_names(profile_list: ProfileList) -> list[str]:
    """Имена будущих профилей."""
    return [listed.name for listed in profile_list.profiles]


def test_plan_taken_names(importer):
    """Занятые имена пропускаются или получают номер, повтор внутри файла получает номер всегда."""
    importer.store.save_profile(Profile(name='Shop'))
    profile_list = importer.parser.parse_text('name\nshop\nBar\nbar\nBar 2\n')

    skipped = importer.plan(profile_list)
    numbered = importer.plan(profile_list, renames_taken=True)

    assert list_names(skipped) == ['Bar', 'bar 3', 'Bar 2']
    assert skipped.left_out == [(2, 'shop', IMPORT_TAKEN_TEXT, True)]
    assert list_names(numbered) == ['shop 2', 'Bar', 'bar 3', 'Bar 2']
    assert numbered.profiles[0].warnings == ['The name is taken, the profile is called shop 2']


def test_plan_empty_names(importer):
    """Строка без имени получает следующее свободное."""
    importer.store.save_profile(Profile(name='Profile 1'))
    profile_list = importer.parser.parse_text('proxy,name\n203.0.113.5:80,\n203.0.113.6:80,\n')

    assert list_names(importer.plan(profile_list)) == ['Profile 2', 'Profile 3']


async def test_add_profiles(importer, monkeypatch):
    """Профили сохраняются с прокси, тегами и страницами, упавшие cookies не мешают следующему."""
    saved_ids = []

    async def save_cookies(profile, session, parsed, replace):
        saved_ids.append(profile.profile_id)
        if len(saved_ids) == 1:
            raise OSError('The disk is full')

        return SavedCookies(saved=len(parsed.cookies), skipped=[])

    monkeypatch.setattr(importer.manager.cookie_jar, 'save', save_cookies)
    rows = [['name', 'proxy', 'tags', 'notes', 'tab', 'cookie']] + [
        [name, '203.0.113.5:80:bob:pw', 'shop', '=note', 'shop.example', COOKIES]
        for name in ('A', 'B')
    ]
    planned = importer.plan(importer.parser.parse_file(ExcelWriter().write(rows)))

    [added] = [group async for group in importer.add(planned.profiles)]

    first, second = importer.store.list_profiles()
    assert (first.name, first.tags, first.notes) == ('A', ['shop'], '=note')
    assert first.start_urls == ['https://shop.example']
    assert first.proxy_id == second.proxy_id
    assert [(profile.name, profile.cookie_count) for profile in added] == [('A', 0), ('B', 1)]
    assert added[0].warnings == ['Without cookies. The disk is full']
    assert [importer.manager.history.list_events(profile.profile_id)[0].cookie_count for profile in added[1:]] == [1]
    assert not list(importer.store.profiles_path.glob('*/importing'))


async def test_stopped_import_leaves_no_half(importer, monkeypatch):
    """Пока cookies пишутся, профиля ещё нет, а прерванный импорт не оставляет ни профиля, ни папки."""
    is_writing = asyncio.Event()

    async def save_cookies(profile, session, parsed, replace):
        path = importer.store.determine_browser_path(profile) / 'Default/Cookies'
        path.parent.mkdir(parents=True)
        path.write_text('cookies')
        is_writing.set()
        await asyncio.sleep(3600.0)

    monkeypatch.setattr(importer.manager.cookie_jar, 'save', save_cookies)
    table = ExcelWriter().write([['name', 'cookie'], ['A', COOKIES], ['B', COOKIES]])
    planned = importer.plan(importer.parser.parse_file(table))
    run = asyncio.create_task(anext(importer.add(planned.profiles)))
    await is_writing.wait()
    assert importer.store.list_profiles() == Store(importer.store.data_path).list_profiles() == []
    assert len(list(importer.store.profiles_path.glob('*/importing'))) == 2
    await importer.manager.stop_all()
    with pytest.raises(asyncio.CancelledError):
        await run
    assert importer.store.list_profiles() == []
    assert not list(importer.store.profiles_path.glob('*/browser'))


async def test_group_gets_different_devices(importer, monkeypatch):
    """Профили одной группы ещё не сохранены, но устройства у них разные."""
    monkeypatch.setattr('sys.platform', 'darwin')
    listed = importer.parser.parse_text('name;os\nA;\nB;\nC;').profiles
    group = [
        profile._replace(fields=ProfileFields(os='windows', browser='abs'))
        for profile in listed
    ]
    drafts = importer._generate_drafts(group=group, template=None)
    traits = [importer.store.catalog.determine_traits(draft) for draft in drafts]
    assert len(set(map(str, traits))) == 3


def test_write_table(store):
    """В таблице нет пароля и ссылки прокси, формула из заметки не запустится, файл читается назад."""
    proxy = store.proxy_by_id[add_proxy(store, url='http://bob:secret@203.0.113.5:80')]
    proxy.rotate_url = 'https://proxy.example/change?key=hidden'
    proxy.check = ProxyCheck(
        is_ok=True,
        geo=GeoInfo(ip='203.0.113.5', country_code='DE', timezone='Europe/Berlin'),
    )
    store.save_profile(Profile(
        name='Shop',
        proxy_id=proxy.proxy_id,
        tags=['a', 'b'],
        notes='=HYPERLINK("https://a.example")',
        start_urls=['https://a.example', 'https://b.example'],
    ))
    store.save_profile(Profile(name='Temporary', throwaway=True))

    text = ProfileTable(store).write()

    assert 'secret' not in text
    assert 'hidden' not in text
    row = next(csv.DictReader(io.StringIO(text)))
    assert row['Proxy'] == 'http://bob:***@203.0.113.5:80'
    assert row['Country'] == 'DE'
    assert row['Notes'].startswith("'=")
    listed, = ProfileListParser(store).parse_text(text).profiles
    assert listed.name == 'Shop'
    assert listed.fields == ProfileFields(
        proxy=proxy.proxy_id,
        start_urls=['https://a.example', 'https://b.example'],
        tags=['a', 'b'],
        notes='=HYPERLINK("https://a.example")',
    )


@pytest.mark.parametrize('piece', ['a', ':', '|', '-a', '[:', '1'])
@pytest.mark.parametrize('table', ['ann {}\nkim', 'ann;{};x\nkim;b;c', 'name;proxy\n{};\nkim;', 'name;proxy\nann;{}\nkim;'])
def test_huge_cell_stays_out(parser, table, piece):
    """Ячейка в сотни тысяч букв не вешает программу: строка остаётся за бортом, соседняя на месте."""
    started_at = monotonic()
    found = parser.parse_text(table.format((piece * 200_000)[:200_000]))
    assert ([profile.name for profile in found.profiles], len(found.left_out)) == (['kim'], 1)
    assert monotonic() - started_at < 10.0


def test_many_commas_in_pages(parser):
    """Запятые без адресов между ними разбираются сразу, а не минуты."""
    started_at = monotonic()
    [profile] = parser.parse_text(f'name;url\nann;https://a.example/{"," * 200_000}').profiles
    assert profile.name == 'ann'
    assert monotonic() - started_at < 10.0
