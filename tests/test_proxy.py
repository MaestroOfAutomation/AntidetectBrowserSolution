import pytest

from antidetect.proxy import ProxyFormatError, ProxyListError, ProxyParser


@pytest.mark.parametrize(
    ('text', 'url'),
    [
        ('socks5://user:pass@1.2.3.4:1080', 'socks5://user:pass@1.2.3.4:1080'),
        ('socks5h://1.2.3.4:1080', 'socks5://1.2.3.4:1080'),
        ('http://1.2.3.4:8080', 'http://1.2.3.4:8080'),
        ('https://1.2.3.4:8080', 'http://1.2.3.4:8080'),
        ('HTTP://1.2.3.4:8080', 'http://1.2.3.4:8080'),
        ('socks5://[2001:db8::1]:1080', 'socks5://[2001:db8::1]:1080'),
        ('user:pass@[2001:db8::1]:8080', 'http://user:pass@[2001:db8::1]:8080'),
        ('[2001:db8::1]:8080', 'http://[2001:db8::1]:8080'),
        ('[2001:db8::1]:8080:user:pass', 'http://user:pass@[2001:db8::1]:8080'),
        ('1.2.3.4:3128', 'http://1.2.3.4:3128'),
        ('1.2.3.4:8080:user:pass', 'http://user:pass@1.2.3.4:8080'),
        ('user:pass:1.2.3.4:8080', 'http://user:pass@1.2.3.4:8080'),
        ('bob:1234:proxy.example:8080', 'http://bob:1234@proxy.example:8080'),
        ('bob:123456:1.2.3.4:8080', 'http://bob:123456@1.2.3.4:8080'),
        ('localhost:8080:bob:1234', 'http://bob:1234@localhost:8080'),
        ('localhost:8080:bob.de:1234', 'http://bob.de:1234@localhost:8080'),
        ('gateway:8080:bob.de:123456', 'http://bob.de:123456@gateway:8080'),
        ('1.2.3.4:8080:bob.de:1234', 'http://bob.de:1234@1.2.3.4:8080'),
        ('[2001:db8::1]:8080:bob.de:1234', 'http://bob.de:1234@[2001:db8::1]:8080'),
        ('user:pass@1.2.3.4:8080', 'http://user:pass@1.2.3.4:8080'),
        ('socks5:1.2.3.4:1080:user:pass', 'socks5://user:pass@1.2.3.4:1080'),
        ('socks5:[2001:db8::1]:1080:user:pass', 'socks5://user:pass@[2001:db8::1]:1080'),
        # Так отдаёт адреса панель Evomi.
        ('socks5://gw.example:1002:user:pass_country-DE', 'socks5://user:pass_country-DE@gw.example:1002'),
        ('http://user:pass:1.2.3.4:8080', 'http://user:pass@1.2.3.4:8080'),
        ('https://[2001:db8::1]:8080:user:pass', 'http://user:pass@[2001:db8::1]:8080'),
        ('socks5://gw.example:1002:user:p@s/s[1', 'socks5://user:p%40s%2Fs%5B1@gw.example:1002'),
        ('gw.example:1002:user:p@ss', 'http://user:p%40ss@gw.example:1002'),
        ('http://user:p:ss@gw.example:1002', 'http://user:p%3Ass@gw.example:1002'),
        ('http://user:12#s@gw.example:1002', 'http://user:12%23s@gw.example:1002'),
        ('socks5://user:p/s?s[]%41@gw.example:1002/', 'socks5://user:p%2Fs%3Fs%5B%5DA@gw.example:1002'),
        ('  http://u%40mail:p%3Ass@host.example:80  ', 'http://u%40mail:p%3Ass@host.example:80'),
    ],
)
def test_parse_known_forms(text: str, url: str):
    """Все форматы из подсказки GUI и формат 1.x дают один и тот же URL."""
    assert ProxyParser().parse(text).url == url


