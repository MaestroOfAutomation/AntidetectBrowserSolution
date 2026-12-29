import json
from pathlib import Path

import pytest

from antidetect.constants import TEMPLATE_PROFILE_FIELDS
from antidetect.extensions import ExtensionCatalog
from antidetect.logins import LoginBook
from antidetect.manager import ProfileManager
from antidetect.profile_list import ProfileImporter
from antidetect.profile_templates import ProfileTemplates
from antidetect.store import Store
from antidetect.structures import (
    BrowserKind,
    FingerprintPlatform,
    Profile,
    ProfileTemplate,
    SiteLogin,
    WebRtcPolicy,
)
from antidetect.two_factor import TwoFactorMaker
from tests.test_extensions import make_folder
from tests.test_store import add_proxy


@pytest.fixture
def templates(store: Store) -> ProfileTemplates:
    """Шаблоны пустого хранилища."""
    return ProfileTemplates(store)


def add_profile(store: Store, **fields) -> Profile:
    """Профиль, в котором настроено всё, что бывает у живого."""
    return store.save_profile(Profile(**{
        'name': 'Shop',
        'browser': BrowserKind.ABS,
        'fingerprint_platform': FingerprintPlatform.WINDOWS,
        'fingerprint_config': {'fonts': 'all'},
        'proxy_id': add_proxy(store, 'socks5://bob:secret@203.0.113.5:1080'),
        'sticky_session': True,
        'tags': ['shop', 'de'],
        'notes': 'ann / password',
        'start_urls': ['https://shop.example/'],
        'tabs': ['https://shop.example/account'],
        'timezone': 'Europe/Berlin',
        'language': 'de-DE',
        'geolocation': False,
        'webrtc': WebRtcPolicy.DISABLED,
        'window_width': 1300,
        'window_height': 800,
        'extension_names': [],
        'extensions': False,
        'lean': True,
        **fields,
    }))


def test_template_keeps_only_settings(store: Store, templates: ProfileTemplates):
    """В файл шаблона не попадают ни прокси с логином, ни заметки, ни вкладки, ни устройство."""
    profile = add_profile(store, start_urls=['https://shop.example/?lang=de&token=ab12cd'])
    login = SiteLogin(site='shop.example', two_factor=TwoFactorMaker().parse_key('JBSWY3DPEHPK3PXP'))
    LoginBook(store).save_login(login)
    LoginBook(store).mark_used(login_id=login.login_id, profile_id=profile.profile_id)
    templates.save(templates.generate_template(name='Germany', profile=profile))
    text = (store.data_path / 'templates.json').read_text(encoding='utf-8')
    secrets = ('secret', 'password', 'account', 'ab12cd', 'JBSWY3DPEHPK3PXP')
    for secret in (*secrets, profile.proxy_id, str(profile.seed), profile.sticky_key):
        assert secret not in text
    [template] = ProfileTemplates(Store(store.data_path)).list_templates()
    assert (template.name, template.tags, template.timezone) == ('Germany', ['shop', 'de'], 'Europe/Berlin')


@pytest.mark.parametrize(
    ('address', 'cleaned'),
    [
        ('https://shop.example/?token=ab12&lang=de', 'https://shop.example/?lang=de'),
        ('https://shop.example/?lang=de&PHPSESSID=ab12#top', 'https://shop.example/?lang=de#top'),
        ('https://shop.example/?sid=ab12#top', 'https://shop.example/#top'),
        ('https://shop.example/#access_token=ab12', 'https://shop.example/'),
        ('https://shop.example/#/login?api_key=ab12', 'https://shop.example/#/login'),
        ('https://bob:pass@shop.example:8443/a', 'https://shop.example:8443/a'),
        # Обычные адреса остаются буква в букву, похожие слова не мешают.
        ('https://shop.example/?q=token&author=ann&sort_key=1&keyword=a', None),
        ('https://shop.example/@bob?&', None),
    ],
)
def test_start_page_without_login(address: str, cleaned: str | None):
    """Ссылка для входа одного аккаунта не открывается во всех профилях шаблона."""
    profile = Profile(name='Shop', start_urls=[address])
    template = ProfileTemplates.generate_template(name='Germany', profile=profile)
    assert template.start_urls == [cleaned or address]


def test_profiles_get_own_devices(store: Store, templates: ProfileTemplates):
    """Профили из одного шаблона одинаково настроены, а устройство у каждого своё."""
    source = add_profile(store)
    template = templates.generate_template(name='Germany', profile=source)
    profiles = [
        store.save_profile(templates.generate_profile(template=template, name=f'Germany {number}'))
        for number in range(1, 6)
    ]
    kept = {'browser', 'fingerprint_platform', 'tags', 'start_urls', 'timezone', 'language', 'geolocation', 'webrtc',
            'window_width', 'window_height', 'extensions', 'extension_names', 'lean'}
    for profile in profiles:
        assert profile.model_dump(include=kept) == source.model_dump(include=kept)
        assert (profile.proxy_id, profile.notes, profile.tabs, profile.sticky_session) == (None, '', [], False)
        assert profile.fingerprint_config == {}
    assert len({profile.seed for profile in [source, *profiles]}) == 6


