import base64
import binascii
import hmac
import re
import struct
from collections.abc import Iterator
from urllib.parse import SplitResult, parse_qs, unquote, urlsplit

from antidetect.constants import (
    MIGRATION_ALGORITHMS,
    MIGRATION_DIGIT_COUNTS,
    SITE_BY_ISSUER,
)
from antidetect.structures import (
    TwoFactorBatch,
    TwoFactorCode,
    TwoFactorKey,
)


class TwoFactorError(ValueError):
    """
    Text that is no 2FA key.
    """


class MigrationReader:
    """
    Reader of the protobuf message in a QR code of Google Authenticator.
    """

    @staticmethod
    def _read_number(content: bytes, start: int) -> tuple[int, int]:
        """
        Read a varint, return it with the place after it.
        """
        number: int = 0
        for index in range(10):
            byte: int = content[start + index]
            number |= (byte & 0x7F) << (7 * index)
            if byte < 0x80:
                return number, start + index + 1

        raise ValueError('The number is too long')

    def _list_fields(self, content: bytes) -> Iterator[tuple[int, int | bytes]]:
        """
        Return the fields of a message by their numbers.
        """
        place: int = 0
        while place < len(content):
            head, place = self._read_number(content=content, start=place)
            number, place = self._read_number(content=content, start=place)
            field_number, wire_kind = head >> 3, head & 7
            if wire_kind == 0:
                yield field_number, number
                continue

            if wire_kind != 2 or place + number > len(content):
                raise ValueError('The message is cut')

            yield field_number, content[place:place + number]
            place += number

    def _parse_key(self, content: bytes) -> TwoFactorKey | None:
        """
        Parse a key, None for one whose codes do not depend on the time.
        """
        # '1' secret, 2 name, 3 issuer, 4 algorithm, 5 digits, 6 kind (1 HOTP, 2 TOTP).
        value_by_number: dict[int, int | bytes] = dict(
            self._list_fields(content),
        )
        algorithm_number: int = value_by_number.get(4, 0)
        algorithm: str | None = MIGRATION_ALGORITHMS.get(algorithm_number)
        is_counted: bool = value_by_number.get(6) == 1
        if is_counted or not algorithm or not value_by_number.get(1):
            return None

        name: str = value_by_number.get(2, b'').decode()
        issuer, _, account = name.rpartition(':')

        return TwoFactorKey(
            secret=base64.b32encode(value_by_number[1]).decode().rstrip('='),
            algorithm=algorithm,
            digit_count=MIGRATION_DIGIT_COUNTS.get(
                value_by_number.get(5, 0),
                6,
            ),
            site=value_by_number.get(3, b'').decode() or issuer,
            account=account.strip(),
        )

    def read(self, data: str) -> TwoFactorBatch:
        """
        Read the keys of one QR code, Google Authenticator puts up to ten into it.
        """
        content: bytes = base64.b64decode(data.replace(' ', '+'), validate=True)
        keys: list[TwoFactorKey] = []
        left_count: int = 0
        number_by_field: dict[int, int] = {}
        for field_number, value in self._list_fields(content):
            if field_number != 1:
                number_by_field[field_number] = value
                continue

            key: TwoFactorKey | None = self._parse_key(value)
            if key:
                keys.append(key)
            else:
                left_count += 1

        return TwoFactorBatch(
            keys=keys,
            left_count=left_count,
            part_count=number_by_field.get(3, 1),
            part_index=number_by_field.get(4, 0),
        )


