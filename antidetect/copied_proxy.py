import re
import shlex
from urllib.parse import quote

from antidetect.constants import (
    CURL_LINE_END_PATTERN,
    CURL_PATTERN,
    LABEL_LOGIN_PATTERN,
    PROXY_LABEL_PATTERN,
    PROXY_PART_BY_LABEL,
    PROXY_SCHEMES,
    SCHEME_BY_CURL_OPTION,
)


class CopiedProxy:
    """
    Proxy that a provider shows as a curl command or as lines with labels.
    """

    @staticmethod
    def _generate_address(
        scheme: str,
        address: str,
        username: str = '',
        password: str = '',
    ) -> str | None:
        """
        Generate the URL of a proxy from its parts, None for a type that the app does not know.
        """
        if '://' in address:
            scheme, _, address = address.partition('://')
        if scheme.lower() not in PROXY_SCHEMES:
            return None

        login: str = ''
        if username and '@' not in address:
            login = f'{quote(username, safe="")}:{quote(password, safe="")}@'

        return f'{scheme}://{login}{address}'

    @classmethod
    def _parse_curl(cls, command: str) -> str | None:
        """
        Parse a command into the address of its proxy: "curl -x 1.2.3.4:80 -U 'bob:pw' https://a.example".
        """
        try:
            words: list[str] = shlex.split(command)

        except ValueError:
            return None

        address: str = ''
        scheme: str = 'http'
        login: str = ''
        for option, text in zip(words, [*words[1:], ''], strict=True):
            # curl takes '-x1.2.3.4:80' and '-sx 1.2.3.4:80' too.
            found: re.Match[str] | None = re.fullmatch(r'-[a-zA-Z]*?([xU])(.*)', option)
            if option in SCHEME_BY_CURL_OPTION:
                scheme = SCHEME_BY_CURL_OPTION[option]
                address = text
            elif option == '--proxy-user':
                login = text
            elif found and found[1] == 'x':
                address = found[2] or text
            elif found:
                login = found[2] or text
        if not address:
            return None

        username, _, password = login.partition(':')

        return cls._generate_address(
            scheme=scheme,
            address=address,
            username=username,
            password=password,
        )

    @staticmethod
    def _parse_labels(line: str) -> dict[str, str]:
        """
        Parse a line with labels: 'Host: 1.2.3.4 Port: 80' -> {'host': '1.2.3.4', 'port': '80'}.
        """
        # 'user:pass@1.2.3.4:80' and 'host:pass:1.2.3.4:80' have the name of a label for their login.
        if re.fullmatch(LABEL_LOGIN_PATTERN, line.strip()):
            return {}

        labels: list[re.Match[str]] = list(
            re.finditer(PROXY_LABEL_PATTERN, line),
        )
        if not labels or line[:labels[0].start()].strip():
            return {}

        ends: list[int] = [label.start() for label in labels[1:]] + [len(line)]
        part_by_name: dict[str, str] = {
            PROXY_PART_BY_LABEL[label[1].casefold()]: line[label.end():end].strip(' \t,;|')
            for label, end in zip(labels, ends, strict=True)
        }

        # Two proxies in one line, or a password with a link behind it: 'Pass: pw https://a.example/x'.
        is_unclear: bool = len(part_by_name) != len(labels) or any(
            re.search(r'\s\w+://', part)
            for part in part_by_name.values()
        )

        return {} if is_unclear else part_by_name

    @classmethod
    def _join_labels(cls, part_by_name: dict[str, str]) -> str | None:
        """
        Generate the address of a proxy from its labels, None when they have no host or no port.
        """
        address: str = part_by_name.get('host', '')
        # 'server:8080:bob:1234' is a proxy on the host 'server'.
        if not address or re.match(r'\d+(?::|$)', address):
            return None

        if 'port' in part_by_name:
            address = f'{address}:{part_by_name["port"]}'
        if not re.search(r':\d', address):
            return None

        return cls._generate_address(
            scheme=part_by_name.get('scheme') or 'http',
            address=address,
            username=part_by_name.get('username', ''),
            password=part_by_name.get('password', ''),
        )

    @classmethod
    def _fold_labels(cls, text: str) -> str:
        """
        Put the lines of each proxy with labels into one line, other lines stay.
        """
        folded_lines: list[str] = []
        block_lines: list[str] = []
        part_by_name: dict[str, str] = {}
        for line in [*text.splitlines(), None]:
            new_parts: dict[str, str] = cls._parse_labels(line) if line else {}
            is_block_over: bool = line is None or bool(
                line.strip()
                and (not new_parts or new_parts.keys() & part_by_name.keys()),
            )
            if is_block_over and block_lines:
                address: str | None = cls._join_labels(part_by_name)
                folded_lines.extend([address] if address else block_lines)
                block_lines = []
                part_by_name = {}
            if new_parts:
                block_lines.append(line)
                part_by_name |= new_parts
            elif line is not None:
                folded_lines.append(line)

        return '\n'.join(folded_lines)

    @classmethod
    def fold(cls, text: str) -> str:
        """
        Return a text where each curl command and each proxy with labels is one address.
        """
        if re.search(CURL_PATTERN, text):
            text = re.sub(CURL_LINE_END_PATTERN, ' ', text)
            text = '\n'.join(
                (re.match(CURL_PATTERN, line) and cls._parse_curl(line)) or line
                for line in text.splitlines()
            )
        if re.search(PROXY_LABEL_PATTERN, text):
            text = cls._fold_labels(text)

        return text
