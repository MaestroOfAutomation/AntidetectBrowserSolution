from antidetect.constants import SHA256_SIGNATURE_PREFIX


class RsaKey:
    """
    Public RSA key of a .crx.
    """

    def __init__(self, content: bytes):
        # b'\x30\x82\x01\x22' + the algorithm + b'\x03\x82\x01\x0f\x00' + b'\x30\x82\x01\x0a' +
        # the modulus and the exponent.
        key_info, _ = self._parse_element(content)
        _, bits = self._parse_element(key_info)
        bit_string, _ = self._parse_element(bits)
        numbers, _ = self._parse_element(bit_string[1:])
        modulus, rest = self._parse_element(numbers)
        exponent, _ = self._parse_element(rest)
        self.max_modulus_bits: int = 8_192
        self.max_exponent_bits: int = 33
        self.modulus: int = int.from_bytes(modulus)
        self.exponent: int = int.from_bytes(exponent)

    @staticmethod
    def _parse_element(content: bytes) -> tuple[bytes, bytes]:
        """
        Parse the first element of DER and return the rest: b'\\x02\\x01\\x03!' -> b'\\x03', b'!'.
        """
        start: int = 2
        size: int = content[1]
        if size >= 0x80:
            start += size - 0x80
            size = int.from_bytes(content[2:start])

        return content[start:start + size], content[start + size:]

    def is_signed(self, signature: bytes, digest: bytes) -> bool:
        """
        Check a signature of PKCS#1 v1.5 over a SHA-256 digest.
        """
        size: int = (self.modulus.bit_length() + 7) // 8
        signed_info: bytes = SHA256_SIGNATURE_PREFIX + digest
        padding: bytes = b'\xff' * (size - len(signed_info) - 3)
        expected: bytes = b'\x00\x01' + padding + b'\x00' + signed_info
        number: int = int.from_bytes(signature)
        if len(signature) != size or number >= self.modulus:
            return False

        # Chrome takes no longer keys: with one of a million bits `pow()` runs for hours.
        if (
            self.modulus.bit_length() > self.max_modulus_bits
            or self.exponent.bit_length() > self.max_exponent_bits
        ):
            return False

        opened: int = pow(number, self.exponent, self.modulus)

        return opened.to_bytes(size) == expected
