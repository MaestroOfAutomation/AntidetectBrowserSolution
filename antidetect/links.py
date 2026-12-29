import base64
import binascii
import json
import re
from ipaddress import ip_interface
from urllib.parse import quote, unquote, urlencode
from uuid import UUID

from pydantic import JsonValue

from antidetect.constants import (
    AMNEZIA_KEYS,
    HYSTERIA_OBFUSCATIONS,
    LINK_ADDRESS_PATTERN,
    LINK_DAMAGED_TEXT,
    LINK_PATTERN,
    LINK_SCHEME_BY_ALIAS,
    LINK_SECURITIES,
    LINK_TITLE_BY_SCHEME,
    LINK_TRANSPORT_BY_ALIAS,
    LINK_TRANSPORTS_BY_SCHEME,
    LINK_UNKNOWN_TEXT,
    LINK_VALUE_TEXT,
    SHADOWSOCKS_CIPHER_BY_ALIAS,
    SHADOWSOCKS_CIPHERS,
    TUNNEL_DNS_SERVERS,
    VLESS_FLOW,
    VMESS_CIPHERS,
    WIREGUARD_CONFIG_PATTERN,
    WIREGUARD_NAME_BY_KEY,
    WIREGUARD_PEERS_TEXT,
    XHTTP_OPTION_BY_KEY,
    XHTTP_REUSE_OPTION_BY_KEY,
)
from antidetect.structures import Proxy, ServerLink


class LinkError(ValueError):
    """
    Link of a server that the app cannot use, its text never has a key.
    """


