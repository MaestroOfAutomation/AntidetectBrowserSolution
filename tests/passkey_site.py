"""Сайт для проверок: пасскеи по WebAuthn, логин, пароль и код 2FA он проверяет сам и приложения не знает."""
import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass, field
from typing import NamedTuple

from aiohttp import web
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat, load_der_public_key

UP, UV, BE, BS, AT, ED = 0x01, 0x04, 0x08, 0x10, 0x40, 0x80


class SiteError(ValueError):
    """Ответ браузера, который настоящий сайт не принял бы."""


def encode(content: bytes) -> str:
    """base64url без хвоста."""
    return base64.urlsafe_b64encode(content).rstrip(b'=').decode()


def decode(text: str) -> bytes:
    """base64url с хвостом или без него."""
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


def read_cbor(content: bytes, at: int = 0) -> tuple[object, int]:
    """Одно значение CBOR и место после него: только то, что бывает в WebAuthn."""
    kind, info = content[at] >> 5, content[at] & 0x1F
    at += 1
    if info >= 24:
        size = 1 << (info - 24)
        number, at = int.from_bytes(content[at:at + size], 'big'), at + size
    else:
        number = info
    if kind == 0:
        return number, at

    if kind == 1:
        return -1 - number, at

    if kind in (2, 3):
        piece = content[at:at + number]
        if len(piece) != number:
            raise SiteError('CBOR оборван')
        return (piece if kind == 2 else piece.decode()), at + number

    if kind == 4:
        items = []
        for _ in range(number):
            item, at = read_cbor(content, at)
            items.append(item)
        return items, at

    if kind == 5:
        pairs = {}
        for _ in range(number):
            name, at = read_cbor(content, at)
            pairs[name], at = read_cbor(content, at)
        return pairs, at

    if kind == 7 and number in (20, 21):
        return number == 21, at
    raise SiteError(f'Вид CBOR {kind}')


class AuthenticatorFacts(NamedTuple):
    """Что сайт видит в данных аутентификатора."""
    rp_hash: bytes
    flags: int
    count: int
    aaguid: str = ''
    credential_id: bytes = b''
    cose_key: dict | None = None


def read_authenticator(content: bytes) -> AuthenticatorFacts:
    """Разобрать authenticatorData, лишние байты в конце это ошибка."""
    rp_hash, flags, count = content[:32], content[32], int.from_bytes(content[33:37], 'big')
    at = 37
    aaguid, credential_id, cose_key = '', b'', None
    if flags & AT:
        aaguid = content[at:at + 16].hex()
        size = int.from_bytes(content[at + 16:at + 18], 'big')
        credential_id = content[at + 18:at + 18 + size]
        cose_key, at = read_cbor(content, at + 18 + size)
    if flags & ED:
        _, at = read_cbor(content, at)
    if at != len(content):
        raise SiteError('Лишние байты в authenticatorData')

    return AuthenticatorFacts(rp_hash, flags, count, aaguid, credential_id, cose_key)


@dataclass
class SiteKey:
    """Пасскей, который сайт запомнил."""
    user: str
    user_id: bytes
    public_key: bytes
    count: int
    flags: int
    aaguid: str
    attestation: str
    transports: list[str]