@pytest.mark.parametrize(
    ('text', 'url'),
    [
        ('1.2.3.4\t8080\tuser\tpass', 'http://user:pass@1.2.3.4:8080'),
        ('1.2.3.4:8080\tuser\tpass', 'http://user:pass@1.2.3.4:8080'),
        ('1.2.3.4 8080 user pass', 'http://user:pass@1.2.3.4:8080'),
        ('1.2.3.4:8080 user:pass', 'http://user:pass@1.2.3.4:8080'),
        ('1.2.3.4:8080 user:1234', 'http://user:1234@1.2.3.4:8080'),
        ('1.2.3.4;8080;user;pass', 'http://user:pass@1.2.3.4:8080'),
        ('"1.2.3.4","8080","user","pass"', 'http://user:pass@1.2.3.4:8080'),
        ('1.2.3.4\t1080\tuser\tpass\tSOCKS5', 'socks5://user:pass@1.2.3.4:1080'),
        ('socks5 1.2.3.4:1080', 'socks5://1.2.3.4:1080'),
        ('socks5://1.2.3.4:1080\tuser\tpass', 'socks5://user:pass@1.2.3.4:1080'),
        ('1.2.3.4\t8080\t\t', 'http://1.2.3.4:8080'),
        ('1.2.3.4\t8080\tbob@mail.example\tpass', 'http://bob%40mail.example:pass@1.2.3.4:8080'),
        ('"http://user:pass@1.2.3.4:8080",', 'http://user:pass@1.2.3.4:8080'),
        ('\ufeff1.2.3.4:8080:user:pass\u200b', 'http://user:pass@1.2.3.4:8080'),
        # Пробел, точка с запятой и запятая внутри пароля остаются его частью.
        ('1.2.3.4:8080:user:pa ss', 'http://user:pa%20ss@1.2.3.4:8080'),
        ('user:pa ss@1.2.3.4:8080', 'http://user:pa%20ss@1.2.3.4:8080'),
        ('http://user:pa ss@1.2.3.4:8080', 'http://user:pa%20ss@1.2.3.4:8080'),
        ('user:pa;s,s@1.2.3.4:8080', 'http://user:pa%3Bs%2Cs@1.2.3.4:8080'),
    ],
)
def test_parse_copied_from_table(text: str, url: str):
    """Строка из таблицы, CSV, списка Python и мессенджера читается, как если бы её набрали руками."""
    assert ProxyParser().parse(text).url == url


@pytest.mark.parametrize(
    ('text', 'urls'),
    [
        ("curl -x 1.2.3.4:8080 -U 'bob:p:s' https://ip.example", ['http://bob:p%3As@1.2.3.4:8080']),
        ('$ curl --proxy http://1.2.3.4:8080 --proxy-user bob:pw https://a.example', ['http://bob:pw@1.2.3.4:8080']),
        ('curl -x socks5h://bob:pw@1.2.3.4:1080 https://a.example', ['socks5://bob:pw@1.2.3.4:1080']),
        ('curl --socks5-hostname 1.2.3.4:1080 -U bob:pw https://a.example', ['socks5://bob:pw@1.2.3.4:1080']),
        ('curl.exe -sx 1.2.3.4:8080 -Ubob:pw https://a.example', ['http://bob:pw@1.2.3.4:8080']),
        ('curl -x 1.2.3.4:8080 \\\n  -U "bob:p@ss" \\\n  https://a.example', ['http://bob:p%40ss@1.2.3.4:8080']),
        ('curl -x 1.2.3.4:80 https://a.example\ncurl -x 1.2.3.4:81 https://a.example', ['http://1.2.3.4:80', 'http://1.2.3.4:81']),
        ('Host: 1.2.3.4\nPort: 8080\nUser: bob\nPass: p@ss:1', ['http://bob:p%40ss%3A1@1.2.3.4:8080']),
        ('host: 1.2.3.4 port: 8080 user: bob pass: pw', ['http://bob:pw@1.2.3.4:8080']),
        ('host:pw:1.2.3.4:8080\nip:pw:gw.example:8000-8010', ['http://host:pw@1.2.3.4:8080', 'http://ip:pw@gw.example:8000-8010']),
        ('Type: SOCKS5\nIP: 1.2.3.4:1080\n\nLogin: bob\nPassword: pw', ['socks5://bob:pw@1.2.3.4:1080']),
        ('Хост: 1.2.3.4\nПорт: 8080\nЛогин: bob\nПароль: pw', ['http://bob:pw@1.2.3.4:8080']),
        ('Host: 1.2.3.4\nPort: 80\nHost: 1.2.3.5\nPort: 81\n1.2.3.6:82', ['http://1.2.3.4:80', 'http://1.2.3.5:81', 'http://1.2.3.6:82']),
        ('Host: 1.2.3.4 Port: 80 User: bob Pass: pw https://a.example/rotate', ['http://bob:pw@1.2.3.4:80']),
        # Обычная строка, у которой логин или хост зовётся как подпись.
        ('user:pass@1.2.3.4:80\nHost: 1.2.3.5\nPort: 81', ['http://user:pass@1.2.3.4:80', 'http://1.2.3.5:81']),
        ('server:8080:bob:1234', ['http://bob:1234@server:8080']),
        ('login:password:1.2.3.4:8080', ['http://login:password@1.2.3.4:8080']),
    ],
)
def test_parse_copied_from_provider(text: str, urls: list[str]):
    """Команда curl и блок «Host: … Port: …» со страницы продавца читаются как обычный адрес."""
    pasted, bad_lines = ProxyParser().parse_lines(text)
    assert ([line.proxy.url for line in pasted], bad_lines) == (urls, [])


