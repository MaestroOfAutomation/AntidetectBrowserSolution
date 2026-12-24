import asyncio
import json
import re
import string
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import pytest
from aiohttp_socks import ProxyConnector, ProxyError

from antidetect.browser import ChromeSetup
from antidetect.constants import REROUTE_S_BY_HOST, STICKY_PROVIDERS
from antidetect.exit_renewal import ExitRenewal
from antidetect.geo import GeoLocator, GeoLookupError
from antidetect.proxy import ProxyParser
from antidetect.relay import SocksRelay
from antidetect.sticky import (
    ExitWatcher,
    SteadySearch,
    StickyLoginBuilder,
    StickySessionError,
    StickySessions,
    StickyTemplateError,
)
from antidetect.store import Store
from antidetect.structures import (
    BrowserKind,
    ExitProbe,
    ExitState,
    GeoInfo,
    Profile,
    Proxy,
    ProxyCheck,
    Settings,
    StickyExit,
    StickyLogin,
    StickyState,
)
from tests.provider_proxy import ProviderProxy

KEY = 'a' * 32
PLACES = {
    'de': ('203.0.113.1', 'DE', 'Europe/Berlin'),
    'de2': ('203.0.113.2', 'DE', 'Europe/Berlin'),
    'us': ('198.51.100.1', 'US', 'America/New_York'),
}


def build(url: str, template: str | None = None, key: str = KEY) -> StickyLogin:
    """Логин прокси с id сессии."""
    return StickyLoginBuilder().build(proxy=ProxyParser().parse(url), template=template, key=key)


def make_geo(place: str) -> GeoInfo:
    """Выход из документационных адресов."""
    ip, country_code, timezone = PLACES[place]

    return GeoInfo(ip=ip, country_code=country_code, timezone=timezone, latitude=1.5, longitude=2.5, source='test')


class FakeLocator:
    """Прокси-проверка без сети: адрес выхода задаёт тест."""

    def __init__(self, places: list[str]):
        self.places = places
        self.logins = []

    async def check_proxy(self, proxy) -> ProxyCheck:
        """Возвращает следующее место и запоминает логин."""
        self.logins.append(proxy.username)

        return ProxyCheck(is_ok=True, geo=make_geo(self.places.pop(0)))

    async def watch_proxy(self, proxy) -> ProxyCheck:
        """Проверка вместе с наблюдением за сменой адреса."""
        return await self.check_proxy(proxy)


