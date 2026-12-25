import sys

import pytest

from antidetect.http_identity import HttpIdentity
from antidetect.proxy import ProxyParser

VALUES = {
    'userAgent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/159.0.0.0 Safari/537.36',
    'brands': [
        {'brand': 'Google Chrome', 'version': '159'},
        {'brand': 'Not/A)Brand', 'version': '8'},
        {'brand': 'Chromium', 'version': '159'},
    ],
    'mobile': False,
    'platform': 'Windows',
    'languages': ['de-DE', 'de', 'en-US', 'en'],
}


def test_headers_follow_the_browser():
    """Заголовки личности — те же строки, что шлёт браузер."""
    identity = HttpIdentity.from_browser(values=VALUES, cookies=[], proxy=None)
    assert identity.headers == {
        'sec-ch-ua': '"Google Chrome";v="159", "Not/A)Brand";v="8", "Chromium";v="159"',
        'sec-ch-ua-mobile': '?0',
        'sec-ch-ua-platform': '"Windows"',
        'user-agent': VALUES['userAgent'],
        'accept-language': 'de-DE,de;q=0.9,en-US;q=0.8,en;q=0.7',
    }
    assert identity.impersonate == 'chrome'


def test_accept_language_quality_stops_at_tenth():
    """Как в Chrome: вес падает на 0.1 и не опускается ниже 0.1."""
    languages = [f'l{index}' for index in range(12)]
    header = HttpIdentity.generate_accept_language(languages)
    assert header.startswith('l0,l1;q=0.9,l2;q=0.8')
    assert header.endswith('l9;q=0.1,l10;q=0.1,l11;q=0.1')


@pytest.mark.parametrize(('proxy', 'expected'), [
    ('socks5://user:p%40ss@10.0.0.1:1080', 'socks5h://user:p%40ss@10.0.0.1:1080'),
    ('http://10.0.0.1:3128', 'http://10.0.0.1:3128'),
    (None, None),
])
def test_proxy_keeps_login(proxy, expected):
    """Клиент идёт через прокси профиля с логином; имена резолвит SOCKS5-прокси."""
    parsed = ProxyParser().parse_optional(proxy)
    assert HttpIdentity.generate_proxy_url(parsed) == expected


def test_cookies_go_to_the_jar():
    """Cookies контекста попадают в сессию с доменом и путём."""
    identity = HttpIdentity.from_browser(
        values=VALUES,
        cookies=[{'name': 'sid', 'value': '1', 'domain': '.example.com', 'path': '/a', 'secure': True}],
        proxy=None,
    )
    calls = []

    class Jar:
        def set(self, *args, **kwargs):
            calls.append((args, kwargs))

    identity._fill_cookies(Jar())
    assert calls == [(('sid', '1'), {'domain': '.example.com', 'path': '/a', 'secure': True})]


@pytest.mark.parametrize(('system', 'default', 'options', 'expected'), [
    ('darwin', '/private/etc/ssl/cert.pem', {}, 'certifi'),
    ('darwin', '/private/etc/ssl/cert.pem', {'verify': False}, False),
    # Человек назвал свой файл в SSL_CERT_FILE: его и берём.
    ('darwin', '/Users/ann/company.pem', {}, None),
    ('linux', '/etc/ssl/cert.pem', {}, None),
])
def test_session_knows_new_roots(
    monkeypatch: pytest.MonkeyPatch, system: str, default: str, options: dict, expected: str | bool | None,
):
    """Сессия на Маке не открывала example.com, а браузер открывал: в списке корней macOS нет новых."""
    certifi = pytest.importorskip('certifi')
    curl = pytest.importorskip('curl_cffi.curl')
    monkeypatch.setattr(sys, 'platform', system)
    monkeypatch.setattr(curl, 'DEFAULT_CACERT', default)
    verify = HttpIdentity._add_certificates(options).get('verify')
    assert verify == (certifi.where() if expected == 'certifi' else expected)
