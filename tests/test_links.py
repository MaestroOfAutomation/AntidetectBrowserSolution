import base64
import json
from pathlib import Path

import pytest

from antidetect.links import LinkParser
from antidetect.proxy import ProxyListError, ProxyParser, ProxyPartError
from antidetect.store import Store

USER = 'b831381d-6324-4d53-ad4f-8cda48b30811'
REALITY_KEY = 'Z84J2IelR9ch3k8VtlVhhs5ycBUlXA7wHBWcBrjqnAw'
SHADOWSOCKS_KEY = 'YctPZ6U7xPPcU+gp3u+0tx/tRizJN9K8y+uKlW2qjlI='
PRIVATE_KEY = 'yAnz5TF+lXXJte14tji3zlMNq+hd2rYUIgJBgB3fBmk='
PUBLIC_KEY = 'xTIBA5rboUvnH4htodjb6e697QjLERt1NAB4mZqp8Dg='
WIREGUARD_FILE = f"""# Дача
[Interface]
PrivateKey = {PRIVATE_KEY}
Address = 10.0.0.2/32, fd00::2/128
DNS = 9.9.9.9
MTU = 1280

[Peer]
PublicKey = {PUBLIC_KEY}
AllowedIPs = 0.0.0.0/0, ::/0
Endpoint = 203.0.113.7:51820
PersistentKeepalive = 25
"""


def make_vmess(**fields: str) -> str:
    """Ссылка vmess:// как у v2rayN: JSON в base64."""
    values = {
        'v': '2', 'ps': 'Дом', 'add': '203.0.113.7', 'port': '443', 'id': USER, 'aid': '0', 'scy': 'auto', 'net': 'tcp',
        'type': 'none', 'host': '', 'path': '', 'tls': '',
    }

    return 'vmess://' + base64.b64encode(json.dumps(values | fields).encode()).decode()