@pytest.mark.parametrize(
    ('url', 'provider', 'login'),
    [
        (
            'http://brd-customer-c1-zone-z1-country-de:pw@brd.superproxy.io:33335',
            'Bright Data',
            r'brd-customer-c1-zone-z1-country-de-session-\w{12}-const:pw',
        ),
        (
            'http://brd-customer-c1-zone-z1-const:pw@brd.superproxy.io:33335',
            'Bright Data',
            r'brd-customer-c1-zone-z1-session-\w{12}-const:pw',
        ),
        ('http://customer-bob-cc-de:pw@pr.oxylabs.io:7777', 'Oxylabs', r'customer-bob-cc-de-sessid_oneip-\w{12}-sesstime-1440:pw'),
        (
            'http://customer-bob-sesstime-20:pw@us-pr.oxylabs.io:10000',
            'Oxylabs',
            r'customer-bob-sessid_oneip-\w{12}-sesstime-1440:pw',
        ),
        ('http://user-bob:pw@gate.decodo.com:7000', 'Decodo', r'user-bob-session_iplock-\w{12}-sessionduration-1440:pw'),
        ('socks5://bob:pw_country-de@geo.iproyal.com:12321', 'IPRoyal', r'bob:pw_country-de_session-\w{8}_lifetime-7d_killswitch-1'),
        ('http://package-1-country-de:pw@proxy.soax.com:5000', 'SOAX', r'package-1-country-de-sessionid-\w{12}-sessionlength-3600:pw'),
        ('http://bob-country-de:pw@proxy.soax.com:1337', 'SOAX', r'bob-country-de-session-\w{12}-bind-node:pw'),
        (
            'http://bob-country-de-rotate-timed_5m-onerror-replace:pw@proxy.soax.com:1337',
            'SOAX',
            r'bob-country-de-session-\w{12}-bind-node:pw',
        ),
        ('http://bob-res-us:pw@gw.netnut.net:5959', 'NetNut', r'bob-res-us-sid-[1-9]{8}:pw'),
        ('http://bob-us:pw@p.webshare.io:80', 'Webshare', r'bob-us-[1-9]{4}:pw'),
        ('http://bob-us-rotate:pw@p.webshare.io:80', 'Webshare', r'bob-us-[1-9]{4}:pw'),
        ('http://bob:pw@la.residential.rayobyte.com:8000', 'Rayobyte', r'bob:pw-hardsession-\w{8}-duration-60'),
        ('http://bob:pw@eu.gw.rayobyte.com:8000', 'Rayobyte', r'bob:pw-hardsession-\w{12}-duration-120'),
        ('http://bob:pw@gw.dataimpulse.com:823', 'DataImpulse', r'bob__sessid\.\w{12}:pw'),
        ('http://bob__cr.us:pw@gw.dataimpulse.com:823', 'DataImpulse', r'bob__cr\.us;sessid\.\w{12}:pw'),
        (
            'http://bob-country-us-filter-medium:pw@gate.nodemaven.com:8080',
            'NodeMaven',
            r'bob-country-us-sid-\w{13}-filter-medium-norotate-true:pw',
        ),
        (
            'http://bob-ttl-8m20s-speed-fast-norotate-true:pw@gate-eu.nodemaven.com:8080',
            'NodeMaven',
            r'bob-sid-\w{13}-speed-fast-norotate-true:pw',
        ),
        ('http://bob_c_DE_ttl_24h:pw@res.proxy-seller.com:10000', 'Proxy-Seller', r'bob_c_DE_s_\w{12}:pw'),
        ('http://bob_c_de:pw@pool.infatica.io:10000', 'Infatica', r'bob_c_de_s_\w{12}_rotm_2:pw'),
        ('http://bob_ttl_30m_rotm_0:pw@pooleu.infatica.io:10000', 'Infatica', r'bob_s_\w{12}_rotm_2:pw'),
        ('http://bob:pw_country-DE@proxy.packetstream.io:31112', 'PacketStream', r'bob:pw_country-DE_session-\w{12}'),
        ('http://bob:pw_country-DE_lifetime-30@rp.evomi.com:1000', 'Evomi', r'bob:pw_country-DE_lockedsession-\w{10}'),
        ('socks5://bob:pw_country-DE@core-residential.evomi.com:1002', 'Evomi', r'bob:pw_country-DE_lockedsession-\w{10}'),
        (
            'http://bob-type-residential:pw@proxy.geonode.io:10000',
            'Geonode',
            r'bob-type-residential-session-\w{12}-lifetime-1440-unstick-err:pw',
        ),
        (
            'http://bob-type-residential-country-US-rotation--1-udp-1:pw@geo.g-w.info:10080',
            'FloppyData',
            r'bob-type-residential-country-US-session-\w{12}-rotation-0-udp-1:pw',
        ),
        (
            'http://bob-country-US:pw@network.joinmassive.com:65535',
            'Massive',
            r'bob-country-US-session-\w{12}-sessionttl-1440-sessionmode-norotate:pw',
        ),
        (
            'http://bob-sessionttl-15-sessionmode-flex:pw@network.joinmassive.com:65535',
            'Massive',
            r'bob-session-\w{12}-sessionttl-1440-sessionmode-norotate:pw',
        ),
        ('http://td-customer-bob:pw@abc.na.thordata.net:9999', 'Thordata', r'td-customer-bob-sessid-\w{12}-sesstime-90:pw'),
        ('http://bob-country-us:pw@res.plainproxies.com:8080', 'Plain Proxies', r'bob-country-us-session-[1-9]{6}-ttl-86400:pw'),
        ('socks5://bob-country-us:pw@v2.proxyempire.io:5000', 'ProxyEmpire', r'bob-country-us-sid-\w{8}:pw'),
        ('http://bob-country-us-ttl-30m:pw@v2.proxyempire.io:5000', 'ProxyEmpire', r'bob-country-us-sid-\w{8}:pw'),
        ('http://bob-us:pw@datacenter.proxyempire.io:9000', 'ProxyEmpire', r'bob-us-sid-[1-9]{8}:pw'),
        ('http://bob:pw@gate.smartproxy.com:7000', 'Decodo', r'user-bob-session_iplock-\w{12}-sessionduration-1440:pw'),
        ('http://bob-res_sc-nl_amsterdam:pw@gw-cs.netnut.net:5959', 'NetNut', r'bob-res_sc-nl_amsterdam-sid-[1-9]{8}:pw'),
        ('socks5://bob:pw@us.proxy.geonode.io:12000', 'Geonode', r'bob-session-\w{12}-lifetime-1440-unstick-err:pw'),
        ('http://bob:pw@isp.joinmassive.com:8000', 'Massive', r'bob-session-\w{12}:pw'),
        ('http://bob-zone-custom-region-us:pw@eu3.proxy.2captcha.com:2334', '2Captcha', r'bob-zone-custom-region-us-session-\w{12}-sessTime-120:pw'),
        ('http://bob-zone-custom-region-US:pw@us.abc.711proxy.com:10000', '711Proxy', r'bob-zone-custom-region-US-session-[1-9]{8}-sessTime-180:pw'),
        ('http://bob_c_us_ttl_30m:pw@residential.byteful.com:8765', 'Byteful', r'bob_c_us_s_\w{12}:pw'),
        ('http://bob-region-US-st-Texas:pw@us.cliproxy.io:3010', 'Cliproxy', r'bob-region-US-st-Texas-sid-\w{8}-t-120:pw'),
        ('http://customer-bob-cc-US:pw@gate-us.ipfoxy.io:58688', 'IPFoxy', r'customer-bob-cc-US-sessid-\w{12}-ttl-1440:pw'),
        (
            'http://customer-bob-cc-US-st-texas-ttl-30:pw@gate-us.ipfoxy.io:58688',
            'IPFoxy',
            r'customer-bob-cc-US-st-texas-sessid-\w{12}-ttl-120:pw',
        ),
        ('http://bob:pw-US@gate.kookeey.info:1000', 'Kookeey', r'bob:pw-US-[1-9]{8}'),
        ('http://bob:pw-US_California@mobile-us.kookeey.info:1086', 'Kookeey', r'bob:pw-US_California-[1-9]{8}'),
        ('http://bob:pw_country-us@ultra.marsproxies.com:44443', 'MarsProxies', r'bob:pw_country-us_session-\w{8}_lifetime-7d'),
        ('http://bob_area-US:pw@us.naproxy.net:1234', 'NaProxy', r'bob_area-US_session-\w{12}_life-120:pw'),
        ('http://account-bob-pipeline-shop:pw@ip.nimbleway.com:7000', 'Nimble', r'account-bob-pipeline-shop-session-\w{12}:pw'),
        ('http://bob-zone-res:pw@super.novada.pro:7777', 'Novada', r'bob-zone-res-keep-true-session-\w{12}-sessTime-120:pw'),
        ('http://bob-zone-isp:pw@id.eu.novada.pro:7777', 'Novada', r'bob-zone-isp-keep-true-session-\w{12}-sessTime-360:pw'),
        ('http://bob-zone-dcp:pw@id.na.novada.pro:7777', 'Novada', r'bob-zone-dcp-session-\w{12}-sessTime-120:pw'),
        ('http://bob_shop-co-US-type-residential:pw@pg.proxi.es:20000', 'Proxidize', r'bob_shop-s-\w{12}-co-US-type-residential:pw'),
        (
            'http://bob:pw@premium.residential.proxyrack.net:10000',
            'ProxyRack',
            r'bob;session=\w{12};refreshMinutes=300;autoReplace=none:pw',
        ),
        ('http://bob-country-us:pw@rp.scrapegw.com:6060', 'ProxyScrape', r'bob-country-us-session-\w{12}-lifetime-1440:pw'),
        ('http://bob-odds-5+100:pw@rp.scrapegw.com:6060', 'ProxyScrape', r'bob-odds-5\+100-session-\w{12}:pw'),
        ('http://bob:pw_country-us@premium.proxywing.com:12345', 'ProxyWing', r'bob:pw_country-us_session-\w{8}'),
        ('http://bob-country-de:pw@gw.pyproxy.com:1111', 'PYPROXY', r'bob-country-de-session-\w{8}:pw'),
        ('http://customer-bob-country-us:pw@fra.p.shifter.io:443', 'Shifter', r'customer-bob-country-us-sid-\w{12}-ttl-86400:pw'),
    ],
)
def test_known_login_gets_session(url: str, provider: str, login: str):
    """Логин из документации провайдера получает id сессии на своём месте, остальное не меняется."""
    sticky = build(url)
    assert (sticky.state, sticky.provider) == (StickyState.ACTIVE, provider)
    assert re.fullmatch(login, f'{sticky.proxy.username}:{sticky.proxy.password}')
    assert sticky.proxy[:3] == ProxyParser().parse(url)[:3]
    assert build(sticky.proxy.url).state is StickyState.OWN


@pytest.mark.parametrize(
    ('url', 'session_id'),
    [
        ('http://brd-customer-c1-zone-z1-country-de:pw@brd.superproxy.io:33335', 'v3w2uzy1o9nn'),
        ('http://brd-customer-c1-zone-z1-const:pw@brd.superproxy.io:33335', 'vkfbtypsgli8'),
        ('http://customer-bob-cc-de:pw@pr.oxylabs.io:7777', 'fncgob9flh45'),
        ('http://customer-bob-sesstime-20:pw@us-pr.oxylabs.io:10000', '6u4v824i4ku2'),
        ('http://user-bob:pw@gate.decodo.com:7000', 'cv4ru51p88qv'),
        ('socks5://bob:pw_country-de@geo.iproyal.com:12321', 'xyuj3hd3'),
        ('http://package-1-country-de:pw@proxy.soax.com:5000', '3pz4i8dfvniy'),
        ('http://bob-country-de:pw@proxy.soax.com:1337', 'rm4d7guu33yh'),
        ('http://bob-res-us:pw@gw.netnut.net:5959', '52195621'),
        ('http://bob-us:pw@p.webshare.io:80', '8988'),
        ('http://bob-us-rotate:pw@p.webshare.io:80', '7727'),
        ('http://bob:pw@la.residential.rayobyte.com:8000', 'vtdxrbi6'),
        ('http://bob:pw@eu.gw.rayobyte.com:8000', 'oebspoov3unx'),
        ('http://bob:pw@gw.dataimpulse.com:823', 'ibf59rwqvyv7'),
        ('http://bob__cr.us:pw@gw.dataimpulse.com:823', 'gooxoowm7v7d'),
        ('http://bob-country-us-filter-medium:pw@gate.nodemaven.com:8080', '8zwxc7joc6g3x'),
        ('http://bob_c_DE_ttl_24h:pw@res.proxy-seller.com:10000', 'm7w8t45cfsgr'),
        ('http://bob_c_de:pw@pool.infatica.io:10000', 'h2ux3qzn1ad0'),
        ('http://bob:pw_country-DE@proxy.packetstream.io:31112', 'tk62qz7y2i7j'),
        ('http://bob:pw_country-DE_lifetime-30@rp.evomi.com:1000', 'jvp0kxy9p2'),
        ('http://bob-type-residential:pw@proxy.geonode.io:10000', 'bvajaph295hn'),
        ('http://bob-type-residential-country-US-rotation--1-udp-1:pw@geo.g-w.info:10080', 'qrxqa53d3rgg'),
        ('http://bob-country-US:pw@network.joinmassive.com:65535', 'auuzxl2o03m5'),
        ('http://td-customer-bob:pw@abc.na.thordata.net:9999', '5e99puh682ie'),
        ('http://bob-country-us:pw@res.plainproxies.com:8080', '199389'),
        ('socks5://bob-country-us:pw@v2.proxyempire.io:5000', 'huqz8g46'),
        ('http://bob-country-us-ttl-30m:pw@v2.proxyempire.io:5000', 'b2pnmdt3'),
        ('http://bob-us:pw@datacenter.proxyempire.io:9000', '71283993'),
    ],
)
def test_released_session_ids_stay(url: str, session_id: str):
    """Id из выпущенной 3.0.1 не меняется: другой id — другой IP у профиля, который уже греет аккаунт."""
    assert build(url).session_id == session_id


