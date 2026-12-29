import base64
import hmac
import re
import struct
from collections.abc import Collection
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from pydantic import ValidationError

from antidetect.constants import TWO_FACTOR_FILE
from antidetect.store import Store
from antidetect.structures import (
    TwoFactorCode,
    TwoFactorKey,
    TwoFactorKeys,
)


class TwoFactorError(ValueError):
    """
    Text that is no 2FA key, or a site without a key in the profile.
    """


class TwoFactorMaker:
    """
    Keys and codes of 2FA as authenticator apps make them, RFC 6238.
    """

    @staticmethod
    def _clean_site(text: str) -> str:
        """
        Return the site of an address, a name stays: 'https://shop.example/login' -> 'shop.example'.
        """
        site: str = ' '.join(text.split())
        address: str = site if '://' in site else f'https://{site}'
        if ' ' in site or '.' not in site:
            return site

        try:
            host: str = urlsplit(address).hostname or site

        except ValueError:
            return site

        return host.removeprefix('www.')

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
    def _parse_number(text: str, title: str, numbers: range) -> int:
        """
        Parse a number of a link of an authenticator app.
        """
        if not text.isdecimal() or int(text) not in numbers:
            raise TwoFactorError(
                f'The link has {title} that no authenticator app takes: copy the key itself.',
            )

        return int(text)

    def _parse_link(self, link: str) -> TwoFactorKey:
        """
        Parse the text of a QR code: 'otpauth://totp/Shop:ann?secret=JBSWY3DPEHPK3PXP&issuer=Shop'.
        """
        parts = urlsplit(link)
        if parts.scheme.lower() == 'otpauth-migration':
            raise TwoFactorError(
                'This is an export of Google Authenticator with several keys: turn 2FA on again on '
                'the site and copy the key from there.',
            )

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
                title='a length of codes',
                numbers=range(6, 9),
            ),
            period_s=self._parse_number(
                text=text_by_name.get('period', '30'),
                title='a period',
                numbers=range(10, 301),
            ),
            site=self._clean_site(text_by_name.get('issuer', issuer)),
            account=account.strip(),
        )

    def parse_key(self, text: str, site: str = '', account: str = '') -> TwoFactorKey:
        """
        Parse a key as a site shows it or the link of its QR code.
        """
        text = text.strip()
        if not text:
            raise TwoFactorError('Paste the key that the site shows next to its QR code.')

        if text.lower().startswith(('otpauth://', 'otpauth-migration://')):
            key: TwoFactorKey = self._parse_link(text)
        else:
            key = TwoFactorKey(secret=self._parse_secret(text))

        return key.model_copy(update={
            'site': self._clean_site(site) or key.site,
            'account': account.strip() or key.account,
        })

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


class TwoFactorBook:
    """
    2FA keys of the accounts of each profile, in profiles/<id>/two-factor.json.
    """

    def __init__(self, store: Store):
        self.store: Store = store

    def _determine_path(self, profile_id: str) -> Path:
        """
        Return the file with the keys of a profile.
        """
        return self.store.profiles_path / profile_id / TWO_FACTOR_FILE

    def list_keys(self, profile_id: str) -> list[TwoFactorKey]:
        """
        Return the keys of a profile in the order in which they were added.
        """
        path: Path = self._determine_path(profile_id)
        try:
            return TwoFactorKeys.model_validate_json(path.read_bytes()).keys

        except FileNotFoundError:
            return []

        except ValidationError:
            # The error of pydantic has the keys: "input_value={'secret': 'JBSWY3DPEHPK3PXP'}".
            raise TwoFactorError(f'The 2FA keys in {path} are damaged.') from None

    def has_keys(self, profile_id: str) -> bool:
        """
        Check if a profile has a file with keys.
        """
        return self._determine_path(profile_id).exists()

    def save_keys(self, profile_id: str, keys: list[TwoFactorKey]):
        """
        Save the keys of a profile in a file that only its owner reads.
        """
        path: Path = self._determine_path(profile_id)
        if not keys:
            path.unlink(missing_ok=True)
            return

        self.store.write_atomic(
            path=path,
            text=TwoFactorKeys(keys=keys).model_dump_json(indent=2),
        )

    def add_key(self, profile_id: str, key: TwoFactorKey):
        """
        Add a key to a profile, one that it has already gets the new site and account.
        """
        keys: list[TwoFactorKey] = [
            known
            for known in self.list_keys(profile_id)
            if known.secret != key.secret
        ]
        self.save_keys(profile_id=profile_id, keys=[*keys, key])

    def delete_key(self, profile_id: str, key_id: str):
        """
        Delete a key of a profile.
        """
        keys: list[TwoFactorKey] = [
            key
            for key in self.list_keys(profile_id)
            if key.key_id != key_id
        ]
        self.save_keys(profile_id=profile_id, keys=keys)

    @staticmethod
    def _is_for(key: TwoFactorKey, host: str) -> bool:
        """
        Check if a key is for a site, a link of a QR code says only 'GitHub' for 'github.com'.
        """
        site: str = key.site.casefold()
        if '.' in site:
            return host == site or host.endswith(f'.{site}')

        return bool(site) and site.replace(' ', '') in host

    def get_key(
        self,
        profile_id: str,
        host: str,
        known_texts: Collection[str],
    ) -> TwoFactorKey:
        """
        Return the key of a profile for a site, of several the one whose account a run knows.
        """
        fitting: list[TwoFactorKey] = [
            key
            for key in self.list_keys(profile_id)
            if self._is_for(key=key, host=host.casefold())
        ]
        if len(fitting) > 1:
            texts: set[str] = {text.casefold() for text in known_texts}
            fitting = [
                key
                for key in fitting
                if key.account and key.account.casefold() in texts
            ]
        if len(fitting) != 1:
            raise TwoFactorError(
                f'the profile has no 2FA key for {host}, or several without the account of this '
                'task: ask the person for the code',
            )

        return fitting[0]