@pytest.mark.parametrize(
    ('link', 'label', 'options'),
    [
        pytest.param(
            f'vless://{USER}@203.0.113.7:443?type=tcp&security=reality&pbk={REALITY_KEY}&fp=firefox&sni=www.example.com'
            '&sid=6ba85179e30d4fc2&spx=%2F&flow=xtls-rprx-vision#Berlin%201',
            'Berlin 1',
            {
                'type': 'vless', 'server': '203.0.113.7', 'port': 443, 'uuid': USER, 'flow': 'xtls-rprx-vision',
                'servername': 'www.example.com', 'client-fingerprint': 'firefox',
                'reality-opts': {'public-key': REALITY_KEY, 'short-id': '6ba85179e30d4fc2'},
            },
            id='vless-reality',
        ),
        pytest.param(
            f'vless://{USER}@server.example:443?security=tls&sni=a.example&alpn=h2%2Chttp%2F1.1&type=ws&host=cdn.example'
            '&path=%2Fway%3Fed%3D2048#WS',
            'WS',
            {
                'network': 'ws', 'alpn': ['h2', 'http/1.1'],
                'ws-opts': {
                    'path': '/way', 'headers': {'Host': 'cdn.example'}, 'max-early-data': 2048,
                    'early-data-header-name': 'Sec-WebSocket-Protocol',
                },
            },
            id='vless-ws',
        ),
        pytest.param(
            f'vless://{USER}@[2001:db8::7]:2053?security=tls&type=grpc&serviceName=way&mode=gun#gRPC',
            'gRPC',
            {'server': '2001:db8::7', 'network': 'grpc', 'grpc-opts': {'grpc-service-name': 'way'}},
            id='vless-grpc',
        ),
        pytest.param(
            f'vless://{USER}@server.example:443?security=tls&type=xhttp&path=%2Fway&host=cdn.example&mode=packet-up'
            '&extra=%7B%22xPaddingBytes%22%3A%22100-1000%22%7D',
            '',
            {
                'network': 'xhttp',
                'xhttp-opts': {'path': '/way', 'host': 'cdn.example', 'mode': 'packet-up', 'x-padding-bytes': '100-1000'},
            },
            id='vless-xhttp',
        ),
        pytest.param(
            make_vmess(net='ws', host='cdn.example', path='/way', tls='tls', sni='a.example'),
            'Дом',
            {
                'type': 'vmess', 'uuid': USER, 'alterId': 0, 'cipher': 'auto', 'tls': True, 'servername': 'a.example',
                'ws-opts': {'path': '/way', 'headers': {'Host': 'cdn.example'}},
            },
            id='vmess-ws',
        ),
        pytest.param(
            'trojan://p%40ss@203.0.113.7:443?security=tls&sni=a.example&allowInsecure=1#T',
            'T',
            {'type': 'trojan', 'password': 'p@ss', 'sni': 'a.example', 'skip-cert-verify': True},
            id='trojan',
        ),
        pytest.param(
            'ss://YWVzLTI1Ni1nY206cGFzcw@203.0.113.7:8388#SS',
            'SS',
            {'type': 'ss', 'cipher': 'aes-256-gcm', 'password': 'pass'},
            id='ss-sip002',
        ),
        pytest.param(
            'ss://' + base64.b64encode(b'aes-256-gcm:pa:ss@203.0.113.7:8388').decode() + '#Old',
            'Old',
            {'server': '203.0.113.7', 'port': 8388, 'cipher': 'aes-256-gcm', 'password': 'pa:ss'},
            id='ss-old-form',
        ),
        pytest.param(
            'ss://2022-blake3-aes-256-gcm:YctPZ6U7xPPcU%2Bgp3u%2B0tx%2FtRizJN9K8y%2BuKlW2qjlI%3D@203.0.113.7:8888',
            '',
            {'cipher': '2022-blake3-aes-256-gcm', 'password': SHADOWSOCKS_KEY},
            id='ss-2022',
        ),
        pytest.param(
            'ss://YWVzLTI1Ni1nY206cGFzcw@203.0.113.7:8388/?plugin=obfs-local%3Bobfs%3Dhttp%3Bobfs-host%3Dcdn.example',
            '',
            {'plugin': 'obfs', 'plugin-opts': {'mode': 'http', 'host': 'cdn.example'}},
            id='ss-plugin',
        ),
        pytest.param(
            'hy2://let%20me@server.example:443,5000-6000/?insecure=1&obfs=salamander&obfs-password=x&sni=a.example#HY',
            'HY',
            {
                'type': 'hysteria2', 'port': 443, 'ports': '443,5000-6000', 'password': 'let me', 'obfs': 'salamander',
                'obfs-password': 'x', 'sni': 'a.example', 'skip-cert-verify': True,
            },
            id='hysteria2',
        ),
        pytest.param(
            'wireguard://yAnz5TF%2BlXXJte14tji3zlMNq%2Bhd2rYUIgJBgB3fBmk%3D@203.0.113.7:51820'
            '?publickey=xTIBA5rboUvnH4htodjb6e697QjLERt1NAB4mZqp8Dg%3D&address=10.0.0.2%2F32&mtu=1280#WG',
            'WG',
            {'type': 'wireguard', 'private-key': PRIVATE_KEY, 'public-key': PUBLIC_KEY, 'ip': '10.0.0.2/32', 'mtu': 1280},
            id='wireguard-link',
        ),
    ],
)
def test_link_gives_options(link: str, label: str, options: dict[str, object]):
    """Из ссылки каждого вида движок получает её сервер, ключи, шифрование и транспорт."""
    server = LinkParser(LinkParser.find_scheme(link)).parse(link)
    assert server.label == label
    assert {name: server.options.get(name) for name in options} == options


def test_wireguard_file_is_one_proxy():
    """Файл WireGuard в списке прокси это один сервер, строки вокруг него разбираются как всегда."""
    pasted, bad_lines = ProxyParser().parse_lines(f'203.0.113.9:8080\n{WIREGUARD_FILE}\nне прокси\n')
    [plain, server] = sorted((line.proxy for line in pasted), key=lambda proxy: bool(proxy.link))
    assert (plain.server, server.masked) == ('http://203.0.113.9:8080', 'wireguard://***@203.0.113.7:51820')
    assert bad_lines == ['не прокси']
    options = LinkParser('wireguard').parse(server.link).options
    assert (options['ip'], options['ipv6'], options['dns']) == ('10.0.0.2/32', 'fd00::2/128', ['9.9.9.9'])


