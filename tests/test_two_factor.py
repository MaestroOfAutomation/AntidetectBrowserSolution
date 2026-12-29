import base64
import stat
import sys
from pathlib import Path

import pytest

from antidetect.constants import TWO_FACTOR_FILE
from antidetect.manager import ProfileManager
from antidetect.structures import Profile, TwoFactorKey
from antidetect.two_factor import TwoFactorBook, TwoFactorError, TwoFactorMaker

KEY = 'JBSWY3DPEHPK3PXP'
MAKER = TwoFactorMaker()


def make_rfc_key(algorithm: str, length: int) -> TwoFactorKey:
    """Ключ из приложения B к RFC 6238: повторённые цифры 1234567890 нужной длины."""
    seed = (b'1234567890' * 7)[:length]

    return TwoFactorKey(secret=base64.b32encode(seed).decode().rstrip('='), algorithm=algorithm, digit_count=8)


@pytest.mark.parametrize(('at_s', 'codes'), [
    (59, ('94287082', '46119246', '90693936')),
    (1111111109, ('07081804', '68084774', '25091201')),
    (1111111111, ('14050471', '67062674', '99943326')),
    (1234567890, ('89005924', '91819424', '93441116')),
    (2000000000, ('69279037', '90698825', '38618901')),
    (20000000000, ('65353130', '77737706', '47863826')),
])
def test_codes_of_rfc(at_s: int, codes: tuple[str, str, str]):
    """Коды из таблицы RFC 6238 для SHA1, SHA256 и SHA512."""
    keys = [make_rfc_key('SHA1', 20), make_rfc_key('SHA256', 32), make_rfc_key('SHA512', 64)]
    assert tuple(MAKER.generate_code(key, at_s).text for key in keys) == codes


def test_code_changes_at_border():
    """До границы периода код прежний, на границе уже следующий, и у него снова все 30 секунд."""
    key = MAKER.parse_key(KEY)
    last = MAKER.generate_code(key, 1_800_000_029.75)
    first = MAKER.generate_code(key, 1_800_000_030.0)
    assert (last.period_index + 1, last.left_s, first.left_s) == (first.period_index, 0.25, 30.0)
    assert last.text == MAKER.generate_code(key, 1_800_000_000).text != first.text


@pytest.mark.parametrize('text', [
    KEY,
    'jbsw y3dp ehpk 3pxp',
    ' JBSW-Y3DP-EHPK-3PXP==\n',
    f'otpauth://totp/?secret={KEY.lower()}',
])
def test_key_as_sites_show_it(text: str):
    """Пробелы, дефисы, строчные буквы и знаки «=» ключа не меняют."""
    assert MAKER.parse_key(text).secret == KEY


def test_link_of_qr_code():
    """Ссылка из QR-кода несёт и сайт, и аккаунт, и свои настройки, а то, что вписал человек, главнее."""
    link = f'otpauth://totp/Shop%20DE:ann%40mail.example?secret={KEY}&issuer=Shop%20DE&algorithm=sha-256&digits=8&period=60'
    key = MAKER.parse_key(link)
    assert (key.site, key.account, key.algorithm, key.digit_count, key.period_s) == ('Shop DE', 'ann@mail.example', 'SHA256', 8, 60)
    assert MAKER.parse_key(link, site='https://www.shop.example/login').site == 'shop.example'