def test_every_provider_has_case():
    """В таблице логинов выше есть каждый провайдер."""
    urls = test_known_login_gets_session.pytestmark[0].args[1]
    assert {provider.name for provider in STICKY_PROVIDERS} == {case[1] for case in urls}


@pytest.mark.parametrize(
    ('url', 'state'),
    [
        ('http://customer-bob-sessid-mine1:pw@pr.oxylabs.io:7777', StickyState.OWN),
        ('http://customer-bob-sessid_oneip-mine1:pw@pr.oxylabs.io:7777', StickyState.OWN),
        ('http://bob:pw_session-mine1234@geo.iproyal.com:12321', StickyState.OWN),
        ('http://bob-us-7:pw@p.webshare.io:80', StickyState.OWN),
        ('http://brd-customer-c1-zone-z1-ip-203.0.113.5:pw@brd.superproxy.io:33335', StickyState.OWN),
        ('http://customer-bob-cc-DE-sessid_similar_ip-mine1:pw@pr.oxylabs.io:7777', StickyState.OWN),
        ('http://stateful-checkout:pw@proxy.soax.com:1337', StickyState.OWN),
        ('http://c-us-ci-new_york-s-job1:pw@proxy.soax.com:1337', StickyState.OWN),
        ('http://bob:pw-US-71261427-5m@gate.kookeey.info:1000', StickyState.OWN),
        ('http://bob:pw@gate.kookeey.info:1000', StickyState.UNKNOWN),
        ('http://bob-zone-custom:pw@us.abc.711proxy.com:30000', StickyState.UNKNOWN),
        ('http://bob:pw@premium.residential.proxyrack.net:9000', StickyState.UNKNOWN),
        ('http://customer-bob:pw@apollo.p.shifter.io:10001', StickyState.UNKNOWN),
        ('http://bob:pw@pr.oxylabs.io:7777', StickyState.UNKNOWN),
        ('http://bob:pw@proxy.geonode.io:9000', StickyState.UNKNOWN),
        ('http://bob:pw@gw.netnut.net:5959', StickyState.UNKNOWN),
        ('http://bob:pw_ip-203.0.113.5@isp-3.evomi.com:12345', StickyState.UNKNOWN),
        ('http://customer-bob:pw@proxy.example:7777', StickyState.UNKNOWN),
        ('http://customer-bob:pw@pr.oxylabs.io.example:7777', StickyState.UNKNOWN),
        ('http://pr.oxylabs.io:7777', StickyState.NO_LOGIN),
    ],
)
def test_other_login_stays(url: str, state: StickyState):
    """Своя сессия, чужой хост, неподходящий вид логина и прокси без логина остаются как есть."""
    sticky = build(url)
    assert sticky.state is state
    assert sticky.proxy == ProxyParser().parse(url)


@pytest.mark.parametrize(
    ('template', 'login'),
    [
        ('{user}-session-{session}', r'bob-session-[a-z0-9]{12}:p{w:'),
        ('{user}:{password}_s-{session}', r'bob:p{w:_s-[a-z0-9]{12}'),
        ('zone-{session}-{user}:fixed', r'zone-[a-z0-9]{12}-bob:fixed'),
    ],
)
def test_template_places_session(template: str, login: str):
    """Шаблон собирает логин неизвестного провайдера, скобки и двоеточие пароля не ломают его."""
    sticky = build('http://bob:p%7Bw%3A@proxy.example:80', template=template)
    assert sticky.state is StickyState.ACTIVE
    assert re.fullmatch(login.replace('{w', r'\{w'), f'{sticky.proxy.username}:{sticky.proxy.password}')


@pytest.mark.parametrize(
    ('login', 'host', 'template', 'longest'),
    [
        # Таймер ProxyEmpire меняет IP, даже когда дом на месте.
        ('bob:pw', 'v2.proxyempire.io', '{user}-sid-{session}-ttl-30m', r'bob-sid-\w{12}:pw'),
        ('bob:pw', 'gate.decodo.com', 'user-{user}-session-{session}-sessionduration-30', r'user-bob-session_iplock-\w{12}-sessionduration-1440:pw'),
        ('bob:pw', 'rp.evomi.com', '{user}:{password}_session-{session}_lifetime-30', r'bob:pw_lockedsession-\w{12}'),
        ('bob:pw', 'proxy.example', '{user}-sid-{session}-ttl-30m', r'bob-sid-\w{12}-ttl-30m:pw'),
        # Вставленная сессия остаётся той же, из неё уходит только таймер.
        ('bob-sid-mine1234-ttl-30m:pw', 'v2.proxyempire.io', None, 'bob-sid-mine1234:pw'),
        ('customer-bob-sessid-mine1234-sesstime-10:pw', 'pr.oxylabs.io', None, 'customer-bob-sessid-mine1234-sesstime-1440:pw'),
        ('customer-bob-sessid_oneip-mine1234-sesstime-10:pw', 'pr.oxylabs.io', None, 'customer-bob-sessid_oneip-mine1234-sesstime-1440:pw'),
        ('bob:pw_session-mine1234_lifetime-1h_killswitch-1', 'geo.iproyal.com', None, 'bob:pw_session-mine1234_lifetime-7d_killswitch-1'),
        # Один id Evomi во всех трёх видах сессии — один и тот же дом.
        ('bob:pw_session-Mine1234_lifetime-30', 'rp.evomi.com', None, 'bob:pw_lockedsession-Mine1234'),
        ('bob:pw_hardsession-Mine1234', 'core-residential.evomi.com', None, 'bob:pw_lockedsession-Mine1234'),
    ],
)
def test_timer_leaves_login(login: str, host: str, template: str | None, longest: str):
    """Часть логина, которая меняет IP по времени, уходит: и из шаблона, и из вставленной сессии."""
    username, password = login.split(':')
    proxy = ProxyParser().parse(f'http://{host}:5000')._replace(username=username, password=password)
    sticky = StickyLoginBuilder().build(proxy=proxy, template=template, key=KEY)
    assert sticky.state is (StickyState.ACTIVE if template else StickyState.OWN)
    assert re.fullmatch(longest, f'{sticky.proxy.username}:{sticky.proxy.password}')