@pytest.mark.parametrize(
    ('text', 'reason'),
    [
        (f'vless://{USER}@203.0.113.7', 'This VLESS link is not complete'),
        ('vless://203.0.113.7:443', 'This VLESS link is not complete'),
        (f'vless://{USER}@203.0.113.7:443?type=kcp', 'it does not know type=kcp'),
        (f'vless://{USER}@203.0.113.7:443?security=reality&sni=a.example', 'The pbk of this VLESS link is damaged'),
        (f'vless://{USER}@203.0.113.7:443?security=reality&pbk=short', 'The pbk of this VLESS link is damaged'),
        (f'vless://{USER}@203.0.113.7:443?security=tls&flow=xtls-rprx-direct', 'it does not know flow=xtls-rprx-direct'),
        ('vmess://bm90IGpzb24=', 'This VMess link is not complete'),
        (make_vmess(port='x'), 'This VMess link is not complete'),
        ('trojan://@203.0.113.7:443', 'This Trojan link is not complete'),
        ('ss://cm90MTM6cGFzcw@203.0.113.7:8388', 'it does not know method=rot13'),
        ('ss://!!!', 'This Shadowsocks link is not complete'),
        ('hy2://a@203.0.113.7:443?obfs=other', 'it does not know obfs=other'),
        ('wireguard://short@203.0.113.7:51820?publickey=x&address=10.0.0.2/32', 'The PrivateKey of this WireGuard link'),
        ('tuic://a:b@203.0.113.7:443', 'does not know links of the type tuic'),
        ('https://sub.example/s/4f2c1b', 'This is the address of a subscription'),
    ],
)
def test_wrong_link_says_what_is_wrong(text: str, reason: str):
    """Битая ссылка и незнакомый параметр: причина словами, ключа в ней нет."""
    with pytest.raises(ProxyPartError, match=reason) as caught:
        ProxyParser().parse(text)
    assert USER not in str(caught.value)


def test_two_wireguard_servers_are_too_many():
    """У файла с двумя серверами непонятно, через какой идти."""
    second_peer = WIREGUARD_FILE.partition('[Peer]')[2]
    with pytest.raises(ProxyPartError, match='several servers'):
        ProxyParser().parse(f'{WIREGUARD_FILE}[Peer]{second_peer}')


@pytest.mark.parametrize('separator', [' ', ',', '#Berlin 1 '])
def test_two_links_in_one_field(separator: str):
    """Две ссылки в поле одного прокси это список, а не один сервер со странным именем."""
    with pytest.raises(ProxyListError):
        ProxyParser().parse(f'trojan://a@203.0.113.7:443{separator}trojan://b@203.0.113.8:443')


@pytest.mark.parametrize(
    'next_line',
    ['trojan://b@203.0.113.8:443?sni=a.example', 'socks5://bob:p=w@203.0.113.8:443', '203.0.113.8:443:bob:p=w'],
)
def test_lines_after_wireguard_file(next_line: str):
    """Прокси и ссылки сразу после файла WireGuard не пропадают вместе с ним."""
    pasted, bad_lines = ProxyParser().parse_lines(f'{WIREGUARD_FILE}{next_line}\n{WIREGUARD_FILE}')
    assert sorted(line.proxy.host for line in pasted) == ['203.0.113.7', '203.0.113.7', '203.0.113.8']
    assert not bad_lines


def test_unknown_parameter_is_kept():
    """Незнакомый параметр не мешает ссылке и остаётся в ней: его поймёт следующая версия."""
    link = 'trojan://a@203.0.113.7:443?security=tls&sni=a.example&newthing=7'
    assert ProxyParser().parse(link).link == link


def test_link_survives_restart(tmp_path: Path):
    """Ссылка и её имя переживают перезапуск, прежние прокси рядом не меняются, ключ не виден."""
    store = Store(tmp_path)
    link = 'trojan://s3cret@203.0.113.7:443?security=tls&sni=a.example#Дача'
    store.add_pasted(pasted=store.parser.parse_lines(f'socks5://bob:pw@203.0.113.9:1080\n{link}')[0], tags=[])
    reloaded = Store(tmp_path)
    reloaded.load()
    [plain, server] = reloaded.list_proxies()
    assert plain.url == 'socks5://bob:pw@203.0.113.9:1080'
    assert (server.label, server.url) == ('Дача', link.partition('#')[0])
    assert store.parse_proxy(server).masked == 'trojan://***@203.0.113.7:443'
    assert store.parser.mask_line(link) == 'trojan://***'


def test_older_version_sees_no_link(tmp_path: Path):
    """Прежняя версия приложения получает вместо ссылки адрес, через который ничего не откроется."""
    store = Store(tmp_path)
    store.add_pasted(pasted=store.parser.parse_lines('trojan://s3cret@203.0.113.7:443')[0], tags=[])
    [saved] = json.loads((tmp_path / 'proxies.json').read_text(encoding='utf-8'))
    assert saved['url'] == 'http://needs-a-newer-version.invalid:1'