@pytest.mark.parametrize(('text', 'problem'), [
    ('', 'Paste the key'),
    ('482 193', 'This is a code, not a key'),
    ('JBSWY3DPEHPK3PX0', 'letters A to Z and the digits 2 to 7'),
    ('пароль', 'This is not a 2FA key'),
    ('JBSWY3', 'A part of the key is missing'),
    ('JBSWY3DPEHPK3PXPA', 'A part of the key is missing'),
    (f'otpauth://hotp/Shop?secret={KEY}&counter=1', 'do not depend on the time'),
    ('otpauth-migration://offline?data=CjEKCkhlbGxvId', 'export of Google Authenticator'),
    (f'otpauth://totp/Shop?secret={KEY}&digits=12', 'a length of codes'),
    (f'otpauth://totp/Shop?secret={KEY}&period=0', 'a period'),
    (f'otpauth://totp/Shop?secret={KEY}&algorithm=MD5', 'no codes with MD5'),
    ('otpauth://totp/Shop', 'This is not a 2FA key'),
])
def test_wrong_key_says_what_to_do(text: str, problem: str):
    """Код вместо ключа, обрывок, счётчик вместо времени: причина словами, самого ключа в ней нет."""
    with pytest.raises(TwoFactorError, match=problem) as error:
        MAKER.parse_key(text)
    assert KEY not in str(error.value)


@pytest.fixture
def book(tmp_path: Path) -> TwoFactorBook:
    """Ключи профиля «shop» в пустой папке данных."""
    store = ProfileManager(tmp_path / 'data').store
    store.save_profile(Profile(profile_id='shop', name='shop'))

    return TwoFactorBook(store)


def test_key_stays_with_its_owner(book: TwoFactorBook):
    """Файл читает только хозяин, в profile.json и в тексте объекта ключа нет, последний удалённый уносит файл."""
    book.add_key('shop', MAKER.parse_key(KEY, site='shop.example'))
    path = book.store.profiles_path / 'shop' / TWO_FACTOR_FILE
    if sys.platform != 'win32':
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert KEY not in (path.parent / 'profile.json').read_text(encoding='utf-8')
    [key] = book.list_keys('shop')
    assert KEY not in f'{key} {key!r}'
    book.delete_key('shop', key.key_id)
    assert not path.exists()


def test_same_key_is_kept_once(book: TwoFactorBook):
    """Тот же ключ с другим названием заменяет прежний, а не встаёт рядом."""
    for site in ('GitHub', 'github.com'):
        book.add_key('shop', MAKER.parse_key(KEY, site=site))
    assert [key.site for key in book.list_keys('shop')] == ['github.com']


def test_damaged_file_does_not_show_its_keys(book: TwoFactorBook):
    """Испорченный файл назван по пути, без своего содержимого."""
    path = book.store.profiles_path / 'shop' / TWO_FACTOR_FILE
    path.write_text(f'{{"keys": [{{"secret": ["{KEY}"]}}]}}', encoding='utf-8')
    with pytest.raises(TwoFactorError, match='are damaged') as error:
        book.list_keys('shop')
    assert KEY not in str(error.value)
    assert error.value.__cause__ is None


@pytest.mark.parametrize(('host', 'known_texts', 'account'), [
    ('shop.example', ['bob@mail.example', ''], 'bob@mail.example'),
    ('accounts.shop.example', ['ANN@mail.example'], 'ann@mail.example'),
    ('github.com', [], 'dev'),
    ('shop.example', ['eve@mail.example', ''], None),
    ('othershop.example', ['ann@mail.example'], None),
    ('shop.example.evil.example', ['ann@mail.example'], None),
])
def test_key_of_site(book: TwoFactorBook, host: str, known_texts: list[str], account: str | None):
    """Ключ берётся только для своего сайта, из двух аккаунтов нужен тот, что есть среди значений задачи."""
    for index, (site, name) in enumerate([
        ('shop.example', 'ann@mail.example'),
        ('shop.example', 'bob@mail.example'),
        ('GitHub', 'dev'),
        ('shop.example', ''),
    ]):
        book.add_key('shop', MAKER.parse_key(f'{KEY}{"ABCD"[index] * 8}', site=site, account=name))
    if account is None:
        with pytest.raises(TwoFactorError, match='ask the person for the code'):
            book.get_key('shop', host=host, known_texts=known_texts)
        return

    assert book.get_key('shop', host=host, known_texts=known_texts).account == account