class TwoFactorMaker:
    """
    Keys and codes of 2FA as authenticator apps make them, RFC 6238.
    """

    def __init__(self):
        self.reader: MigrationReader = MigrationReader()

    @staticmethod
    def find_site(text: str) -> str:
        """
        Return the site of a name in a QR code: 'GitHub' -> 'github.com', 'My shop' -> ''.
        """
        name: str = text.strip().casefold()
        # 'https://shop.example/login', 'shop.example' and 'www.shop.example' are addresses.
        address: str = name if '://' in name else f'https://{name}'
        try:
            host: str = urlsplit(address).hostname or ''

        except ValueError:
            return ''

        if '.' in host and ' ' not in host:
            return host.removeprefix('www.')

        return SITE_BY_ISSUER.get(name, '')

    @staticmethod
    def _parse_secret(text: str) -> str:
        """
        Parse a key in groups of letters: 'jbsw y3dp-ehpk 3pxp' -> 'JBSWY3DPEHPK3PXP'.
        """
        secret: str = re.sub(r'[\s=-]', '', text).upper()
        if re.fullmatch(r'\d{6,8}', secret):
            raise TwoFactorError(
                'This is a code, not a key: a site shows the key next to its QR code when you '
                'turn on 2FA.',
            )

        if not re.fullmatch(r'[A-Z2-7]+', secret):
            raise TwoFactorError(
                'This is not a 2FA key: a key has only the letters A to Z and the digits 2 to 7.',
            )

        # 'JBSWY3DPE' is cut: base32 ends with a group of 2, 4, 5, 7 or 8 letters.
        is_cut: bool = len(secret) < 8 or len(secret) % 8 in (1, 3, 6)
        if is_cut:
            raise TwoFactorError('A part of the key is missing: copy the whole key.')

        return secret

    @staticmethod
    def _parse_number(text: str, part_title: str, numbers: range) -> int:
        """
        Parse a number of a link of an authenticator app.
        """
        # Trap: `int()` raises an error of its own for more than 4300 digits.
        if not re.fullmatch(r'[0-9]{1,3}', text) or int(text) not in numbers:
            raise TwoFactorError(
                f'The link has {part_title} that no authenticator app takes: copy the key itself.',
            )

        return int(text)

    @staticmethod
    def _split_link(link: str) -> SplitResult:
        """
        Split a link of an authenticator app, a broken one gets a text for the person.
        """
        try:
            return urlsplit(link)

        except ValueError as error:
            # 'otpauth://[/x' -> 'Invalid IPv6 URL'.
            raise TwoFactorError(
                'The link of the QR code is damaged: copy the key itself.',
            ) from error

    def _parse_link(self, link: str) -> TwoFactorKey:
        """
        Parse the text of a QR code: 'otpauth://totp/Shop:ann?secret=JBSWY3DPEHPK3PXP&issuer=Shop'.
        """
        parts: SplitResult = self._split_link(link)
        if parts.netloc.lower() != 'totp':
            raise TwoFactorError(
                'The codes of this key do not depend on the time, the app makes only those that '
                'change every 30 seconds.',
            )

        text_by_name: dict[str, str] = {
            name.lower(): texts[0]
            for name, texts in parse_qs(parts.query).items()
        }
        label: str = unquote(parts.path.lstrip('/'))
        issuer, _, account = label.rpartition(':')
        algorithm: str = text_by_name.get('algorithm', 'SHA1').upper().replace('-', '')
        if algorithm not in ('SHA1', 'SHA256', 'SHA512'):
            raise TwoFactorError(f'The app makes no codes with {algorithm}.')

        return TwoFactorKey(
            secret=self._parse_secret(text_by_name.get('secret', '')),
            algorithm=algorithm,
            digit_count=self._parse_number(
                text=text_by_name.get('digits', '6'),
                part_title='a length of codes',
                numbers=range(6, 9),
            ),
            period_s=self._parse_number(
                text=text_by_name.get('period', '30'),
                part_title='a period',
                numbers=range(10, 301),
            ),
            site=text_by_name.get('issuer', issuer).strip(),
            account=account.strip(),
        )

    def _parse_migration(self, link: str) -> TwoFactorBatch:
        """
        Parse an export of Google Authenticator: 'otpauth-migration://offline?data=CjEKCkhl...'.
        """
        data: str = parse_qs(self._split_link(link).query).get('data', [''])[0]
        try:
            batch: TwoFactorBatch = self.reader.read(data)

        except (binascii.Error, IndexError, ValueError) as error:
            raise TwoFactorError(
                'The export of Google Authenticator is damaged: show its QR code again.',
            ) from error

        if not batch.keys:
            raise TwoFactorError(
                'This export of Google Authenticator has no keys whose codes depend on the time.',
            )

        return batch

    def parse(self, text: str) -> TwoFactorBatch:
        """
        Parse a key as a site shows it, the link of a QR code or an export with several keys.
        """
        text = text.strip()
        if not text:
            raise TwoFactorError('Paste the key that the site shows next to its QR code.')

        if text.casefold().startswith('otpauth-migration://'):
            return self._parse_migration(text)

        if text.casefold().startswith('otpauth://'):
            return TwoFactorBatch(keys=[self._parse_link(text)])

        key: TwoFactorKey = TwoFactorKey(secret=self._parse_secret(text))

        return TwoFactorBatch(keys=[key])

    def parse_key(self, text: str) -> TwoFactorKey:
        """
        Parse one key.
        """
        batch: TwoFactorBatch = self.parse(text)
        if len(batch.keys) > 1:
            raise TwoFactorError(
                f'This is an export of Google Authenticator with {len(batch.keys)} keys: import '
                'it on the page Logins.',
            )

        return batch.keys[0]

    @staticmethod
    def generate_code(key: TwoFactorKey, at_s: float) -> TwoFactorCode:
        """
        Generate the code of a moment.
        """
        padding: str = '=' * (-len(key.secret) % 8)
        period_index: int = int(at_s // key.period_s)
        digest: bytes = hmac.new(
            key=base64.b32decode(key.secret + padding),
            msg=struct.pack('>Q', period_index),
            digestmod=key.algorithm.lower(),
        ).digest()
        offset: int = digest[-1] & 0x0F
        number: int = int.from_bytes(digest[offset:offset + 4], 'big') & 0x7FFFFFFF

        return TwoFactorCode(
            text=str(number % 10 ** key.digit_count).zfill(key.digit_count),
            period_index=period_index,
            left_s=key.period_s - at_s % key.period_s,
        )