@pytest.mark.parametrize(
    ('url', 'released', 'strict'),
    [
        (
            'http://brd-customer-c1-zone-z1-country-de:pw@brd.superproxy.io:33335',
            'brd-customer-c1-zone-z1-country-de-session-v3w2uzy1o9nn:pw',
            'brd-customer-c1-zone-z1-country-de-session-v3w2uzy1o9nn-const:pw',
        ),
        (
            'http://customer-bob-cc-de:pw@pr.oxylabs.io:7777',
            'customer-bob-cc-de-sessid-fncgob9flh45-sesstime-1440:pw',
            'customer-bob-cc-de-sessid_oneip-fncgob9flh45-sesstime-1440:pw',
        ),
        (
            'http://user-bob:pw@gate.decodo.com:7000',
            'user-bob-session-cv4ru51p88qv-sessionduration-1440:pw',
            'user-bob-session_iplock-cv4ru51p88qv-sessionduration-1440:pw',
        ),
        (
            'socks5://bob:pw_country-de@geo.iproyal.com:12321',
            'bob:pw_country-de_session-xyuj3hd3_lifetime-7d',
            'bob:pw_country-de_session-xyuj3hd3_lifetime-7d_killswitch-1',
        ),
        ('http://bob-country-de:pw@proxy.soax.com:1337', 'bob-country-de-session-rm4d7guu33yh:pw', 'bob-country-de-session-rm4d7guu33yh-bind-node:pw'),
        ('http://bob:pw@eu.gw.rayobyte.com:8000', 'bob:pw-session-oebspoov3unx-duration-120', 'bob:pw-hardsession-oebspoov3unx-duration-120'),
        (
            'http://bob-country-us-filter-medium:pw@gate.nodemaven.com:8080',
            'bob-country-us-sid-8zwxc7joc6g3x-filter-medium:pw',
            'bob-country-us-sid-8zwxc7joc6g3x-filter-medium-norotate-true:pw',
        ),
        ('http://bob_c_de:pw@pool.infatica.io:10000', 'bob_c_de_s_h2ux3qzn1ad0:pw', 'bob_c_de_s_h2ux3qzn1ad0_rotm_2:pw'),
        (
            'http://bob-type-residential:pw@proxy.geonode.io:10000',
            'bob-type-residential-session-bvajaph295hn-lifetime-1440:pw',
            'bob-type-residential-session-bvajaph295hn-lifetime-1440-unstick-err:pw',
        ),
        (
            'http://bob-country-US:pw@network.joinmassive.com:65535',
            'bob-country-US-session-auuzxl2o03m5-sessionttl-1440-sessionmode-flex:pw',
            'bob-country-US-session-auuzxl2o03m5-sessionttl-1440-sessionmode-norotate:pw',
        ),
        (
            'http://bob-zone-res:pw@super.novada.pro:7777',
            'bob-zone-res-session-qalfqyn53m23-sessTime-120:pw',
            'bob-zone-res-keep-true-session-qalfqyn53m23-sessTime-120:pw',
        ),
    ],
)
def test_released_login_stays_until_new_ip(store: Store, url: str, released: str, strict: str):
    """Профиль 3.1.1 выходит с прежним логином: строгая запись — возможно, другая сессия с другим IP. Новый IP берёт её."""
    sticky = StickySessions(store=store, locator=GeoLocator())
    entry = store.add_proxies([ProxyParser().parse(url)], tags=[])[0]
    username, password = released.split(':')
    proxy = store.parse_proxy(entry)._replace(username=username, password=password)
    login_id = sticky.builder.determine_login_id(proxy=proxy, key=KEY)
    old_exit = StickyExit(login_id=login_id, geo=make_geo('de'))
    profile = Profile(name='Old', proxy_id=entry.proxy_id, sticky_session=True, sticky_key=KEY, sticky_exit=old_exit)
    assert sticky.determine_login(profile).proxy == proxy
    fresh = sticky.determine_login(profile.model_copy(update={'sticky_exit': None}))
    assert f'{fresh.proxy.username}:{fresh.proxy.password}' == strict
    renewed = sticky.determine_login(profile.model_copy(update={'sticky_key': 'b' * 32}))
    assert renewed.proxy.username.startswith(fresh.proxy.username[:3])
    assert strict.replace(fresh.session_id, renewed.session_id) == f'{renewed.proxy.username}:{renewed.proxy.password}'


@pytest.mark.parametrize('template', ['{user}-session', '{user}-{sesion}', '{user}-{session}-{0}', ''])
def test_bad_template_rejected(template: str):
    """Шаблон без {session} или с неизвестным полем — понятная ошибка."""
    with pytest.raises(StickyTemplateError, match='{session}'):
        StickyLoginBuilder.check_template(template)


def test_session_id_stable_and_private():
    """Id один и тот же для ключа, другой для другого ключа и логина, а ключа в нём нет."""
    url = 'http://customer-bob:pw@pr.oxylabs.io:7777'
    session_id = build(url).session_id
    assert build(url).session_id == session_id
    assert build(url, key='b' * 32).session_id != session_id
    assert build(url.replace('pw@', 'pw2@')).session_id != session_id
    assert set(session_id) <= set(string.ascii_lowercase + string.digits)
    assert KEY[:6] not in session_id


def test_masked_login_hides_password():
    """Сессия в пароле закрыта вместе с ним, сессия в имени видна без пароля."""
    assert build('http://bob:topsecret@geo.iproyal.com:12321').proxy.masked == 'http://bob:***@geo.iproyal.com:12321'
    masked = build('http://customer-bob:topsecret@pr.oxylabs.io:7777').proxy.masked
    assert masked.startswith('http://customer-bob-sessid_oneip-')
    assert 'topsecret' not in masked


def add_profile(store: Store, name: str, url: str = 'http://customer-bob:pw@pr.oxylabs.io:7777', **fields) -> Profile:
    """Профиль с включённой сессией на прокси из пула."""
    entry = store.add_proxies([ProxyParser().parse(url)], tags=[])[0]

    return store.save_profile(Profile(name=name, proxy_id=entry.proxy_id, sticky_session=True, **fields))


def test_old_files_load_unchanged(tmp_path: Path):
    """profile.json и proxies.json без новых полей грузятся, сессия выключена, логин прежний."""
    (tmp_path / 'profiles' / 'abc').mkdir(parents=True)
    (tmp_path / 'profiles' / 'abc' / 'profile.json').write_text(
        json.dumps({'profile_id': 'abc', 'name': 'Old', 'proxy_id': 'p1'}),
    )
    (tmp_path / 'proxies.json').write_text(
        json.dumps([{'proxy_id': 'p1', 'url': 'http://customer-bob:pw@pr.oxylabs.io:7777'}]),
    )
    store = Store(tmp_path)
    store.load()
    sessions = StickySessions(store=store, locator=FakeLocator([]))
    login = sessions.determine_login(store.get_profile('Old'))
    assert login.state is StickyState.OFF
    assert login.proxy.username == 'customer-bob'