def test_same_name_replaces(store: Store, templates: ProfileTemplates):
    """Второй шаблон с тем же именем в любом регистре занимает место первого, удаление убирает его."""
    for tags in (['one'], ['two']):
        profile = Profile(name='Shop', tags=tags)
        templates.save(templates.generate_template(name='Shop' if tags == ['one'] else 'SHOP', profile=profile))
    [template] = templates.list_templates()
    assert (template.name, template.tags) == ('SHOP', ['two'])
    assert templates.find_template(' shop ') == template
    templates.delete('shop')
    assert templates.list_templates() == []


def test_deleted_extensions_left_out(store: Store, templates: ProfileTemplates):
    """Расширение, которого больше нет, не мешает создать профиль, остальные остаются."""
    make_folder(store.picked_extensions_path / 'wallet')
    template = templates.generate_template(
        name='Shop',
        profile=Profile(name='Shop', extension_names=['wallet', 'gone']),
    )
    assert templates.generate_profile(template=template, name='New').extension_names == ['wallet']
    only_gone = template.model_copy(update={'extension_names': ['gone']})
    profile = templates.generate_profile(template=only_gone, name='New')
    assert (profile.extensions, profile.extension_names) == (False, [])


def test_choice_with_shared_extensions(store: Store, templates: ProfileTemplates):
    """Профиль берёт общие расширения, кроме одного, и ещё своё: новый из шаблона загружает те же."""
    for name in ('wallet', 'shared', 'unwanted'):
        make_folder(store.picked_extensions_path / name)
    catalog = ExtensionCatalog(store)
    for name in ('shared', 'unwanted'):
        catalog.change_record(name=name, changes={'every_profile': True})
    source = Profile(
        name='Shop', extension_names=['wallet', 'gone'], extensions_left_out=['unwanted'],
    )
    template = templates.generate_template(name='Shop', profile=source)
    profile = templates.generate_profile(template=template, name='New')
    assert [folder.name for folder in store.list_loaded_folders(profile)] == ['wallet', 'shared']
    assert templates.count_extensions(template) == 2


def test_template_has_every_kept_field():
    """Новая настройка профиля, которую берёт копия, не теряется молча в шаблоне."""
    assert set(ProfileTemplate.model_fields) == TEMPLATE_PROFILE_FIELDS | {'name'}


def test_broken_file_set_aside(store: Store, templates: ProfileTemplates):
    """Испорченный файл шаблонов не мешает работе и не теряется под новым."""
    (store.data_path / 'templates.json').write_text('[{"name"', encoding='utf-8')
    assert templates.list_templates() == []
    templates.save(templates.generate_template(name='Shop', profile=Profile(name='Shop')))
    assert [template.name for template in templates.list_templates()] == ['Shop']
    [broken_path] = store.data_path.glob('templates.json.broken-*')
    assert broken_path.read_text(encoding='utf-8') == '[{"name"'


def test_newer_field_is_kept(store: Store, templates: ProfileTemplates):
    """Поле шаблона из новой версии приложения переживает запись старой."""
    path = store.data_path / 'templates.json'
    path.write_text(json.dumps([{'name': 'Shop', 'browser': 'abs', 'future': 7}]), encoding='utf-8')
    templates.save(templates.generate_template(name='Mail', profile=Profile(name='Mail')))
    assert [record.get('future') for record in json.loads(path.read_text(encoding='utf-8'))] == [7, None]


async def test_import_takes_template(tmp_path: Path):
    """Таблица берёт из шаблона всё, чего в ней нет: метки складываются, свои страницы и прокси важнее."""
    manager = ProfileManager(tmp_path)
    templates = ProfileTemplates(manager.store)
    template = templates.generate_template(name='Germany', profile=add_profile(manager.store))
    importer = ProfileImporter(manager)
    plan = importer.plan(importer.parser.parse_text(
        'name,proxy,tags,start pages\n'
        'One,203.0.113.9:80:ann:pw,"vip,shop",https://one.example/\n'
        'Two,,,\n',
    ))
    added = [profile async for group in importer.add(profiles=plan.profiles, template=template) for profile in group]
    one, two = (manager.store.get_profile(profile.profile_id) for profile in added)
    assert (one.tags, one.start_urls) == (['shop', 'de', 'vip'], ['https://one.example/'])
    assert manager.store.get_proxy(one.proxy_id).url == 'http://ann:pw@203.0.113.9:80'
    assert (two.tags, two.start_urls, two.proxy_id) == (['shop', 'de'], ['https://shop.example/'], None)
    for profile in (one, two):
        assert (profile.browser, profile.fingerprint_platform) == (BrowserKind.ABS, FingerprintPlatform.WINDOWS)
        assert (profile.language, profile.lean, profile.window_width, profile.geolocation) == ('de-DE', True, 1300, False)
    assert one.seed != two.seed