@dataclass
class PasskeySite:
    """Регистрация и вход по пасскею с проверками спецификации."""
    origin: str
    rp_id: str
    challenge: str = ''
    key_by_id: dict[str, SiteKey] = field(default_factory=dict)
    user_id_by_name: dict[str, bytes] = field(default_factory=dict)

    def start(self, user: str = '', **changes: object) -> dict:
        """Параметры для create() с именем или для get() без него."""
        self.challenge = encode(secrets.token_bytes(32))
        if not user:
            return {'challenge': self.challenge, 'rpId': self.rp_id, 'userVerification': 'required'} | changes

        user_id = self.user_id_by_name.setdefault(user, secrets.token_bytes(16))

        return {
            'rp': {'id': self.rp_id, 'name': 'Shop'},
            'user': {'id': encode(user_id), 'name': user, 'displayName': user.title()},
            'challenge': self.challenge,
            'pubKeyCredParams': [{'type': 'public-key', 'alg': -7}, {'type': 'public-key', 'alg': -257}],
            'authenticatorSelection': {'residentKey': 'required', 'userVerification': 'required'},
            'excludeCredentials': [
                {'type': 'public-key', 'id': key_id} for key_id, key in self.key_by_id.items() if key.user == user
            ],
            'extensions': {'credProps': True},
        } | changes

    def _check_client(self, content: bytes, kind: str):
        """Проверить clientDataJSON."""
        client = json.loads(content)
        wanted = {'type': kind, 'challenge': self.challenge, 'origin': self.origin, 'crossOrigin': False}
        for name, value in wanted.items():
            if client.get(name) != value:
                raise SiteError(f'clientDataJSON: {name} = {client.get(name)!r}, нужно {value!r}')

    def _check_authenticator(self, content: bytes) -> AuthenticatorFacts:
        """Проверить сайт, присутствие и подтверждение человека."""
        facts = read_authenticator(content)
        if facts.rp_hash != hashlib.sha256(self.rp_id.encode()).digest():
            raise SiteError('Ключ другого сайта')

        if not facts.flags & UP or not facts.flags & UV:
            raise SiteError('Человек не подтвердил вход')

        if facts.flags & BS and not facts.flags & BE:
            raise SiteError('BS без BE')

        return facts

    def register(self, user: str, credential: dict) -> SiteKey:
        """Принять новый пасскей."""
        response = credential['response']
        self._check_client(decode(response['clientDataJSON']), 'webauthn.create')
        attestation, end = read_cbor(decode(response['attestationObject']))
        if end != len(decode(response['attestationObject'])):
            raise SiteError('Лишние байты в attestationObject')

        if attestation['fmt'] == 'none' and attestation['attStmt']:
            raise SiteError('Аттестация none с подписью')
        facts = self._check_authenticator(attestation['authData'])
        if encode(facts.credential_id) != credential['id'] or credential['id'] in self.key_by_id:
            raise SiteError('Номер ключа не тот или уже есть')
        cose = facts.cose_key
        if (cose[1], cose[3], cose[-1]) != (2, -7, 1):
            raise SiteError('Ключ не ES256')
        numbers = ec.EllipticCurvePublicNumbers(
            int.from_bytes(cose[-2], 'big'), int.from_bytes(cose[-3], 'big'), ec.SECP256R1(),
        )
        public_key = numbers.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
        if 'publicKey' in response and decode(response['publicKey']) != public_key:
            raise SiteError('publicKey не тот, что в authenticatorData')
        key = SiteKey(
            user=user, user_id=self.user_id_by_name[user], public_key=public_key, count=facts.count,
            flags=facts.flags, aaguid=facts.aaguid, attestation=attestation['fmt'],
            transports=response.get('transports', []),
        )
        self.key_by_id[credential['id']] = key
        self.challenge = ''

        return key

    def login(self, credential: dict) -> str:
        """Проверить вход и вернуть имя аккаунта."""
        key = self.key_by_id.get(credential['id'])
        if not key:
            raise SiteError('Такого пасскея на сайте нет')
        response = credential['response']
        client = decode(response['clientDataJSON'])
        self._check_client(client, 'webauthn.get')
        content = decode(response['authenticatorData'])
        facts = self._check_authenticator(content)
        if (facts.flags & BE) != (key.flags & BE):
            raise SiteError('BE изменился')

        if response.get('userHandle') and decode(response['userHandle']) != key.user_id:
            raise SiteError('Чужой userHandle')
        try:
            load_der_public_key(key.public_key).verify(
                decode(response['signature']), content + hashlib.sha256(client).digest(), ec.ECDSA(SHA256()),
            )

        except InvalidSignature:
            raise SiteError('Подпись не сходится') from None
        if (facts.count or key.count) and facts.count <= key.count:
            raise SiteError('Счётчик подписей не вырос')
        key.count = facts.count
        self.challenge = ''

        return key.user


