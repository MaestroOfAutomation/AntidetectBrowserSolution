import base64

import pytest

from antidetect.structures import TwoFactorKey
from antidetect.two_factor import TwoFactorError, TwoFactorMaker

KEY = 'JBSWY3DPEHPK3PXP'
MAKER = TwoFactorMaker()


def make_rfc_key(algorithm: str, length: int) -> TwoFactorKey:
    """Ключ из приложения B к RFC 6238: повторённые цифры 1234567890 нужной длины."""
    seed = (b'1234567890' * 7)[:length]

    return TwoFactorKey(secret=base64.b32encode(seed).decode().rstrip('='), algorithm=algorithm, digit_count=8)


def pack_number(number: int) -> bytes:
    """Число protobuf: по семь бит, у всех байтов кроме последнего старший бит стоит."""
    packed = b''
    while number > 0x7F:
        packed += bytes([number & 0x7F | 0x80])
        number >>= 7

    return packed + bytes([number])


def pack_field(number: int, value: int | bytes) -> bytes:
    """Поле protobuf: число или кусок байтов со своей длиной."""
    if isinstance(value, int):
        return pack_number(number << 3) + pack_number(value)

    return pack_number(number << 3 | 2) + pack_number(len(value)) + value


def make_export(*keys: tuple[bytes, str, str, int], part_count: int = 1, part_index: int = 0) -> str:
    """Ссылка из QR-кода переноса Google Authenticator: ключ, имя, сайт и вид (2 это время, 1 это счётчик)."""
    content = b''.join(
        pack_field(1, b''.join((
            pack_field(1, secret),
            pack_field(2, name.encode()),
            pack_field(3, issuer.encode()),
            pack_field(4, 1),
            pack_field(5, 1),
            pack_field(6, kind),
        )))
        for secret, name, issuer, kind in keys
    )
    content += pack_field(2, 1) + pack_field(3, part_count) + pack_field(4, part_index)

    return f'otpauth-migration://offline?data={base64.b64encode(content).decode().replace("+", "%2B")}'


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
    """Ссылка из QR-кода несёт и сайт, и аккаунт, и свои настройки."""
    link = f'otpauth://totp/Shop%20DE:ann%40mail.example?secret={KEY}&issuer=Shop%20DE&algorithm=sha-256&digits=8&period=60'
    key = MAKER.parse_key(link)
    assert (key.site, key.account, key.algorithm, key.digit_count, key.period_s) == ('Shop DE', 'ann@mail.example', 'SHA256', 8, 60)


@pytest.mark.parametrize(('text', 'problem'), [
    ('', 'Paste the key'),
    ('482 193', 'This is a code, not a key'),
    ('JBSWY3DPEHPK3PX0', 'letters A to Z and the digits 2 to 7'),
    ('пароль', 'This is not a 2FA key'),
    ('JBSWY3', 'A part of the key is missing'),
    ('JBSWY3DPEHPK3PXPA', 'A part of the key is missing'),
    (f'otpauth://hotp/Shop?secret={KEY}&counter=1', 'do not depend on the time'),
    ('otpauth-migration://offline?data=CjEKCkhlbGxvId', 'export of Google Authenticator is damaged'),
    ('otpauth-migration://offline', 'has no keys'),
    (f'otpauth://totp/Shop?secret={KEY}&digits=12', 'a length of codes'),
    (f'otpauth://totp/Shop?secret={KEY}&digits={"6" * 5000}', 'a length of codes'),
    (f'otpauth://totp/Shop?secret={KEY}&digits=%D9%A6', 'a length of codes'),
    (f'otpauth://totp/Shop?secret={KEY}&period=0', 'a period'),
    (f'otpauth://totp/Shop?secret={KEY}&algorithm=MD5', 'no codes with MD5'),
    ('otpauth://totp/Shop', 'This is not a 2FA key'),
    ('otpauth://[/x', 'The link of the QR code is damaged'),
    (f'OTPAUTH://[totp]/Shop?secret={KEY}', 'The link of the QR code is damaged'),
])
def test_wrong_key_says_what_to_do(text: str, problem: str):
    """Код вместо ключа, обрывок, кривая ссылка: причина словами, самого ключа в ней нет."""
    with pytest.raises(TwoFactorError, match=problem) as error:
        MAKER.parse_key(text)
    assert KEY not in str(error.value)


def test_export_of_google_authenticator():
    """В одном QR-коде несколько ключей: счётчики не берутся, номер кода из серии виден."""
    link = make_export(
        (base64.b32decode(KEY), 'GitHub:ann', 'GitHub', 2),
        (b'12345678901234567890', 'bob@mail.example', '', 2),
        (b'12345678901234567890', 'old', 'Bank', 1),
        part_count=3,
        part_index=1,
    )
    batch = MAKER.parse(link)
    assert [(key.secret, key.site, key.account) for key in batch.keys] == [
        (KEY, 'GitHub', 'ann'),
        (base64.b32encode(b'12345678901234567890').decode(), '', 'bob@mail.example'),
    ]
    assert (batch.left_count, batch.part_count, batch.part_index) == (1, 3, 1)
    with pytest.raises(TwoFactorError, match='with 2 keys: import it on the page Logins'):
        MAKER.parse_key(link)


@pytest.mark.parametrize(('text', 'site'), [
    ('GitHub', 'github.com'),
    ('google', 'google.com'),
    ('www.shop.example', 'shop.example'),
    ('https://Shop.example/login', 'shop.example'),
    ('My shop', ''),
    ('X', 'x.com'),
    ('https://[', ''),
])
def test_site_of_name(text: str, site: str):
    """Название из QR-кода становится адресом, только когда сайт известен точно."""
    assert MAKER.find_site(text) == site