async def test_profiles_of_one_proxy_get_own_sessions(store: Store):
    """У двух профилей одного прокси разные логины, выход сохраняется в профиле, запись прокси прежняя."""
    first = add_profile(store, 'One')
    second = add_profile(store, 'Two')
    locator = FakeLocator(['de', 'us'])
    sessions = StickySessions(store=store, locator=locator)
    saved_url = store.get_proxy(first.proxy_id).url
    await sessions.check(first)
    await sessions.check(second)
    assert first.proxy_id == second.proxy_id
    assert len(set(locator.logins)) == 2
    assert sessions.determine_proxy(store.get_profile('One'))[1].ip == PLACES['de'][0]
    assert sessions.determine_proxy(store.get_profile('Two'))[1].ip == PLACES['us'][0]
    assert store.get_proxy(first.proxy_id).url == saved_url
    assert store.get_proxy(first.proxy_id).check is None


async def test_exit_of_old_login_ignored(store: Store):
    """После смены шаблона последний выход старого логина больше не используется."""
    profile = add_profile(store, 'One')
    sessions = StickySessions(store=store, locator=FakeLocator(['de']))
    await sessions.check(profile)
    assert sessions.describe(store.get_profile('One')).current_exit.ip == PLACES['de'][0]
    sessions.save_template(profile=profile, template='{user}-x-{session}')
    assert sessions.describe(store.get_profile('One')).current_exit is None


async def test_new_ip_tries_again_after_same_ip(store: Store):
    """Провайдер дал тот же адрес: «New IP» берёт ещё один id, другой профиль не меняется."""
    profile = add_profile(store, 'One')
    other = add_profile(store, 'Two')
    locator = FakeLocator(['de', 'de', 'us'])
    sessions = StickySessions(store=store, locator=locator)
    await sessions.check(profile)
    await ExitRenewal(sessions).renew(store.get_profile('One'))
    assert sessions.describe(store.get_profile('One')).current_exit.ip == PLACES['us'][0]
    assert len(set(locator.logins)) == 3
    assert store.get_profile('Two').sticky_key == other.sticky_key


@pytest.mark.parametrize('url', ['http://bob:pw@proxy.example:80', 'http://bob-us-7:pw@p.webshare.io:80'])
async def test_new_ip_needs_app_session(store: Store, url: str):
    """Без сессии приложения «New IP» — ошибка с причиной, а ключ профиля остаётся."""
    profile = add_profile(store, 'One', url=url)
    sessions = StickySessions(store=store, locator=FakeLocator([]))
    with pytest.raises(StickySessionError):
        await ExitRenewal(sessions).renew(profile)
    assert store.get_profile('One').sticky_key == profile.sticky_key


class ProbedHomes:
    """Дома новых сессий: у каждого следующего свой ответ на шесть соединений разом."""

    def __init__(self, homes: list[tuple[set[str], int] | None]):
        self.homes = homes
        self.logins = []

    async def probe_exit(self, proxy: Proxy, timeout_s: float) -> ExitProbe:
        """Адреса и число медленных соединений, None — прокси отказал."""
        self.logins.append(proxy.username)
        home = self.homes[len(self.logins) - 1]
        if not home:
            raise GeoLookupError('no money')

        return ExitProbe(ips=frozenset(home[0]), missing_count=home[1])


FAST_HOME = ({'203.0.113.1'}, 0)
SLOW_HOME = ({'203.0.113.1'}, 3)
SILENT_HOME = (set(), 6)
MOVING_HOME = ({'203.0.113.1', '203.0.113.2'}, 0)
TAKEN_HOME = ({'203.0.113.9'}, 0)
STEADY_URL = 'socks5://bob:pw@v2.proxyempire.io:5000'


@pytest.mark.parametrize(
    ('homes', 'chosen'),
    [
        ([FAST_HOME], 0),
        ([MOVING_HOME, FAST_HOME], 1),
        ([TAKEN_HOME, SLOW_HOME, FAST_HOME], 2),
        # Быстрого нет: один адрес у медленного дома лучше двух адресов у быстрого.
        ([SILENT_HOME, MOVING_HOME, SLOW_HOME, TAKEN_HOME, ({'203.0.113.1'}, 1)], 4),
        ([MOVING_HOME, SLOW_HOME, SLOW_HOME, SILENT_HOME, MOVING_HOME], 1),
        ([SILENT_HOME, MOVING_HOME, SILENT_HOME, TAKEN_HOME, SILENT_HOME], 1),
        # Прокси отказал: причину скажет проверка, перебирать дома нечего.
        ([None], 0),
        ([SLOW_HOME, None], 0),
    ],
)
async def test_new_session_gets_steady_home(homes: list, chosen: int):
    """Новая сессия берёт первый дом, который открывает шесть соединений разом с одним адресом, до пяти проб."""
    locator = ProbedHomes(homes)
    search = SteadySearch(locator)
    keys = [letter * 32 for letter in 'abcdefgh']
    drawn = iter(keys[1:])
    find = partial(
        search.find_key,
        sticky_key=keys[0],
        draw_key=lambda: next(drawn),
        generate_login=lambda key: build(STEADY_URL, key=key).proxy,
        is_taken=lambda exit_ip: exit_ip == '203.0.113.9',
    )
    assert await find() == keys[chosen]
    assert locator.logins == [build(STEADY_URL, key=key).proxy.username for key in keys[:len(homes)]]


async def test_steady_home_is_probed_once():
    """Дом найден: следующий запуск с тем же логином не шлёт новых проб, у других провайдеров их нет вовсе."""
    locator = ProbedHomes([FAST_HOME])
    search = SteadySearch(locator)
    for url in (STEADY_URL, STEADY_URL, 'http://customer-bob:pw@pr.oxylabs.io:7777'):
        key = await search.find_key(
            sticky_key=KEY,
            draw_key=lambda: 'b' * 32,
            generate_login=lambda key, url=url: build(url, key=key).proxy,
            is_taken=lambda exit_ip: False,
        )
        assert key == KEY
    assert len(locator.logins) == 1


@pytest.fixture
def moving_gateway(provider: ProviderProxy, monkeypatch: pytest.MonkeyPatch) -> ProviderProxy:
    """Провайдер, который отдаёт сессию другому дому: первый дом занят другим профилем, второй свободен."""
    monkeypatch.setitem(REROUTE_S_BY_HOST, '127.0.0.1', 1.7)
    provider.stock = ['203.0.113.9', '203.0.113.10', '203.0.113.11']

    return provider


def make_probed_profile(store: Store, provider: ProviderProxy) -> Profile:
    """Профиль с сессией приложения рядом с профилем, у которого уже есть первый адрес провайдера."""
    entry = store.add_proxies([ProxyParser().parse(f'http://bob:secret@127.0.0.1:{provider.port}')], tags=[])[0]
    store.update_proxy(proxy_id=entry.proxy_id, changes={'sticky_template': '{user}-s-{session}'})
    neighbour = store.save_profile(Profile(name='Neighbour', proxy_id=entry.proxy_id, sticky_session=True))
    sessions = StickySessions(store=store, locator=GeoLocator())
    sessions.save_check(
        profile_id=neighbour.profile_id,
        proxy=sessions.determine_login(neighbour).proxy,
        check=ProxyCheck(is_ok=True, geo=make_geo('de').model_copy(update={'ip': '203.0.113.9'})),
    )

    return Profile(name='New', proxy_id=entry.proxy_id, sticky_session=True)


@pytest.mark.parametrize('method_name', ['check', 'claim_steady_session'])
async def test_saved_profile_keeps_steady_home(store: Store, moving_gateway: ProviderProxy, method_name: str):
    """Проверка и запуск нового профиля сохраняют найденную сессию, потом её не меняют."""
    profile = store.save_profile(make_probed_profile(store, moving_gateway))
    sessions = StickySessions(store=store, locator=GeoLocator())
    await getattr(sessions, method_name)(profile)
    steady = store.get_profile(profile.profile_id)
    assert steady.sticky_key != profile.sticky_key
    check = await sessions.check(steady)
    assert (check.geo.ip, store.get_profile(profile.profile_id).sticky_key) == ('203.0.113.10', steady.sticky_key)