@pytest.mark.parametrize('text', [
    'curl https://a.example',
    "curl -x 'broken",
    'curl --socks4 1.2.3.4:1080 https://a.example',
    'curl -x socks4://1.2.3.4:1080 https://a.example',
    'Host: 1.2.3.4\nUser: bob',
    'Type: vless\nHost: 1.2.3.4\nPort: 443',
    'host: 1.2.3.4 port: 80 host: 1.2.3.5 port: 81',
])
def test_unclear_copy_is_reported(text: str):
    """Непонятная команда или блок возвращается теми же строками: окно и API покажут, что не прочиталось."""
    assert ProxyParser().parse_lines(text) == ([], text.splitlines())


@pytest.mark.parametrize(
    'text',
    [
        'user:pass@1.2.3.4:8080 user:pass@203.0.113.5:8080',
        '1.2.3.4:8080:user:pass 203.0.113.5:8080:user:pass',
        '1.2.3.4:8080, 203.0.113.5:8080',
        'http://user:pass@1.2.3.4:8080\nhttp://user:pass@203.0.113.5:8080/',
    ],
)
def test_several_proxies_are_not_one(text: str):
    """Однострочное поле склеивает вставленные строки пробелом: это список, а не прокси с длинным паролем."""
    with pytest.raises(ProxyListError):
        ProxyParser().parse_line(text)


@pytest.mark.parametrize(
    'text',
    [
        '"1.2.3.4:8080',
        '1. 1.2.3.4:8080:user:pass',
        '- 1.2.3.4:8080',
        'DE 1.2.3.4:8080:user:pass',
        '1.2.3.4:8080:user:pass\tGermany',
        '1.2.3.4\t8080\tuser\tpass\tGermany',
        'ssh://user:pass@1.2.3.4:22',
        'not a proxy',
        '[2001:db8::1]',
        'ftp://1.2.3.4:21',
        '1.2.3.4',
        '1.2.3.4:99999',
        'socks5://1.2.3.4',
        'socks5://2001:db8::1:1080',
        ':8080',
        '2001:db8::1',
        '[gw:example]:80',
        'shop.example/list:80',
        'bob:secret@shop.example/list:80',
    ],
)
def test_parse_rejects_unknown_forms(text: str):
    """Строка без хоста, порта или с чужой схемой — ошибка формата."""
    with pytest.raises(ProxyFormatError):
        ProxyParser().parse(text)


