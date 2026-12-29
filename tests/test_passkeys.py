"""Пасскеи хранилища против сайта, который проверяет ответы по WebAuthn сам."""
import json

import pytest

from antidetect.passkeys import PasskeyMaker, PasskeyRequestError
from antidetect.structures import PasskeyAction, PasskeyRequest
from tests.passkey_site import PasskeySite, SiteError

ORIGIN = 'https://accounts.shop.example'
MAKER = PasskeyMaker()


@pytest.fixture
def site() -> PasskeySite:
    """Сайт, который входит на поддомене с ключом основного домена."""
    return PasskeySite(origin=ORIGIN, rp_id='shop.example')


def ask(options: dict, origin: str = ORIGIN, is_same_origin: bool = True) -> PasskeyRequest:
    """Просьба страницы, как её передаёт Chrome."""
    is_new = 'user' in options
    caller = {'origin': origin, 'sameOriginWithAncestors': is_same_origin}
    details = options | {'extensions': options.get('extensions', {}) | {'remoteDesktopClientOverride': caller}}

    return MAKER.parse_request(
        action=PasskeyAction.CREATE if is_new else PasskeyAction.GET,
        request_id=7,
        details=json.dumps(details),
    )


def test_site_accepts_passkey(site: PasskeySite):
    """Сайт принимает новый пасскей и вход с ним, второй вход со счётчиком ноль тоже."""
    created = MAKER.create(ask(site.start('ann@mail.example')))
    key = site.register('ann@mail.example', json.loads(created.answer))
    assert (key.aaguid, key.attestation, key.count) == ('0' * 32, 'none', 0)
    for _ in range(2):
        answer = MAKER.sign(request=ask(site.start()), passkey=created.passkey)
        assert site.login(json.loads(answer)) == 'ann@mail.example'


def test_passkey_from_file_signs(site: PasskeySite):
    """Пасскей, прошедший через файл, подписывает так же."""
    created = MAKER.create(ask(site.start('ann')))
    site.register('ann', json.loads(created.answer))
    moved = type(created.passkey).model_validate_json(created.passkey.model_dump_json())
    assert site.login(json.loads(MAKER.sign(request=ask(site.start()), passkey=moved))) == 'ann'


def test_site_refuses_answer_of_other_page(site: PasskeySite):
    """Подпись привязана к странице: чужой адрес, чужой запрос и рамка чужого сайта сайту не подходят."""
    created = MAKER.create(ask(site.start('ann')))
    site.register('ann', json.loads(created.answer))
    old = MAKER.sign(request=ask(site.start()), passkey=created.passkey)
    options = site.start()
    for answer in (
        old,
        MAKER.sign(request=ask(options, origin='https://evil.example'), passkey=created.passkey),
        MAKER.sign(request=ask(options, is_same_origin=False), passkey=created.passkey),
        MAKER.sign(request=ask(options | {'rpId': 'evil.example'}), passkey=created.passkey),
    ):
        with pytest.raises(SiteError):
            site.login(json.loads(answer))


@pytest.mark.parametrize(('algorithms', 'is_supported'), [([-7, -257], True), ([], True), ([-257], False), ([-8, -7], True)])
def test_only_es256(site: PasskeySite, algorithms: list[int], is_supported: bool):
    """Пустой список по спецификации значит ES256 и RS256."""
    request = ask(site.start('ann') | {'pubKeyCredParams': [{'type': 'public-key', 'alg': number} for number in algorithms]})
    assert MAKER.is_supported(request) is is_supported


def test_extensions_get_honest_answers(site: PasskeySite):
    """На credProps и prf ответ честный, лишних ответов нет, старый appid не ломает ни создание, ни вход."""
    options = site.start('ann', extensions={'credProps': True, 'prf': {}, 'appidExclude': 'https://shop.example/u2f'})
    created = MAKER.create(ask(options))
    site.register('ann', json.loads(created.answer))
    assert json.loads(created.answer)['clientExtensionResults'] == {'credProps': {'rk': True}, 'prf': {'enabled': False}}
    answer = json.loads(MAKER.sign(ask(site.start(extensions={'appid': 'https://shop.example/u2f'})), created.passkey))
    assert answer['clientExtensionResults'] == {'appid': False}
    assert site.login(answer) == 'ann'


def test_request_of_security_key(site: PasskeySite):
    """Сайт просит именно отдельный ключ: это видно, и хранилище его не изображает."""
    options = site.start('ann', authenticatorSelection={'authenticatorAttachment': 'cross-platform'})
    assert ask(options).needs_other_device
    assert not ask(site.start('ann')).needs_other_device


@pytest.mark.parametrize('details', ['', '[]', '{}', '{"extensions": {}}', '{"challenge": 5, "rpId": "x"}'])
def test_strange_request_is_an_error_of_its_own(details: str):
    """Непонятная просьба не роняет приложение и не попадает в журнал целиком."""
    with pytest.raises(PasskeyRequestError):
        MAKER.parse_request(action=PasskeyAction.GET, request_id=1, details=details)