async def test_known_exit_is_not_probed(store: Store, moving_gateway: ProviderProxy):
    """У профиля уже есть адрес: запуск не ищет другого дома, даже если этот медленный."""
    profile = store.save_profile(make_probed_profile(store, moving_gateway))
    sessions = StickySessions(store=store, locator=GeoLocator())
    sessions.save_check(
        profile_id=profile.profile_id,
        proxy=sessions.determine_login(profile).proxy,
        check=ProxyCheck(is_ok=True, geo=make_geo('de')),
    )
    claimed = await StickySessions(store=store, locator=GeoLocator()).claim_steady_session(
        store.get_profile(profile.profile_id),
    )
    assert (claimed.sticky_key, moving_gateway.requests) == (profile.sticky_key, [])


@pytest.mark.parametrize('is_saved', [False, True])
async def test_trial_returns_steady_home(store: Store, moving_gateway: ProviderProxy, is_saved: bool):
    """Редактор получает найденную сессию вместе с её адресом, у сохранённого профиля она уже записана."""
    draft = make_probed_profile(store, moving_gateway)
    profile = store.save_profile(draft) if is_saved else draft
    trial = await StickySessions(store=store, locator=GeoLocator()).try_session(profile)
    assert trial.changes['sticky_key'] != profile.sticky_key
    assert (trial.check.geo.ip, trial.changes['sticky_exit'].geo.ip) == ('203.0.113.10', '203.0.113.10')
    if is_saved:
        assert store.get_profile(profile.profile_id).sticky_key == trial.changes['sticky_key']


async def test_proxy_changed_during_search(store: Store, moving_gateway: ProviderProxy, monkeypatch: pytest.MonkeyPatch):
    """Пока шёл поиск, профилю дали другой прокси: найденная сессия прежнего прокси не сохраняется."""
    profile = store.save_profile(make_probed_profile(store, moving_gateway))
    other = store.add_proxies([ProxyParser().parse('http://amy:pw@pr.oxylabs.io:7777')], tags=[])[0]
    sessions = StickySessions(store=store, locator=GeoLocator())
    find_key = sessions.search.find_key

    async def find_late(**options) -> str:
        key = await find_key(**options)
        store.update_profile(profile_id=profile.profile_id, changes={'proxy_id': other.proxy_id})

        return key

    monkeypatch.setattr(sessions.search, 'find_key', find_late)
    claimed = await sessions.claim_steady_session(profile)
    assert (claimed.proxy_id, claimed.sticky_key) == (other.proxy_id, profile.sticky_key)


def test_taken_session_id_changes_for_new_profile(store: Store):
    """Два профиля попали в один id: новый получает другой ключ, а профиль с выходом остаётся при своём."""
    first = add_profile(store, 'One', sticky_key=KEY)
    second = add_profile(store, 'Two', sticky_key=KEY)
    sessions = StickySessions(store=store, locator=FakeLocator([]))
    sessions.save_check(
        profile_id=first.profile_id,
        proxy=sessions.determine_login(first).proxy,
        check=ProxyCheck(is_ok=True, geo=make_geo('de')),
    )
    assert sessions.claim_session(store.get_profile('One')).sticky_key == KEY
    claimed = sessions.claim_session(second)
    assert sessions.determine_login(claimed).session_id != sessions.determine_login(first).session_id


def test_new_key_keeps_proxy_of_another_program(store: Store, tmp_path: Path):
    """Старт меняет занятый ключ, а прокси, который профилю дал скрипт, на диске остаётся."""
    add_profile(store, 'One', sticky_key=KEY)
    second = add_profile(store, 'Two', sticky_key=KEY)
    script_store = Store(tmp_path)
    script_store.load()
    script_store.update_profile(profile_id=second.profile_id, changes={'proxy_id': 'abc'})
    claimed = StickySessions(store=store, locator=FakeLocator([])).claim_session(second)
    assert claimed.sticky_key != KEY
    script_store.load()
    assert script_store.get_profile('Two') == claimed
    assert claimed.proxy_id == 'abc'


def test_clone_gets_own_session(store: Store):
    """Копия профиля тоже держит адрес, но свой."""
    source = add_profile(store, 'One')
    clone = store.clone_profile(source.profile_id)
    assert clone.sticky_session
    assert clone.sticky_key != source.sticky_key
    assert clone.sticky_exit is None


class WatchedLocator:
    """Адреса выхода для наблюдения: сначала очередь мест, потом одно место, None — прокси молчит."""

    def __init__(self):
        self.place = 'de'
        self.next_places = []
        self.look_count = 0

    async def get_exit_ip(self, proxy) -> str:
        """Адрес выхода или сбой."""
        self.look_count += 1
        if self.next_places:
            return PLACES[self.next_places.pop(0)][0]

        if not self.place:
            raise GeoLookupError('timeout')

        return self.place if ':' in self.place else PLACES[self.place][0]

    async def get_geo(self, proxy) -> GeoInfo:
        """Место выхода."""
        return make_geo(self.place)


class FakeContext:
    """Контекст, который помнит переданные координаты."""

    def __init__(self):
        self.positions = []

    async def set_geolocation(self, position: dict):
        """Запоминает координаты."""
        self.positions.append(position)


def test_only_session_keeps_ip(tmp_path: Path):
    """Одного IPv4 требует только профиль с сессией, обычный прокси и профиль без прокси остаются как есть."""
    store = Store(tmp_path)
    store.load()
    sticky = StickySessions(store=store, locator=GeoLocator())
    profile = add_profile(store, 'One')
    changes = [{}, {'sticky_session': False}, {'proxy_id': None}]
    assert [sticky.keeps_ip(profile.model_copy(update=change)) for change in changes] == [True, False, False]


def make_watcher(
    tmp_path: Path,
    previous: str = 'de',
    idle_limit_s: int | None = None,
    state: StickyState = StickyState.ACTIVE,
    **fields,
) -> ExitWatcher:
    """Наблюдение за профилем, который стартовал с немецким адресом."""
    proxy = ProxyParser().parse('http://customer-bob:pw@pr.oxylabs.io:7777')
    plan = ChromeSetup(Settings()).generate_plan(
        profile=Profile(name='One', sticky_session=True, **fields),
        user_data_dir=tmp_path / 'browser',
        proxy=proxy,
        browser_proxy=proxy,
        geo=make_geo('de'),
        headless=True,
        cdp=False,
        extension_paths=[],
    )
    session = SimpleNamespace(
        plan=plan,
        context=FakeContext(),
        proxy_check=ProxyCheck(is_ok=True, geo=make_geo('de')),
        relay=None,
        closed=asyncio.Event(),
    )
    login = StickyLogin(state=state, proxy=proxy, idle_limit_s=idle_limit_s)
    watcher = ExitWatcher(session=session, login=login, locator=WatchedLocator(), previous_geo=make_geo(previous))
    watcher.confirm_pauses_s = (0.0, 0.0)

    return watcher


def make_guard(tmp_path: Path, **fields) -> tuple[ExitWatcher, list[str]]:
    """Наблюдение, которое останавливает страницы, и что оно сделало с браузером."""
    calls = []
    watcher = make_watcher(tmp_path, browser=BrowserKind.CHROME, **fields)
    watcher.session.relay = SimpleNamespace(queue=None, close_tunnels=lambda: calls.append('closed'))
    watcher.guard_pages(on_stop=lambda: calls.append('told'))

    return watcher, calls