@pytest.mark.parametrize(
    'text',
    [
        'GW.example:8080:bob:secret',
        'bob:secret@GW.example:8080',
        'bob@gw.example:8080',
        'gw.example:8080:bob:',
        ':secret@gw.example:8080',
        'gw.example:8080::',
        'GW.example:10000-10099:bob:secret',
    ],
)
def test_parse_survives_saving(text: str):
    """Адрес из файла равен вставленному, иначе скрипт сохраняет прокси ещё раз при каждом запуске."""
    proxy = ProxyParser().parse(text)
    assert ProxyParser().parse(proxy.url) == proxy


@pytest.mark.parametrize(
    'text',
    [
        'socks5://gw.example:80a:user:S3cret',
        'socks5://gw.example:1080:user:S3cret:more',
        'http://user:S3cret@gw.example',
        'http://user@gw.example:S3cret',
        'http://user:S3cret[x@gw.example',
        'http://user\uff1aS3cret:x@gw.example:80',
        'gw.example:80a:user:S3cret',
        'gw.example:80:S3cret',
        'user:S3cret@gw.example:80a',
        'user:S3cret@:80',
        '[2001:db8::1]:80a:user:S3cret',
        '[2001:db8::1:user:S3cret',
        'user:200-100:gw.example:S3cret',
        'socks5:gw.example:80a:user:S3cret',
        'S3cret:77777:gw.example:80a',
    ],
)
def test_error_repeats_no_password(text: str):
    """Ошибка о формате попадает в вывод скрипта: пароля в ней нет, где бы он ни стоял."""
    with pytest.raises(ProxyFormatError) as failure:
        ProxyParser().parse(text)
    assert not any(secret in str(failure.value) for secret in ('S3cret:', ':S3cret', 'S3cret@', '77777'))


def test_socks4_rejected_with_reason():
    """SOCKS4 не проверить и не передать в Chrome с паролем: строка отклоняется с причиной."""
    with pytest.raises(ProxyFormatError, match='Unsupported proxy type socks4: use http or socks5'):
        ProxyParser().parse('socks4://1.2.3.4:1080')


def test_parse_lines_skips_comments_and_reports_bad_lines():
    """Вставленный список: пустые строки и комментарии пропускаются, плохие строки возвращаются."""
    pasted, bad_lines = ProxyParser().parse_lines(
        '# мои прокси\n\nsocks5://a:b@1.1.1.1:1080\nbroken\n2.2.2.2:8080\n',
    )
    assert [line.proxy.url for line in pasted] == ['socks5://a:b@1.1.1.1:1080', 'http://2.2.2.2:8080']
    assert bad_lines == ['broken']


@pytest.mark.parametrize(('line', 'shown'), [
    ('not a proxy', 'not***'),
    ('broken', 'broken'),
    ('http://bob:s3cret[x@203.0.113.9', 'http://bob***'),
    ('http://bob\uff1as3cret@203.0.113.9:80', 'http://bob***'),
    ('203.0.113.9:80a:bob:s3cret', '203.0.113.9***'),
    ('203.0.113.9:80@bob:s3cret', '203.0.113.9***'),
    ('bob;s3cret;203.0.113.9;80', 'bob***'),
    ('ssr://MjAzLjAuMTEzLjk6ODA6cGFzcw', 'ssr://***'),
    ('naive+https://s3cret@203.0.113.9', 'naive+https://***'),
])
def test_bad_line_masked(line: str, shown: str):
    """Строку, которая не прокси, видно до места, где может начаться пароль."""
    assert ProxyParser.mask_line(line) == shown


def test_masked_hides_password():
    """В списках и логах пароль не показывается."""
    proxy = ProxyParser().parse('socks5://user:secret@1.2.3.4:1080')
    assert proxy.masked == 'socks5://user:***@1.2.3.4:1080'
    assert proxy.server == 'socks5://1.2.3.4:1080'


@pytest.mark.parametrize(
    ('settings', 'url'),
    [
        (
            {'server': 'socks5://1.2.3.4:1080', 'username': 'u@mail', 'password': 'p:ss'},
            'socks5://u%40mail:p%3Ass@1.2.3.4:1080',
        ),
        ({'server': '1.2.3.4:3128'}, 'http://1.2.3.4:3128'),
        ({'server': 'http://user:pass@1.2.3.4:8080'}, 'http://user:pass@1.2.3.4:8080'),
    ],
)
def test_parse_playwright_proxy_dict(settings: dict, url: str):
    """Словарь прокси Playwright и Camoufox даёт тот же прокси, логин с @ и : не ломает адрес."""
    assert ProxyParser().parse_settings(settings).url == url


