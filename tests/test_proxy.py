import pytest

from antidetect.proxy import ProxyFormatError, ProxyParser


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
        ('1.2.3.4:3128', 'http://1.2.3.4:3128'),
        ('1.2.3.4:8080:user:pass', 'http://user:pass@1.2.3.4:8080'),
        ('user:pass:1.2.3.4:8080', 'http://user:pass@1.2.3.4:8080'),
        ('user:pass@1.2.3.4:8080', 'http://user:pass@1.2.3.4:8080'),
        ('socks5:1.2.3.4:1080:user:pass', 'socks5://user:pass@1.2.3.4:1080'),
        ('  http://u%40mail:p%3Ass@host.example:80  ', 'http://u%40mail:p%3Ass@host.example:80'),
    ],
)
def test_parse_known_forms(text: str, url: str):
    """Все форматы из подсказки GUI и формат 1.x дают один и тот же URL."""
    assert ProxyParser().parse(text).url == url


@pytest.mark.parametrize(
    'text',
    ['not a proxy', 'ftp://1.2.3.4:21', '1.2.3.4', '1.2.3.4:99999', 'socks5://1.2.3.4'],
)
def test_parse_rejects_unknown_forms(text: str):
    """Строка без хоста, порта или с чужой схемой — ошибка формата."""
    with pytest.raises(ProxyFormatError):
        ProxyParser().parse(text)


def test_socks4_rejected_with_reason():
    """SOCKS4 не проверить и не передать в Chrome с паролем: строка отклоняется с причиной."""
    with pytest.raises(ProxyFormatError, match='Unsupported proxy type socks4: use http or socks5'):
        ProxyParser().parse('socks4://1.2.3.4:1080')


def test_parse_lines_skips_comments_and_reports_bad_lines():
    """Вставленный список: пустые строки и комментарии пропускаются, плохие строки возвращаются."""
    proxies, bad_lines = ProxyParser().parse_lines(
        '# мои прокси\n\nsocks5://a:b@1.1.1.1:1080\nbroken\n2.2.2.2:8080\n',
    )
    assert [proxy.url for proxy in proxies] == ['socks5://a:b@1.1.1.1:1080', 'http://2.2.2.2:8080']
    assert bad_lines == ['broken']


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