async def test_change_in_same_place_needs_no_restart(tmp_path: Path):
    """Новый адрес в той же стране: новость одна, часовой пояс совпадает, координаты меняются на лету."""
    watcher = make_watcher(tmp_path, browser=BrowserKind.CHROME)
    assert not await watcher.check()
    watcher.locator.place = 'de2'
    assert await watcher.check()
    assert not await watcher.check()
    assert (watcher.report.state, watcher.report.previous_ip) == (ExitState.CHANGED, PLACES['de'][0])
    assert not watcher.report.needs_restart
    assert len(watcher.session.context.positions) == 1


async def test_change_of_country_warns(tmp_path: Path):
    """Новый адрес в другой стране: предупреждения о поясе и языке, координаты не трогаются."""
    watcher = make_watcher(tmp_path, browser=BrowserKind.CHROME)
    watcher.locator.place = 'us'
    assert await watcher.check()
    assert watcher.report.needs_restart
    assert ['timezone' in line or 'language' in line for line in watcher.report.warnings] == [True, True]
    assert watcher.session.context.positions == []


async def test_own_timezone_and_language_do_not_warn(tmp_path: Path):
    """Пояс и язык заданы в профиле: рестарт их не изменит, предупреждать не о чем."""
    watcher = make_watcher(tmp_path, browser=BrowserKind.CHROME, timezone='Europe/Berlin', language='de-DE')
    watcher.locator.place = 'us'
    assert await watcher.check()
    assert watcher.report.warnings == []


@pytest.mark.parametrize('state', [StickyState.ACTIVE, StickyState.OWN])
async def test_silent_exit_comes_back(tmp_path: Path, state: StickyState):
    """Два сбоя подряд — «не отвечает» одной новостью, следующий ответ снова «без изменений». Другой IP обещан, только если он есть."""
    watcher = make_watcher(tmp_path, state=state)
    watcher.locator.place = None
    assert [await watcher.check() for _ in range(3)] == [False, True, False]
    assert watcher.report.state is ExitState.SILENT
    assert ('take a new IP' in watcher.report.text) is (state is StickyState.ACTIVE)
    watcher.locator.place = 'de'
    assert await watcher.check()
    assert watcher.report.state is ExitState.SAME


async def test_ipv6_of_same_exit_is_no_change(tmp_path: Path):
    """Выход с IPv4 и IPv6 показывает сервисам то один адрес, то другой: это не смена."""
    watcher = make_watcher(tmp_path)
    watcher.locator.place = '2001:db8::1'
    assert not await watcher.check()
    watcher.locator.place = 'de'
    assert not await watcher.check()
    assert watcher.report.state is ExitState.SAME


@pytest.mark.parametrize('is_guarding', [False, True])
async def test_one_look_through_other_home_is_no_change(tmp_path: Path, is_guarding: bool):
    """Дом занят, и шлюз пустил одну проверку через чужой: следующая видит прежний адрес, новости нет."""
    watcher, calls = make_guard(tmp_path)
    if not is_guarding:
        watcher.on_stop = None
    # После прежнего адреса шлюз снова пускает через чужой дом: до следующего взгляда дело не доходит.
    for next_places, place in ((['us'], 'de'), (['us', 'de2'], 'de'), (['us', 'de'], 'us')):
        watcher.locator.next_places, watcher.locator.place = next_places, place
        assert not await watcher.check()
    assert (watcher.report.state, calls) == (ExitState.SAME, [])
    assert await watcher.session.relay.allow_tunnel()


async def test_pages_go_on_after_look(tmp_path: Path):
    """Взгляд через чужой дом или без ответа закончился: соединение браузера сразу идёт дальше, а не ждёт до отказа."""
    watcher, _ = make_guard(tmp_path)
    for next_places, place in ((['us'], 'de'), ([], None)):
        watcher.locator.next_places, watcher.locator.place = next_places, place
        watcher.is_exit_known.clear()
        await watcher.check()
        assert watcher.is_exit_known.is_set()


async def test_new_ip_stops_pages(tmp_path: Path):
    """Провайдер сменил адрес: соединения закрыты, новые не открываются, человек узнаёт один раз."""
    watcher, calls = make_guard(tmp_path)
    assert await watcher.session.relay.allow_tunnel()
    watcher.locator.place = 'de2'
    assert [await watcher.check() for _ in range(2)] == [True, False]
    assert calls == ['closed', 'told']
    assert (watcher.report.state, watcher.report.pages_stopped) == (ExitState.CHANGED, True)
    assert watcher.report.text.endswith('Pages are stopped.')
    assert watcher.session.context.positions == []
    watcher.locator.place = None
    assert [await watcher.check() for _ in range(3)] == [False, True, False]
    assert watcher.report.pages_stopped
    assert not await watcher.session.relay.allow_tunnel()


async def test_old_ip_starts_pages(tmp_path: Path):
    """Прежний адрес вернулся: страницы идут дальше сами."""
    watcher, _ = make_guard(tmp_path)
    watcher.locator.place = 'de2'
    await watcher.check()
    watcher.locator.place = 'de'
    assert await watcher.check()
    assert (watcher.report.state, watcher.report.ip) == (ExitState.SAME, PLACES['de'][0])
    assert await watcher.session.relay.allow_tunnel()
    assert not await watcher.check()


async def test_person_takes_new_ip(tmp_path: Path):
    """Человек согласился на новый адрес: дальше он свой, а возврат прежнего снова останавливает страницы."""
    watcher, calls = make_guard(tmp_path)
    watcher.locator.place = 'de2'
    await watcher.check()
    await watcher.accept_exit()
    report = watcher.report
    assert (report.state, report.previous_ip, report.pages_stopped) == (ExitState.CHANGED, PLACES['de'][0], False)
    assert 'stopped' not in report.text
    assert len(watcher.session.context.positions) == 1
    assert await watcher.session.relay.allow_tunnel()
    assert not await watcher.check()
    watcher.locator.place = 'de'
    assert await watcher.check()
    assert calls == ['closed', 'told'] * 2


@pytest.mark.parametrize(('age_s', 'failure_count', 'waits', 'look_count'), [
    (1.0, 0, False, 0),
    (30.0, 0, False, 1),
    # Браузер молчал дольше: первое же соединение ждёт, пока адрес не проверен.
    (3600.0, 0, True, 1),
    # Сервисы адреса не отвечают: страницы из-за этого не стоят.
    (3600.0, 1, False, 1),
])
async def test_connection_after_pause_waits_for_look(
    tmp_path: Path,
    age_s: float,
    failure_count: int,
    waits: bool,
    look_count: int,
):
    """После простоя адрес проверяется раньше, чем сайт увидит браузер."""
    watcher, _ = make_guard(tmp_path)
    watcher.first_interval_s = 60.0
    watcher.looked_at -= age_s
    watcher.failure_count = failure_count
    worker = asyncio.create_task(watcher.watch_worker(lambda _: None))
    await asyncio.sleep(0)
    watcher.locator.place = 'de2'
    assert await watcher.session.relay.allow_tunnel() is not waits
    await asyncio.sleep(0.05)
    assert bool(watcher.locator.look_count) is bool(look_count)
    worker.cancel()


@pytest.mark.parametrize(('age_s', 'is_wanted'), [(1.0, False), (6.0, True)])
def test_refused_connection_calls_for_look(tmp_path: Path, age_s: float, is_wanted: bool):
    """Прокси отказал: адрес проверяется сразу, но не на каждый отказ подряд."""
    watcher, _ = make_guard(tmp_path)
    watcher.looked_at -= age_s
    watcher.session.relay.on_doubt()
    assert watcher.is_look_wanted.is_set() is is_wanted


