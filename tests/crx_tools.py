import struct
from hashlib import sha256

# Ключ только для этих тестов: 768 бит хватает и подписывают быстро.
PRIMES = (
    0xdd465a979606eb001894bbb8e38cccf0685e534715cf41dbd7222131183a714adc40c5f9abfb3e79d2821804a0533c11,
    0xc3ddd15a6dcd70dedb2ac814f0821986ecd77aa60e80f2ea8f16c39357566c5d902b18568a60b6f2bfd57733def83e13,
)
EXPONENT = 65537
CONTEXT = b'CRX3 SignedData\x00'


def make_field(number: int, content: bytes) -> bytes:
    """Поле protobuf из байтов."""
    encoded = b''
    for value in ((number << 3) | 2, len(content)):
        while value > 0x7F:
            encoded += bytes([value & 0x7F | 0x80])
            value >>= 7
        encoded += bytes([value])

    return encoded + content


def make_der(tag: int, content: bytes) -> bytes:
    """Элемент DER с длиной в двух байтах."""
    return bytes([tag, 0x82]) + len(content).to_bytes(2) + content


def make_public_key(modulus: int = PRIMES[0] * PRIMES[1]) -> bytes:
    """Открытый ключ в том виде, в котором он лежит в .crx."""
    number = b'\x00' + modulus.to_bytes((modulus.bit_length() + 7) // 8)
    numbers = make_der(2, number) + b'\x02\x03' + EXPONENT.to_bytes(3)
    algorithm = bytes.fromhex('300d06092a864886f70d0101010500')

    return make_der(0x30, algorithm + make_der(3, b'\x00' + make_der(0x30, numbers)))


KEY = make_public_key()


def sign(content: bytes) -> bytes:
    """Подпись PKCS#1 v1.5 с SHA-256."""
    first, second = PRIMES
    prefix = bytes.fromhex('3031300d060960864801650304020105000420')
    block = b'\x00\x01' + b'\xff' * (96 - 54) + b'\x00' + prefix + sha256(content).digest()
    private = pow(EXPONENT, -1, (first - 1) * (second - 1))

    return pow(int.from_bytes(block), private, first * second).to_bytes(96)


def make_crx(
    archive: bytes,
    version: int = 3,
    signature: bytes | None = None,
    key: bytes = KEY,
) -> bytes:
    """Файл магазина: подпись самого магазина, подпись автора и отпечаток ключа автора, от которого id."""
    signed_data = make_field(1, sha256(key).digest()[:16])
    if signature is None:
        signature = sign(CONTEXT + struct.pack('<I', len(signed_data)) + signed_data + archive)
    own_proof = make_field(1, key)
    if signature:
        own_proof += make_field(2, signature)
    header = make_field(2, make_field(1, b'key of the store') + make_field(2, b'signature'))
    header += make_field(2, own_proof) + make_field(10000, signed_data)

    return b'Cr24' + struct.pack('<II', version, len(header)) + header + archive