class LinkParser:
    """
    Parser of vless://, vmess://, trojan://, ss://, hysteria2:// and wireguard:// links.
    """

    def __init__(self, scheme: str):
        self.scheme: str = scheme
        self.title: str = LINK_TITLE_BY_SCHEME[scheme]
        self.user: str = ''
        self.host: str = ''
        self.port: int = 0
        self.ports: str = ''
        self.query: dict[str, str] = {}

    @staticmethod
    def find_scheme(text: str) -> str | None:
        """
        Return the type of a link: 'hy2://…' -> 'hysteria2', None for any other text.
        """
        found: re.Match[str] | None = re.match(LINK_PATTERN, text)

        return LINK_SCHEME_BY_ALIAS.get(found[1].lower()) if found else None

    @staticmethod
    def is_wireguard_config(text: str) -> bool:
        """
        Check if a text is the file of a WireGuard program: '[Interface]\\nPrivateKey = …'.
        """
        return bool(re.search(WIREGUARD_CONFIG_PATTERN, text))

    @staticmethod
    def decode_base64(text: str) -> str | None:
        """
        Decode base64 of any alphabet with or without its '=' signs, None for another text.
        """
        signs: dict[int, int] = str.maketrans('-_', '+/')
        letters: str = ''.join(text.split()).translate(signs).rstrip('=')
        try:
            return base64.b64decode(
                letters + '=' * (-len(letters) % 4),
                validate=True,
            ).decode('utf-8')

        except (binascii.Error, ValueError):
            return None

    def _refuse_value(self, name: str, value: str) -> LinkError:
        """
        Generate the error about a value that the tunnel does not know: 'type=kcp'.
        """
        text: str = LINK_VALUE_TEXT.format(
            title=self.title,
            name=name,
            value=value[:40],
        )

        return LinkError(text)

    def _refuse_part(self, name: str) -> LinkError:
        """
        Generate the error about a key that is cut or has a wrong sign.
        """
        return LinkError(LINK_DAMAGED_TEXT.format(title=self.title, name=name))

    def _refuse_all(self) -> LinkError:
        """
        Generate the error about a link without its address or its key.
        """
        return LinkError(LINK_UNKNOWN_TEXT.format(title=self.title))

    def _check_key(self, name: str, text: str) -> str:
        """
        Return a key of 32 bytes in base64 as WireGuard writes it, refuse a cut one.
        """
        signs: dict[int, int] = str.maketrans('-_', '+/')
        letters: str = text.strip().translate(signs).rstrip('=')
        try:
            key: bytes = base64.b64decode(
                letters + '=' * (-len(letters) % 4),
                validate=True,
            )

        except (binascii.Error, ValueError):
            key = b''
        if len(key) != 32:
            raise self._refuse_part(name)

        return base64.b64encode(key).decode()

    def _find_flag(self, *names: str) -> bool:
        """
        Check if one of the switches of a link is on: 'allowInsecure=1', 'insecure=true'.
        """
        return any(
            self.query.get(name, '').lower() in ('1', 'true')
            for name in names
        )

    @staticmethod
    def _split_list(text: str) -> list[str]:
        """
        Split a list of a link: 'h2,http/1.1' -> ['h2', 'http/1.1'].
        """
        return [item.strip() for item in text.split(',') if item.strip()]

    @staticmethod
    def _parse_number(text: str) -> int | str:
        """
        Parse a value of AmneziaWG: '4' -> 4, '5-10' stays a text.
        """
        return int(text) if text.isdecimal() else text

    def _take_port(self, text: str) -> int:
        """
        Parse the port of a server, refuse one out of its range.
        """
        # Python refuses `int()` of over 4300 digits.
        is_number: bool = text.isascii() and text.isdigit() and len(text) < 6
        if not is_number or not 0 < int(text) < 65536:
            raise self._refuse_all()

        return int(text)

    def _split_address(self, body: str):
        """
        Take the key, the address and the parameters of 'key@host:port/?name=value'.
        """
        found: re.Match[str] | None = re.fullmatch(
            LINK_ADDRESS_PATTERN,
            body,
        )
        if not found:
            raise self._refuse_all()

        self.user = unquote(found['user'] or '')
        self.host = found['host'].strip('[]')
        self.ports = found['ports'] or ''
        # A '+' of base64 stays a '+' here, parse_qsl() makes a space of it.
        query: str = found['query'] or ''
        for pair in query.split('&'):
            name, _, value = pair.partition('=')
            self.query[name] = unquote(value)

    def _generate_tls(self, default_security: str) -> dict[str, JsonValue]:
        """
        Generate the options of TLS and of Reality.
        """
        security: str = self.query.get('security') or default_security
        if security not in LINK_SECURITIES:
            raise self._refuse_value(name='security', value=security)

        if security == 'none':
            return {}

        server_name: str = self.query.get('sni') or self.query.get('peer', '')
        name_key: str = 'sni' if self.scheme == 'trojan' else 'servername'
        options: dict[str, JsonValue] = {
            'tls': True,
            'client-fingerprint': self.query.get('fp') or 'chrome',
        }
        if server_name:
            options[name_key] = server_name
        if self.query.get('alpn'):
            options['alpn'] = self._split_list(self.query['alpn'])
        if self._find_flag('allowInsecure', 'insecure'):
            options['skip-cert-verify'] = True
        if self.query.get('pcs'):
            options['fingerprint'] = self._split_list(self.query['pcs'])[0]
        if self.query.get('vcn'):
            options['name-cert-verify'] = self._split_list(self.query['vcn'])[0]
        if security == 'reality':
            short_id: str = self.query.get('sid', '')
            if not re.fullmatch(r'([\da-fA-F]{2}){0,8}', short_id):
                raise self._refuse_part('sid')

            public_key: str = self._check_key(
                name='pbk',
                text=self.query.get('pbk', ''),
            )
            options['reality-opts'] = {
                'public-key': public_key.translate(str.maketrans('+/', '-_')).rstrip('='),
                'short-id': short_id,
            }

        return options

    def _generate_websocket(self, is_upgrade: bool) -> dict[str, JsonValue]:
        """
        Generate the options of a WebSocket or of an HTTP upgrade.
        """
        path, _, path_query = (self.query.get('path') or '/').partition('?')
        # Xray writes the size of early data into the path: '/ws?ed=2048'.
        early_data: re.Match[str] | None = re.search(
            r'(?:^|&)ed=(\d+)(?:&|$)',
            f'{path_query}&ed={self.query.get("ed", "")}',
        )
        left_query: str = re.sub(r'(^|&)ed=\d*', '', path_query).strip('&')
        options: dict[str, JsonValue] = {
            'path': f'{path}?{left_query}' if left_query else path,
        }
        if self.query.get('host'):
            options['headers'] = {'Host': self.query['host']}
        if is_upgrade:
            options['v2ray-http-upgrade'] = True
            if early_data:
                options['v2ray-http-upgrade-fast-open'] = True
        elif early_data:
            options['max-early-data'] = int(early_data[1])
            options['early-data-header-name'] = 'Sec-WebSocket-Protocol'

        return {'network': 'ws', 'ws-opts': options}

    def _generate_xhttp(self) -> dict[str, JsonValue]:
        """
        Generate the options of XHTTP with those of its JSON part 'extra'.
        """
        options: dict[str, JsonValue] = {
            name: self.query[name]
            for name in ('path', 'host', 'mode')
            if self.query.get(name)
        }
        extra_text: str = self.query.get('extra') or '{}'
        try:
            extra: JsonValue = json.loads(extra_text)

        except ValueError as error:
            raise self._refuse_part('extra') from error

        if not isinstance(extra, dict):
            raise self._refuse_part('extra')

        if extra.get('downloadSettings'):
            # Trap: it is a second server, for the answers of the first.
            raise self._refuse_value(name='extra', value='downloadSettings')

        for key, option_name in XHTTP_OPTION_BY_KEY.items():
            if extra.get(key) not in (None, ''):
                options[option_name] = extra[key]
        reuse: JsonValue = extra.get('xmux')
        if isinstance(reuse, dict):
            options['reuse-settings'] = {
                option_name: reuse[key] if key == 'hKeepAlivePeriod' else str(reuse[key])
                for key, option_name in XHTTP_REUSE_OPTION_BY_KEY.items()
                if reuse.get(key) not in (None, '')
            }

        return {'network': 'xhttp', 'xhttp-opts': options}

    def _generate_transport(self) -> dict[str, JsonValue]:
        """
        Generate the options of the way in which the server takes connections.
        """
        given_type: str = self.query.get('type', '').lower()
        transport: str = LINK_TRANSPORT_BY_ALIAS.get(given_type, given_type)
        if transport not in LINK_TRANSPORTS_BY_SCHEME[self.scheme]:
            raise self._refuse_value(name='type', value=given_type)

        if transport in ('ws', 'httpupgrade'):
            return self._generate_websocket(is_upgrade=transport == 'httpupgrade')

        if transport == 'xhttp':
            return self._generate_xhttp()

        if transport == 'grpc':
            service_name: str = self.query.get('serviceName', '')

            return {'network': 'grpc', 'grpc-opts': {'grpc-service-name': service_name}}

        hosts: list[str] = self._split_list(self.query.get('host', ''))
        path: str = self.query.get('path') or '/'
        if transport == 'http':
            return {'network': 'h2', 'h2-opts': {'path': path, 'host': hosts}}

        header: str = self.query.get('headerType') or 'none'
        if header == 'http':
            headers: dict[str, JsonValue] = {'Host': hosts} if hosts else {}

            return {'network': 'http', 'http-opts': {'path': [path], 'headers': headers}}

        if header != 'none':
            raise self._refuse_value(name='headerType', value=header)

        return {}

    def _check_id(self) -> str:
        """
        Return the UUID of a user, or a text up to 30 bytes that Xray takes instead.
        """
        if not self.user:
            raise self._refuse_all()

        try:
            return str(UUID(self.user))

        except ValueError as error:
            if len(self.user.encode()) > 30:
                raise self._refuse_part('id') from error

        return self.user

    def _generate_vless(self) -> dict[str, JsonValue]:
        """
        Generate the options of a VLESS server.
        """
        if self.query.get('fm'):
            raise self._refuse_value(name='fm', value='…')

        options: dict[str, JsonValue] = {
            'uuid': self._check_id(),
            **self._generate_tls(default_security='none'),
            **self._generate_transport(),
        }
        flow: str = self.query.get('flow', '').lower().removesuffix('-udp443')
        if flow not in ('', 'none', VLESS_FLOW):
            raise self._refuse_value(name='flow', value=flow)

        if flow == VLESS_FLOW:
            options['flow'] = flow
        encryption: str = self.query.get('encryption') or 'none'
        if encryption != 'none':
            options['encryption'] = encryption

        return options

    def _generate_vmess(self) -> dict[str, JsonValue]:
        """
        Generate the options of a VMess server.
        """
        cipher: str = self.query.get('encryption') or 'auto'
        if cipher not in VMESS_CIPHERS:
            raise self._refuse_value(name='scy', value=cipher)

        alter_id: str = self.query.get('aid') or '0'
        if not alter_id.isdecimal():
            raise self._refuse_value(name='aid', value=alter_id)

        return {
            'uuid': self._check_id(),
            'alterId': int(alter_id),
            'cipher': cipher,
            **self._generate_tls(default_security='none'),
            **self._generate_transport(),
        }

    def _generate_trojan(self) -> dict[str, JsonValue]:
        """
        Generate the options of a Trojan server.
        """
        if not self.user:
            raise self._refuse_all()

        tls: dict[str, JsonValue] = self._generate_tls(default_security='tls')
        if not tls:
            raise self._refuse_value(name='security', value='none')

        del tls['tls']
        options: dict[str, JsonValue] = {
            'password': self.user,
            **tls,
            **self._generate_transport(),
        }
        # 'encryption=ss%3Baes-256-gcm%3Apassword' adds the cipher of Trojan-Go to TLS.
        layer, _, cipher_and_password = self.query.get('encryption', '').partition(';')
        if layer not in ('', 'none', 'ss'):
            raise self._refuse_value(name='encryption', value=layer)

        if layer == 'ss':
            cipher, _, password = cipher_and_password.partition(':')
            options['ss-opts'] = {
                'enabled': True,
                'method': cipher,
                'password': password,
            }

        return options

    def _generate_plugin(self) -> dict[str, JsonValue]:
        """
        Generate the options of a Shadowsocks plugin.
        """
        # https://shadowsocks.org/doc/sip002.html writes a sign of its own in a value as '\='.
        parts: list[str] = [
            re.sub(r'\\(.)', r'\1', part)
            for part in re.findall(r'(?:\\.|[^;\\])+', self.query.get('plugin', ''))
        ]
        if not parts:
            return {}

        values: dict[str, str] = {}
        for part in parts[1:]:
            name, _, value = part.partition('=')
            values[name] = value
        if 'obfs' in parts[0]:
            return {
                'plugin': 'obfs',
                'plugin-opts': {
                    'mode': values.get('obfs', 'http'),
                    'host': values.get('obfs-host', ''),
                },
            }

        is_websocket: bool = values.get('mode', 'websocket') == 'websocket'
        if parts[0] != 'v2ray-plugin' or not is_websocket:
            raise self._refuse_value(name='plugin', value=parts[0])

        return {
            'plugin': 'v2ray-plugin',
            'plugin-opts': {
                'mode': 'websocket',
                'host': values.get('host', ''),
                'path': values.get('path') or '/',
                'tls': 'tls' in values,
            },
        }

    def _generate_shadowsocks(self) -> dict[str, JsonValue]:
        """
        Generate the options of a Shadowsocks server.
        """
        login: str = self.user
        if login.partition(':')[0].lower() not in SHADOWSOCKS_CIPHERS:
            login = self.decode_base64(login) or login
        given_cipher, _, password = login.partition(':')
        cipher: str = given_cipher.lower()
        cipher = SHADOWSOCKS_CIPHER_BY_ALIAS.get(cipher, cipher)
        if not password and cipher != 'none':
            raise self._refuse_all()

        if cipher not in SHADOWSOCKS_CIPHERS:
            raise self._refuse_value(name='method', value=cipher)

        options: dict[str, JsonValue] = {
            'cipher': cipher,
            'password': password,
            **self._generate_plugin(),
        }
        if self._find_flag('uot', 'udp-over-tcp'):
            options['udp-over-tcp'] = True

        return options

    def _generate_hysteria(self) -> dict[str, JsonValue]:
        """
        Generate the options of a Hysteria 2 server.
        """
        options: dict[str, JsonValue] = {'password': self.user}
        ports: str = self.query.get('mport') or self.ports
        if not ports.isdecimal() and ports:
            options['ports'] = ports
        obfuscation: str = self.query.get('obfs') or 'none'
        if obfuscation not in HYSTERIA_OBFUSCATIONS | {'none'}:
            raise self._refuse_value(name='obfs', value=obfuscation)

        if obfuscation != 'none':
            options['obfs'] = obfuscation
            options['obfs-password'] = self.query.get('obfs-password', '')
        if self.query.get('sni'):
            options['sni'] = self.query['sni']
        if self.query.get('alpn'):
            options['alpn'] = self._split_list(self.query['alpn'])
        if self._find_flag('insecure', 'allowInsecure'):
            options['skip-cert-verify'] = True
        if self.query.get('pinSHA256'):
            options['fingerprint'] = self.query['pinSHA256']

        return options

    def _generate_wireguard(self) -> dict[str, JsonValue]:
        """
        Generate the options of a WireGuard or an AmneziaWG server.
        """
        options: dict[str, JsonValue] = {
            'private-key': self._check_key(name='PrivateKey', text=self.user),
            'public-key': self._check_key(
                name='PublicKey',
                text=self.query.get('publickey', ''),
            ),
            # The server knows which addresses it carries, 'AllowedIPs' is a rule for this computer.
            'allowed-ips': ['0.0.0.0/0', '::/0'],
            # The computer would look the names of sites up by itself, past the tunnel.
            'remote-dns-resolve': True,
        }
        if self.query.get('presharedkey'):
            options['pre-shared-key'] = self._check_key(
                name='PresharedKey',
                text=self.query['presharedkey'],
            )
        for address in self._split_list(self.query.get('address', '')):
            try:
                version: int = ip_interface(address).version

            except ValueError as error:
                raise self._refuse_part('Address') from error

            options.setdefault('ip' if version == 4 else 'ipv6', address)
        if 'ip' not in options and 'ipv6' not in options:
            raise self._refuse_all()

        # 'DNS = 10.0.0.1, home.lan' has the name of a local network too.
        servers: list[str] = [
            server
            for server in self._split_list(self.query.get('dns', ''))
            if re.fullmatch(r'[\d.]+|[\da-fA-F:]*:[\da-fA-F:]*', server)
        ]
        options['dns'] = servers or list(TUNNEL_DNS_SERVERS)
        for name, option_name in (('mtu', 'mtu'), ('keepalive', 'persistent-keepalive')):
            if self.query.get(name, '').isdecimal():
                options[option_name] = int(self.query[name])
        reserved: list[str] = self._split_list(self.query.get('reserved', ''))
        if reserved and all(number.isdecimal() for number in reserved):
            options['reserved'] = [int(number) for number in reserved]
        amnezia: dict[str, JsonValue] = {
            key: self._parse_number(self.query[key])
            for key in AMNEZIA_KEYS
            if self.query.get(key)
        }
        if amnezia:
            options['amnezia-wg-option'] = amnezia

        return options

    def _generate_options(self) -> dict[str, JsonValue]:
        """
        Generate the options of the server for the tunnel.
        """
        if self.scheme == 'vless':
            return self._generate_vless()

        if self.scheme == 'vmess':
            return self._generate_vmess()

        if self.scheme == 'trojan':
            return self._generate_trojan()

        if self.scheme == 'ss':
            return self._generate_shadowsocks()

        if self.scheme == 'hysteria2':
            return self._generate_hysteria()

        return self._generate_wireguard()

    def _take_vmess_json(self, text: str) -> tuple[str, str]:
        """
        Take the fields of a VMess link of v2rayN, return the text without its name and the name.
        """
        try:
            fields: JsonValue = json.loads(text)

        except ValueError as error:
            raise self._refuse_all() from error

        if not isinstance(fields, dict):
            raise self._refuse_all()

        # {"port": 443, "aid": 0} of one program is {"port": "443", "aid": "0"} of another one.
        text_by_name: dict[str, str] = {
            name: str(value).strip()
            for name, value in fields.items()
            if value not in (None, '')
        }
        label: str = text_by_name.pop('ps', '')
        text_by_name.pop('v', None)
        self.user = text_by_name.get('id', '')
        self.host = text_by_name.get('add', '').strip('[]')
        self.ports = text_by_name.get('port', '')
        self.query = {
            'aid': text_by_name.get('aid', ''),
            'allowInsecure': text_by_name.get('insecure', ''),
            'encryption': text_by_name.get('scy', ''),
            'headerType': text_by_name.get('type', ''),
            'security': text_by_name.get('tls', ''),
            'serviceName': text_by_name.get('path', ''),
            'type': text_by_name.get('net', ''),
            **{
                name: text_by_name.get(name, '')
                for name in ('alpn', 'fp', 'host', 'path', 'pcs', 'sni', 'vcn')
            },
        }
        plain_text: str = json.dumps(text_by_name, sort_keys=True, separators=(',', ':'))

        return base64.b64encode(plain_text.encode()).decode(), label

    def _take_body(self, body: str) -> tuple[str, str]:
        """
        Take the parts of a link, return its text without the name and a name from inside.
        """
        if self.scheme == 'vmess':
            decoded: str | None = self.decode_base64(body)
            if decoded:
                return self._take_vmess_json(decoded)

        if self.scheme == 'ss' and '@' not in body:
            # The older form has it all in base64: 'method:password@203.0.113.7:8388'.
            encoded, separator, query = body.partition('?')
            login, _, address = (self.decode_base64(encoded.rstrip('/')) or '').rpartition('@')
            body = f'{quote(login, safe=":")}@{address}{separator}{query}'
        self._split_address(body)

        return body, ''

    def _parse(self, text: str) -> ServerLink:
        """
        Parse a link whose parts can hold anything.
        """
        link_body, _, raw_label = text.partition('://')[2].partition('#')
        body, inner_label = self._take_body(''.join(link_body.split()))
        first_port: str = re.split(r'[,-]', self.ports)[0]
        if not first_port and self.scheme == 'hysteria2':
            first_port = '443'
        self.port = self._take_port(first_port)
        if not self.host:
            raise self._refuse_all()

        # The engine writes no '[' of an IPv6 address.
        options: dict[str, JsonValue] = {
            'type': self.scheme,
            'server': self.host,
            'port': self.port,
            'udp': True,
            **self._generate_options(),
        }
        label: str = ' '.join((unquote(raw_label) or inner_label).split())

        return ServerLink(
            proxy=Proxy(
                scheme=self.scheme,
                host=self.host,
                port=self.port,
                link=f'{self.scheme}://{body}',
            ),
            label=label,
            options=options,
        )

    def parse(self, text: str) -> ServerLink:
        """
        Parse a link: 'ss://…@203.0.113.7:8388#Home' -> its address, its name and its options.
        """
        try:
            return self._parse(text)

        except LinkError:
            raise

        except (IndexError, RecursionError, ValueError) as error:
            # Trap: 'pcs=,', 'aid=' with 5000 digits, 'extra=' with 50 000 brackets.
            raise self._refuse_all() from error

    @classmethod
    def generate_wireguard_link(cls, text: str) -> str:
        """
        Generate the link of a WireGuard file: '[Interface]\\nPrivateKey = …' -> 'wireguard://…'.
        """
        parser: LinkParser = cls('wireguard')
        values: dict[str, list[str]] = {}
        endpoints: list[str] = []
        for line in text.splitlines():
            # wg reads 'PublicKey = <key> # office' without the comment.
            name, separator, value = line.partition('#')[0].partition('=')
            if not separator:
                continue

            key: str = name.strip().lower()
            if key == 'endpoint':
                endpoints.append(value.strip())
            else:
                values.setdefault(key, []).append(value.strip())
        if len(endpoints) > 1:
            raise LinkError(WIREGUARD_PEERS_TEXT)

        if not endpoints or 'privatekey' not in values:
            raise parser._refuse_all()

        query: dict[str, str] = {
            link_name: ','.join(values[key])
            for key, link_name in WIREGUARD_NAME_BY_KEY.items()
            if key in values
        }
        query |= {key: values[key][0] for key in AMNEZIA_KEYS if key in values}
        private_key: str = quote(values['privatekey'][0], safe='', errors='replace')
        link_query: str = urlencode(query, quote_via=quote, errors='replace')

        return f'wireguard://{private_key}@{endpoints[0]}?{link_query}'