@pytest.mark.parametrize(('url', 'changes', 'has_relay', 'is_guarded'), [
    ('http://customer-bob:pw@pr.oxylabs.io:7777', {}, True, True),
    ('http://customer-bob:pw@pr.oxylabs.io:7777', {'sticky_session': False}, True, False),
    # Провайдер неизвестен: адрес может меняться с каждым запросом.
    ('http://bob:pw@proxy.example:80', {}, True, False),
    # Без ретранслятора страницы идут мимо приложения: остановить их нечем.
    ('http://customer-bob:pw@pr.oxylabs.io:7777', {}, False, False),
])
async def test_guard_of_kept_ip(
    store: Store, tmp_path: Path, url: str, changes: dict, has_relay: bool, is_guarded: bool,
):
    """Останавливаются страницы только того профиля, который держит один адрес."""
    profile = add_profile(store, 'One', url=url).model_copy(update=changes)
    sessions = StickySessions(store=store, locator=WatchedLocator())
    session = make_watcher(tmp_path).session
    session.profile = profile
    if has_relay:
        session.relay = SimpleNamespace(queue=None)
    sessions.start_watch(session=session, on_news=print)
    sessions.guard_pages(session=session, on_stop=print)
    assert bool(sessions.watcher_by_id[profile.profile_id].on_stop) is is_guarded
    sessions.stop_watch(profile.profile_id)


async def test_guard_through_provider_proxy(store: Store, monkeypatch: pytest.MonkeyPatch):
    """Через настоящие сокеты: провайдер забрал адрес, с нового сайт не увидел ни одного запроса до согласия."""
    monkeypatch.setattr('antidetect.geo.GEO_SOURCE_URL_BY_NAME', {'ipwho.is': 'http://ipwho.is/'})
    proxy = ProviderProxy(r'-s-([a-z0-9]{12}):secret$')
    await proxy.start()
    profile = add_profile(store, 'One', url=f'socks5://bob:secret@127.0.0.1:{proxy.port}')
    sessions = StickySessions(store=store, locator=GeoLocator())
    sessions.save_template(profile=profile, template='{user}-s-{session}')
    login = sessions.determine_login(profile)
    relay = SocksRelay(upstream=login.proxy, keeps_ip=True)
    await relay.start()
    geo = await sessions.locator.get_geo(login.proxy)
    session = SimpleNamespace(
        plan=SimpleNamespace(profile=profile, proxy=login.proxy, geolocation=None, timezone=geo.timezone, languages=[
            *GeoLocator.determine_languages(profile=profile, country_code=geo.country_code),
        ], webrtc_ip=None, proxied_udp=False),
        profile=profile,
        proxy_check=ProxyCheck(is_ok=True, geo=geo),
        relay=relay,
        closed=asyncio.Event(),
    )
    news = []
    sessions.start_watch(session=session, on_news=lambda *told: news.append(told))
    sessions.guard_pages(session=session, on_stop=lambda: None)
    watcher = sessions.watcher_by_id[profile.profile_id]
    watcher.confirm_pauses_s = (0.0, 0.0)

    async def open_site() -> str:
        """Просит страницу через ретранслятор, как браузер: адрес выхода или отказ."""
        connector = ProxyConnector.from_url(relay.server_url)
        async with aiohttp.ClientSession(connector=connector) as client:
            try:
                async with client.get('http://shop.example/') as answer:
                    return await answer.text()

            except (aiohttp.ClientError, ProxyError):
                return 'refused'

    assert geo.ip in await open_site()
    proxy.expire(login.session_id)
    watcher.looked_at -= 60.0
    assert await open_site() == 'refused'
    new_ip = watcher.new_ip
    assert [request.exit_ip for request in proxy.requests if request.host == 'shop.example'] == [geo.ip]
    assert store.get_profile('One').sticky_exit is None
    await sessions.accept_exit(profile_id=profile.profile_id, on_news=lambda *told: news.append(told))
    assert new_ip in await open_site()
    assert store.get_profile('One').sticky_exit.geo.ip == new_ip
    assert [text.endswith('stopped.') for _, text in news] == [True, False]
    sessions.stop_watch(profile.profile_id)
    await relay.stop()
    proxy.stop()


def test_change_since_last_run_reported(tmp_path: Path):
    """Адрес сменился, пока профиль был закрыт: новость есть сразу, а браузер уже настроен по новому."""
    watcher = make_watcher(tmp_path, previous='us')
    assert watcher.report.state is ExitState.CHANGED
    assert not watcher.report.needs_restart


@pytest.mark.parametrize(('idle_limit_s', 'interval_s'), [(None, 120), (3600, 120), (60, 40)])
def test_check_interval_beats_idle_limit(tmp_path: Path, idle_limit_s: int | None, interval_s: int):
    """Проверка идёт чаще, чем провайдер закрывает молчащую сессию."""
    assert make_watcher(tmp_path, idle_limit_s=idle_limit_s).interval_s == interval_s


@pytest.mark.parametrize('scheme', ['http', 'socks5'])
async def test_exit_ip_through_provider_proxy(scheme: str, store: Store):
    """Через настоящий сокет: у профилей разные адреса, свой держится, забранный адрес сменяется."""
    proxy = ProviderProxy(r'-s-([a-z0-9]{12}):secret$')
    await proxy.start()
    url = f'{scheme}://bob:secret@127.0.0.1:{proxy.port}'
    profiles = [add_profile(store, name, url=url) for name in ('One', 'Two')]
    locator = GeoLocator()
    sessions = StickySessions(store=store, locator=locator)
    sessions.save_template(profile=profiles[0], template='{user}-s-{session}')
    logins = [sessions.determine_login(profile) for profile in profiles]
    addresses = [await locator.get_exit_ip(login.proxy) for login in logins * 2]
    assert addresses[:2] == addresses[2:]
    assert addresses[0] != addresses[1]
    proxy.expire(logins[0].session_id)
    assert await locator.get_exit_ip(logins[0].proxy) not in addresses
    assert await locator.get_exit_ip(logins[1].proxy) == addresses[1]
    proxy.stop()


async def test_watch_tells_news_and_saves_exit(store: Store, tmp_path: Path):
    """Смена адреса у работающего профиля: одна новость, новый выход записан в профиль, после остановки проверок нет."""
    profile = add_profile(store, 'One')
    locator = WatchedLocator()
    sessions = StickySessions(store=store, locator=locator)
    session = make_watcher(tmp_path).session
    session.profile = profile
    session.plan = session.plan._replace(profile=profile, proxy=sessions.determine_login(profile).proxy)
    news = []
    sessions.start_watch(session=session, on_news=lambda *told: news.append(told))
    task = sessions.task_by_id[profile.profile_id]
    sessions.watcher_by_id[profile.profile_id].interval_s = 0.01
    sessions.watcher_by_id[profile.profile_id].confirm_pauses_s = (0.0, 0.0)
    locator.place = 'us'
    await asyncio.sleep(0.2)
    status = sessions.describe(store.get_profile('One'))
    sessions.stop_watch(profile.profile_id)
    await asyncio.wait([task])
    assert news == [(profile.profile_id, status.current_exit.text)]
    assert not status.is_pending
    assert store.get_profile('One').sticky_exit.geo.ip == PLACES['us'][0]
    assert task.cancelled()
    assert sessions.describe(store.get_profile('One')).current_exit.state is ExitState.SAME
