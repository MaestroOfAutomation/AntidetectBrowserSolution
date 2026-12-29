import base64
import binascii
import json
import secrets
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
    load_der_private_key,
)
from pydantic import JsonValue

from antidetect.structures import (
    NewPasskey,
    Passkey,
    PasskeyAction,
    PasskeyRequest,
)


class PasskeyRequestError(ValueError):
    """
    Request of a site that has no sense, Chrome lets none of them through.
    """


class PasskeyMaker:
    """
    Authenticator for the passkeys of the vault: keys, signatures and answers of WebAuthn.
    """

    def __init__(self):
        # ES256, the only algorithm that every site takes.
        self.algorithm: int = -7
        # Zeros: the authenticator does not tell sites its model.
        self.model_id: bytes = bytes(16)
        # User present and verified, the key can move to another device and has a copy.
        self.sign_flags: int = 0b0001_1101
        # The new key is in the answer.
        self.create_flags: int = self.sign_flags | 0b0100_0000

    @staticmethod
    def encode(content: bytes) -> str:
        """
        Encode bytes as sites get them: base64url without padding.
        """
        return base64.urlsafe_b64encode(content).rstrip(b'=').decode()

    @staticmethod
    def _decode(text: str) -> bytes:
        """
        Decode base64url without padding.
        """
        return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))

    def parse_request(
        self,
        action: PasskeyAction,
        request_id: int,
        details: str,
    ) -> PasskeyRequest:
        """
        Parse the options of a site: {"challenge": "...", "rpId": "shop.example", ...}.
        """
        try:
            options: dict[str, JsonValue] = json.loads(details)
            caller: dict[str, JsonValue] = options['extensions']['remoteDesktopClientOverride']
            is_new: bool = action is PasskeyAction.CREATE
            user: dict[str, str] = options['user'] if is_new else {}
            selection: dict[str, JsonValue] = options.get('authenticatorSelection') or {}
            listed: list[dict[str, str]] = (
                options.get('excludeCredentials' if is_new else 'allowCredentials') or []
            )

            return PasskeyRequest(
                request_id=request_id,
                action=action,
                rp_id=options['rp']['id'] if is_new else options['rpId'],
                origin=caller['origin'],
                is_cross_origin=not caller['sameOriginWithAncestors'],
                challenge=self.encode(self._decode(options['challenge'])),
                user_id=self.encode(self._decode(user['id'])) if is_new else '',
                user_name=user.get('name', ''),
                display_name=user.get('displayName', ''),
                algorithms=[
                    parameters['alg']
                    for parameters in options.get('pubKeyCredParams', [])
                ],
                listed_ids=[credential['id'] for credential in listed],
                extension_names=[*options['extensions']],
                needs_other_device=(
                    selection.get('authenticatorAttachment') == 'cross-platform'
                ),
            )

        except (KeyError, TypeError, ValueError, binascii.Error) as error:
            raise PasskeyRequestError(
                f'The request of the site is not clear: {type(error).__name__}',
            ) from error

    @staticmethod
    def _generate_client_data(request: PasskeyRequest) -> bytes:
        """
        Generate the part of the answer that ties it to the page, in the order of Chrome.
        """
        client_data: dict[str, JsonValue] = {
            'type': f'webauthn.{request.action.value}',
            'challenge': request.challenge,
            'origin': request.origin,
            'crossOrigin': request.is_cross_origin,
        }

        return json.dumps(client_data, separators=(',', ':')).encode()

    @staticmethod
    def _generate_bytes_head(size: int) -> bytes:
        """
        Generate the CBOR head of a byte string.
        """
        if size < 256:
            return bytes([0x58, size])

        return b'\x59' + size.to_bytes(2, 'big')

    def _generate_authenticator_data(self, rp_id: str, flags: int) -> bytes:
        """
        Generate the signed facts: the site, the flags and a counter that stays at zero.
        """
        return sha256(rp_id.encode()).digest() + bytes([flags]) + bytes(4)

    @staticmethod
    def _generate_cose_key(public_key: ec.EllipticCurvePublicKey) -> bytes:
        """
        Generate a public key in the CBOR form of WebAuthn.
        """
        numbers: ec.EllipticCurvePublicNumbers = public_key.public_numbers()

        # {1: 2, 3: -7, -1: 1, -2: x, -3: y}: the curve P-256 for ES256.
        return b''.join((
            bytes.fromhex('a5010203262001215820'),
            numbers.x.to_bytes(32, 'big'),
            bytes.fromhex('225820'),
            numbers.y.to_bytes(32, 'big'),
        ))

    def _generate_answer(
        self,
        passkey_id: str,
        response: dict[str, JsonValue],
        extension_results: dict[str, JsonValue],
    ) -> str:
        """
        Generate the answer that Chrome turns into a PublicKeyCredential.
        """
        return json.dumps({
            'type': 'public-key',
            'id': passkey_id,
            'rawId': passkey_id,
            'authenticatorAttachment': 'platform',
            'response': response,
            'clientExtensionResults': extension_results,
        })

    def is_supported(self, request: PasskeyRequest) -> bool:
        """
        Check if a site takes the algorithm of the passkeys.
        """
        # Chrome puts ES256 and RS256 in place of an empty list.
        return not request.algorithms or self.algorithm in request.algorithms

    def create(self, request: PasskeyRequest) -> NewPasskey:
        """
        Create a passkey for a site and the answer about it.
        """
        private_key: ec.EllipticCurvePrivateKey = ec.generate_private_key(
            ec.SECP256R1(),
        )
        public_key: ec.EllipticCurvePublicKey = private_key.public_key()
        raw_id: bytes = secrets.token_bytes(32)
        authenticator_data: bytes = b''.join((
            self._generate_authenticator_data(
                rp_id=request.rp_id,
                flags=self.create_flags,
            ),
            self.model_id,
            len(raw_id).to_bytes(2, 'big'),
            raw_id,
            self._generate_cose_key(public_key),
        ))
        # {"fmt": "none", "attStmt": {}, "authData": h'...'}
        attestation: bytes = b''.join((
            b'\xa3\x63fmt\x64none\x67attStmt\xa0\x68authData',
            self._generate_bytes_head(len(authenticator_data)),
            authenticator_data,
        ))
        extension_results: dict[str, JsonValue] = {}
        if 'credProps' in request.extension_names:
            extension_results['credProps'] = {'rk': True}
        if 'prf' in request.extension_names:
            extension_results['prf'] = {'enabled': False}
        public_bytes: bytes = public_key.public_bytes(
            Encoding.DER,
            PublicFormat.SubjectPublicKeyInfo,
        )
        private_bytes: bytes = private_key.private_bytes(
            Encoding.DER,
            PrivateFormat.PKCS8,
            NoEncryption(),
        )
        passkey: Passkey = Passkey(
            passkey_id=self.encode(raw_id),
            rp_id=request.rp_id,
            user_id=request.user_id,
            user_name=request.user_name,
            display_name=request.display_name,
            private_key=base64.b64encode(private_bytes).decode(),
        )
        answer: str = self._generate_answer(
            passkey_id=passkey.passkey_id,
            response={
                'clientDataJSON': self.encode(self._generate_client_data(request)),
                'attestationObject': self.encode(attestation),
                'authenticatorData': self.encode(authenticator_data),
                'publicKey': self.encode(public_bytes),
                'publicKeyAlgorithm': self.algorithm,
                'transports': ['internal'],
            },
            extension_results=extension_results,
        )

        return NewPasskey(passkey=passkey, answer=answer)

    def sign(self, request: PasskeyRequest, passkey: Passkey) -> str:
        """
        Sign in with a passkey, return the answer for the site.
        """
        private_key: ec.EllipticCurvePrivateKey = load_der_private_key(
            base64.b64decode(passkey.private_key),
            password=None,
        )
        client_data: bytes = self._generate_client_data(request)
        authenticator_data: bytes = self._generate_authenticator_data(
            rp_id=request.rp_id,
            flags=self.sign_flags,
        )
        signature: bytes = private_key.sign(
            authenticator_data + sha256(client_data).digest(),
            ec.ECDSA(SHA256()),
        )
        extension_results: dict[str, JsonValue] = {}
        if 'appid' in request.extension_names:
            extension_results['appid'] = False

        return self._generate_answer(
            passkey_id=passkey.passkey_id,
            response={
                'clientDataJSON': self.encode(client_data),
                'authenticatorData': self.encode(authenticator_data),
                'signature': self.encode(signature),
                'userHandle': passkey.user_id,
            },
            extension_results=extension_results,
        )