PAGE = """<!doctype html><title>Shop</title>
<form onsubmit="return false"><input id=email name=email autocomplete="username webauthn" placeholder=Email>
<button id=create type=button>Create a passkey</button><button id=enter type=button>Sign in with a passkey</button></form>
<pre id=answer></pre><script>
const ask = async (path, body) => (await fetch(path, {method: 'POST', body: JSON.stringify(body)})).json();
const show = (text) => { document.querySelector('#answer').textContent = JSON.stringify(text); };
window.passkey = async (action, options) => {
  const started = performance.now();
  try {
    const credential = action === 'create'
      ? await navigator.credentials.create({publicKey: PublicKeyCredential.parseCreationOptionsFromJSON(options)})
      : await navigator.credentials.get({publicKey: PublicKeyCredential.parseRequestOptionsFromJSON(options)});
    return {credential: credential.toJSON(), took_ms: performance.now() - started};
  } catch (error) { return {error: `${error.name}: ${error.message}`, took_ms: performance.now() - started}; }
};
const run = async (action) => {
  show('wait');
  const user = document.querySelector('#email').value;
  const answer = await passkey(action, await ask('/start', {user: action === 'create' ? user : ''}));
  show(answer.error ? answer : await ask('/' + action, {user, credential: answer.credential}));
};
document.querySelector('#create').onclick = () => run('create');
document.querySelector('#enter').onclick = () => run('get');
</script>"""


FORM = """<!doctype html><title>Sign in to Shop</title><h1>{title}</h1>
<form method=post action=/login>{fields}<button>Continue</button></form>"""
STEPS = (
    ('Who are you?', '<input name=user autocomplete=username aria-label=Email>'),
    ('Password', '<input name=password type=password autocomplete=current-password aria-label=Password>'),
    ('Code', '<input name=otp inputmode=numeric autocomplete=one-time-code maxlength=6 aria-label=Code>'),
)


def make_code(secret: str, at_s: float) -> str:
    """Код 2FA, посчитанный без приложения."""
    key = base64.b32decode(secret + '=' * (-len(secret) % 8))
    digest = hmac.digest(key, int(at_s // 30).to_bytes(8, 'big'), 'sha1')
    offset = digest[-1] & 0x0F
    number = int.from_bytes(digest[offset:offset + 4], 'big') & 0x7FFFFFFF

    return f'{number % 1_000_000:06}'


@dataclass
class SiteAccount:
    """Аккаунт сайта: логин, пароль и ключ 2FA."""
    user: str
    password: str
    secret: str


class SiteServer:
    """Тот же сайт по сети, для живых проверок."""

    def __init__(self, port: int, host: str = 'localhost', account: SiteAccount | None = None):
        self.port = port
        self.site = PasskeySite(origin=f'http://{host}:{port}', rp_id=host)
        self.account = account
        self.step = 0
        self.refused: list[str] = []
        self.app = web.Application()
        self.app.router.add_get('/', self.show_page)
        self.app.router.add_get('/login', self.show_form)
        self.app.router.add_post('/login', self.take_form)
        for path in ('start', 'create', 'get'):
            self.app.router.add_post(f'/{path}', getattr(self, path))

    async def show_page(self, _: web.Request) -> web.Response:
        return web.Response(text=PAGE, content_type='text/html')

    async def show_form(self, _: web.Request) -> web.Response:
        title, fields = STEPS[self.step]

        return web.Response(text=FORM.format(title=title, fields=fields), content_type='text/html')

    async def take_form(self, request: web.Request) -> web.Response:
        """Один шаг входа, как у больших сайтов: логин, пароль и код на разных страницах."""
        fields = await request.post()
        codes = {make_code(self.account.secret, time.time() - shift_s) for shift_s in (0, 30)}
        is_right = (
            fields.get('user') == self.account.user,
            fields.get('password') == self.account.password,
            fields.get('otp') in codes,
        )[self.step]
        if not is_right:
            self.refused.append(STEPS[self.step][0])
            return await self.show_form(request)

        self.step += 1
        if self.step < len(STEPS):
            return await self.show_form(request)

        self.step = 0

        return web.Response(text=f'<!doctype html><title>Shop</title><h1>Welcome, {self.account.user}</h1>', content_type='text/html')

    async def start(self, request: web.Request) -> web.Response:
        body = json.loads(await request.text())

        return web.json_response(self.site.start(body['user'], **body.get('changes', {})))

    async def create(self, request: web.Request) -> web.Response:
        body = json.loads(await request.text())
        try:
            key = self.site.register(body['user'], body['credential'])

        except SiteError as error:
            return web.json_response({'refused': str(error)})

        return web.json_response({
            'created': key.user, 'aaguid': key.aaguid, 'flags': key.flags, 'attestation': key.attestation,
            'transports': key.transports,
        })

    async def get(self, request: web.Request) -> web.Response:
        body = json.loads(await request.text())
        try:
            return web.json_response({'signed_in': self.site.login(body['credential'])})

        except SiteError as error:
            return web.json_response({'refused': str(error)})