@pytest.mark.parametrize(
    'text',
    [
        'proxy.example:10000-10099:bob:secret',
        'bob:secret@proxy.example:10000-10099',
        'http://bob:secret@proxy.example:10000-10099',
        'http:proxy.example:10000-10099:bob:secret',
    ],
)
def test_parse_port_range(text: str):
    """Диапазон портов читается во всех формах, у каждого порта получается обычный прокси."""
    proxy = ProxyParser().parse(text)
    assert proxy.url == 'http://bob:secret@proxy.example:10000-10099'
    assert ProxyParser().parse(proxy.url) == proxy
    assert (proxy.ports.start, len(proxy.ports)) == (10000, 100)
    assert proxy.take_port(10007).url == 'http://bob:secret@proxy.example:10007'
    assert proxy.masked == 'http://bob:***@proxy.example:10000-10099'


@pytest.mark.parametrize('ports', ['10099-10000', '10000-10000', '10000-70000', '10000-'])
def test_parse_rejects_bad_range(ports: str):
    """Диапазон задом наперёд, из одного порта или за пределами портов — ошибка формата."""
    with pytest.raises(ProxyFormatError):
        ProxyParser().parse(f'proxy.example:{ports}:bob:secret')


def test_password_like_range_stays_password():
    """Пароль «100-200» перед адресом — это пароль, а не порты."""
    proxy = ProxyParser().parse('bob:100-200:proxy.example:8080')
    assert (proxy.host, proxy.port, proxy.password, proxy.last_port) == ('proxy.example', 8080, '100-200', None)


@pytest.mark.parametrize(('line', 'url'), [
    ('1.2.3.4:8080 # Germany', 'http://1.2.3.4:8080'),
    ('1.2.3.4 8080 # fast, checked today', 'http://1.2.3.4:8080'),
    ('socks5://1.2.3.4:1080 # DE', 'socks5://1.2.3.4:1080'),
    ('1.2.3.4\t8080\tbob\t#secret', 'http://bob:%23secret@1.2.3.4:8080'),
    ('1.2.3.4:8080:US:elite', 'http://US:elite@1.2.3.4:8080'),
])
def test_note_after_address_is_no_login(line: str, url: str):
    """Примечание после «#» отрезано, а пароль с «#» и логин из двух букв через двоеточие остаются."""
    assert ProxyParser().parse(line).url == url


@pytest.mark.parametrize('line', [
    '1.2.3.4:8080 US elite', '1.2.3.4:80 - 120ms', '1.2.3.4,8080,DE,Germany', '1.2.3.4\t8080\tUS\telite',
    '{"server":"http://1.2.3.4:80"}', '1.2.3.4:8080|https://rot.example/x',
])
def test_line_of_free_list_is_refused(line: str):
    """Страна и скорость из бесплатного списка становились логином и паролем, а пустой тип назывался в ошибке."""
    with pytest.raises(ProxyFormatError) as failure:
        ProxyParser().parse(line)
    assert type(failure.value) is ProxyFormatError


@pytest.mark.parametrize('address', ['proxy.example:8080:bob:secret', 'proxy.example\t8080\tbob\tsecret'])
@pytest.mark.parametrize('separator', [' ', '|', ' | ', ';', '\t', '['])
def test_parse_line_with_rotation_link(address: str, separator: str):
    """Ссылка смены IP после прокси отделяется в любой записи продавцов."""
    link = 'https://modem.example/change?key=a:b@c'
    line = f'{address}{separator}{link}' + (']' if separator == '[' else '')
    pasted = ProxyParser().parse_line(line)
    assert pasted.proxy.url == 'http://bob:secret@proxy.example:8080'
    assert pasted.rotate_url == link
    assert ProxyParser().parse_line('http://bob:secret@proxy.example:8080').rotate_url is None
