import sys
from collections.abc import Callable
from functools import partial
from pathlib import Path

import pytest
from nicegui.testing.user_simulation import user_simulation

from antidetect.constants import HOST_DEVICE
from antidetect.device import DeviceCatalog
from antidetect.gui.editor import ProfileEditor
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.state import GuiState
from antidetect.library import LibraryLaunch
from antidetect.manager import ProfileManager
from antidetect.profile_writer import ProfileWriter
from antidetect.proxy import ProxyParser
from antidetect.store import Store
from antidetect.structures import BrowserKind, FingerprintPlatform, Profile, ProfileFields
from tests.conftest import needs_windows, show_editor
from tests.test_cli import run_cli

# Числа потоков у ПК, которые заменяют компьютер с RTX 4060.
OFFERED_CORES = {12, 16, 20, 24, 32}


@pytest.fixture
def manager(tmp_path: Path, host_pc: Callable) -> ProfileManager:
    """Менеджер с пустым хранилищем на ПК с RTX 4060 и 16 потоками."""
    return ProfileManager(tmp_path)


@pytest.fixture
def store(manager: ProfileManager) -> Store:
    """Пустое хранилище на том же ПК."""
    return manager.store


@pytest.fixture
def writer(store: Store) -> ProfileWriter:
    """Запись профилей для API и библиотеки."""
    return ProfileWriter(store)


def add_proxy(store: Store, address: str = '203.0.113.10:1080') -> str:
    """Сохранённый прокси."""
    [entry] = store.add_proxies([ProxyParser().parse(address)], tags=[])

    return entry.proxy_id


def add_profiles(store: Store, count: int, **fields: object) -> list[Profile]:
    """Новые профили abs один за другим."""
    return [
        store.save_profile(Profile(name=store.generate_name('Shop'), browser=BrowserKind.ABS, **fields))
        for _ in range(count)
    ]


def read_cores(store: Store, profiles: list[Profile]) -> list[int]:
    """Потоки процессора, которые видит сайт."""
    return [int(store.catalog.determine_traits(profile).hardware[1]) for profile in profiles]


def draw_name(seed: int) -> str | None:
    """Компьютер, который даёт номер отпечатка."""
    return DeviceCatalog().find_drawn_pc(Profile(name='', seed=seed))


def find_other_seed(seed: int) -> int:
    """Номер отпечатка с другим компьютером."""
    return next(other for other in range(seed + 1, seed + 500) if draw_name(other) != draw_name(seed))


def test_profiles_on_other_exits_show_other_pcs(store: Store):
    """На разных прокси потоки могут повторяться, а ПК берётся тот, что показывают реже."""
    profiles = [
        add_profiles(store, count=1, proxy_id=add_proxy(store, f'203.0.113.{index}:1080'))[0]
        for index in range(1, 12)
    ]
    cores = read_cores(store, profiles)
    names = {preset.name for preset in store.catalog.list_other_pcs() if preset.hardware_concurrency <= 16}
    assert max(cores) == 16
    assert {profile.device for profile in profiles} == names


def test_threads_repeat_evenly_on_one_exit(store: Store):
    """Когда числа потоков на одном прокси кончаются, они идут по второму кругу поровну."""
    profiles = add_profiles(store, count=10, proxy_id=add_proxy(store))
    assert sorted(read_cores(store, profiles)) == sorted([*OFFERED_CORES, *OFFERED_CORES])


def test_own_address_takes_other_cores_first(store: Store):
    """Без прокси 16 потоков уже показывает обычный Chrome, первым идёт ПК, у которого потоков не больше."""
    cores = read_cores(store, add_profiles(store, count=5))
    assert cores[0] == 12
    assert set(cores[:4]) == OFFERED_CORES - {16}


def test_proxy_takes_each_number_of_cores_once(store: Store):
    """На своём прокси этот ПК не считается: пять профилей дают пять чисел потоков, сначала не больше настоящего."""
    cores = read_cores(store, add_profiles(store, count=5, proxy_id=add_proxy(store)))
    assert set(cores[:2]) == {12, 16}
    assert set(cores) == OFFERED_CORES


def test_free_threads_go_before_free_pc(store: Store):
    """Единственный ПК с 32 потоками уже показывают на другом прокси, а пятый профиль на своём берёт его же."""
    store.save_profile(Profile(
        name='Big',
        browser=BrowserKind.ABS,
        device='windows-rtx-4090-i9-13900k',
        proxy_id=add_proxy(store, '198.51.100.7:1080'),
    ))
    profiles = add_profiles(store, count=5, proxy_id=add_proxy(store))
    assert set(read_cores(store, profiles)) == OFFERED_CORES


def test_common_pcs_come_more_often(store: Store):
    """Среди равных ПК чаще выпадает тот, что чаще встречается в жизни."""
    draft = Profile(name='Shop', browser=BrowserKind.ABS)
    names = [draw_name(store.catalog.draw_seed(profile=draft, others=[])) for _ in range(600)]
    assert {preset.hardware_concurrency for preset in store.catalog.list_other_pcs() if preset.name in names} == {12}
    assert names.count('windows-rtx-3050-i5-11400f') > names.count('windows-rtx-3060-ti-i5-12400f')


def test_pc_is_kept(tmp_path: Path, store: Store, host_pc: Callable):
    """Компьютер записан в профиле: новая видеокарта и новый запуск приложения его не меняют."""
    [profile] = add_profiles(store, count=1)
    assert profile.device
    host_pc(card_id='1F82', card_name='NVIDIA GeForce GTX 1650')
    reopened = Store(tmp_path)
    reopened.load()
    assert reopened.get_profile(profile.profile_id).device == profile.device
    assert reopened.update_profile(profile_id=profile.profile_id, changes={'notes': 'x'}).device == profile.device


def test_older_profile_shows_this_pc(store: Store):
    """Профиль, который сохранён без устройства, остаётся этим ПК после любой правки."""
    older = store.save_profile(Profile(name='Old', browser=BrowserKind.ABS, device=None))
    changed = store.update_profile(profile_id=older.profile_id, changes={'notes': 'x'})
    assert changed.device is None
    assert store.catalog.determine_traits(changed).hardware == store.catalog.determine_host_hardware()


@pytest.mark.parametrize(('vendor', 'card_id'), [('NVIDIA', '9999'), ('AMD', '743F')])
def test_card_without_other_pcs_shows_itself(store: Store, host_pc: Callable, vendor: str, card_id: str):
    """С незнакомой картой и с картой, которой не на что смениться, новый профиль показывает этот ПК."""
    host_pc(vendor=vendor, card_id=card_id)
    [profile] = add_profiles(store, count=1)
    assert profile.device is None
    assert store.catalog.list_hardware(FingerprintPlatform.WINDOWS) == set()


def test_other_system_gets_no_pc(store: Store):
    """Профиль Linux на Windows берёт своё устройство из номера, как раньше."""
    [profile] = add_profiles(store, count=1, fingerprint_platform=FingerprintPlatform.LINUX)
    assert profile.device is None


def test_mac_draws_nothing_into_device(tmp_path: Path, host_mac: Callable):
    """На Маке новый профиль хранит номер, а не имя устройства, для любой системы."""
    assert sys.platform == 'darwin'
    store = Store(tmp_path)
    for platform in (None, *FingerprintPlatform):
        [profile] = add_profiles(store, count=1, fingerprint_platform=platform)
        assert profile.device is None
        assert store.catalog.find_drawn_pc(profile) is None
        assert store.renew_fingerprint(profile_id=profile.profile_id, seed=5).device is None


def test_copy_and_new_fingerprint_show_other_pcs(store: Store):
    """Копия и новый отпечаток дают другой ПК, даже когда заняты все, а прежний возвращается."""
    profiles = add_profiles(store, count=17)
    clone = store.clone_profile(profiles[0].profile_id)
    assert clone.device not in (None, profiles[0].device)
    for profile in profiles:
        renewed = store.renew_fingerprint(profile_id=profile.profile_id, seed=store.draw_seed(profile))
        assert renewed.device not in (None, profile.device)
        assert renewed.device == draw_name(renewed.seed)


@pytest.mark.parametrize('has_proxy', [False, True])
def test_new_fingerprint_moves_to_other_cores(store: Store, has_proxy: bool):
    """На том же адресе новый отпечаток берёт другое число потоков, даже когда все числа заняты поровну."""
    profiles = add_profiles(store, count=5, proxy_id=add_proxy(store) if has_proxy else None)
    older = store.save_profile(Profile(name='Old', browser=BrowserKind.ABS, device=None))
    for profile in (*profiles, older):
        renewed = store.renew_fingerprint(profile_id=profile.profile_id, seed=store.draw_seed(profile))
        assert read_cores(store, [renewed]) != read_cores(store, [profile])


def test_single_pc_comes_again(store: Store, monkeypatch: pytest.MonkeyPatch):
    """Когда заменить этот ПК может только один, новый отпечаток даёт его же, а не зависает."""
    single = store.catalog.list_other_pcs()[:1]
    monkeypatch.setattr(DeviceCatalog, 'list_other_pcs', lambda _: single)
    [profile] = add_profiles(store, count=1)
    assert store.renew_fingerprint(profile_id=profile.profile_id, seed=store.draw_seed(profile)).device == single[0].name


def test_one_seed_gives_one_pc(tmp_path: Path, writer: ProfileWriter):
    """Один номер на одном ПК даёт один компьютер в скрипте, в сохранённом профиле и через API."""
    launches = [LibraryLaunch(seed=1234), LibraryLaunch(seed=1234, os='windows'), LibraryLaunch(profile='a', seed=1234, data_path=tmp_path / 'a')]
    devices = {launch.resolve_target().profile.device for launch in launches}
    devices.add(writer.create_profile(name='shop', fields=ProfileFields(seed=1234)).device)
    assert devices == {draw_name(1234)}
    for launch in launches:
        launch.cleanup()


@pytest.mark.parametrize('device', [HOST_DEVICE, 'windows-gtx-1650'])
def test_given_device_wins(tmp_path: Path, writer: ProfileWriter, device: str):
    """Указанное устройство и 'host' сильнее номера."""
    throwaway = LibraryLaunch(browser='abs', device=device, seed=7)
    saved = LibraryLaunch(profile='a', browser='abs', device=device, data_path=tmp_path / 'a')
    assert throwaway.resolve_target().profile.device == device
    assert saved.resolve_target().profile.device == device
    assert writer.create_profile(name='shop', fields=ProfileFields(device=device, seed=7)).device == device
    throwaway.cleanup()


def test_new_seed_moves_drawn_pc(tmp_path: Path, writer: ProfileWriter):
    """Новый номер меняет компьютер, который дал прежний, а выбранный человеком не трогает."""
    other_seed = find_other_seed(7)
    drawn = writer.create_profile(name='drawn', fields=ProfileFields(seed=7))
    chosen = writer.create_profile(name='chosen', fields=ProfileFields(seed=7, device=draw_name(other_seed)))
    assert writer.change_profile(profile=drawn, fields=ProfileFields(seed=other_seed)).device == draw_name(other_seed)
    assert writer.change_profile(profile=chosen, fields=ProfileFields(seed=9)).device == draw_name(other_seed)
    data_path = tmp_path / 'library'
    LibraryLaunch(profile='a', seed=7, data_path=data_path).resolve_target()
    assert LibraryLaunch(profile='a', data_path=data_path).resolve_target().profile.device == draw_name(7)
    moved = LibraryLaunch(profile='a', seed=other_seed, data_path=data_path).resolve_target()
    assert moved.profile.device == draw_name(other_seed)
    LibraryLaunch(profile='b', seed=7, device=HOST_DEVICE, data_path=data_path).resolve_target()
    kept = LibraryLaunch(profile='b', seed=other_seed, data_path=data_path).resolve_target()
    assert kept.profile.device == HOST_DEVICE


def test_null_device_is_automatic(writer: ProfileWriter):
    """null в API возвращает компьютер, который даёт номер, а у старого профиля ничего не меняет."""
    chosen = writer.create_profile(name='shop', fields=ProfileFields(device='windows-gtx-1650', seed=7))
    older = writer.store.save_profile(Profile(name='Old', browser=BrowserKind.ABS, device=None))
    assert writer.change_profile(profile=chosen, fields=ProfileFields(device=None)).device == draw_name(7)
    assert writer.change_profile(profile=older, fields=ProfileFields(device=None)).device is None


@pytest.mark.parametrize('way', ['cli', 'library'])
def test_given_proxy_counts_for_new_profile(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, host_pc: Callable, way: str):
    """Прокси из той же команды уже известен, когда выбирается компьютер."""
    drafts = []

    def draw_seed(_: DeviceCatalog, profile: Profile, others: list[Profile]) -> int:
        drafts.append(profile)

        return 7

    monkeypatch.setattr(DeviceCatalog, 'draw_seed', draw_seed)
    address = 'socks5://203.0.113.10:1080'
    if way == 'cli':
        run_cli(monkeypatch, tmp_path, 'create', 'Shop', '--browser', 'abs', '--proxy', address)
    else:
        LibraryLaunch(profile='Shop', browser='abs', proxy=address, data_path=tmp_path).resolve_target()
    saved = Store(tmp_path)
    saved.load()
    [profile] = saved.list_profiles()
    assert profile.proxy_id
    assert (profile.proxy_id, profile.device) == (drafts[0].proxy_id, draw_name(7))


def test_hardware_list_matches_shown_pcs(store: Store):
    """Список железа для «Same device» тот же, что показывают профили с этими ПК."""
    shown = {
        store.catalog.determine_traits(Profile(name='', browser=BrowserKind.ABS, device=preset.name)).hardware
        for preset in store.catalog.list_other_pcs()
    }
    assert store.catalog.list_hardware(FingerprintPlatform.WINDOWS) == shown


def test_alike_offers_free_pcs(manager: ProfileManager, abs_state: Callable):
    """Профили «This PC» похожи друг на друга, и каждому находится свободный компьютер."""
    abs_state(has_abs=True)
    store = manager.store
    older = [
        store.save_profile(Profile(name=name, browser=BrowserKind.ABS, device=device))
        for name, device in (('A', None), ('B', HOST_DEVICE))
    ]
    finder = manager.checker.alike
    assert {alike.free_count for alike in finder.find_all().values()} == {17}
    for profile in older:
        store.renew_fingerprint(profile_id=profile.profile_id, seed=finder.find_seed(profile))
    assert finder.find_all() == {}


def test_alike_finds_last_free_pc(manager: ProfileManager):
    """«New devices…» даёт ПК, которого не показывает никто, даже когда его потоки на этом адресе заняты."""
    store = manager.store
    names = [preset.name for preset in store.catalog.list_other_pcs()]
    free = 'windows-rtx-3060'
    for name in names:
        if name != free:
            store.save_profile(Profile(name=name, browser=BrowserKind.ABS, device=name))
    older = store.save_profile(Profile(name='Old', browser=BrowserKind.ABS, device=None))
    assert draw_name(manager.checker.alike.find_seed(older)) == free
    store.save_profile(Profile(name=free, browser=BrowserKind.ABS, device=free))
    assert manager.checker.alike.find_seed(older) is None


@needs_windows
async def test_draft_follows_its_exit(manager: ProfileManager):
    """Новый профиль открывается с другим ПК, на прокси берёт свободный там, а выбор человека остаётся."""
    store = manager.store
    proxy_id = add_proxy(store)
    add_profiles(store, count=4, proxy_id=proxy_id)
    taken = set(read_cores(store, store.list_profiles()))
    state = GuiState(manager)
    editor = ProfileEditor(state=state, starter=ProfileStarter(state), on_created=lambda profile_id: None)
    async with user_simulation(partial(show_editor, editor, None)) as user:
        await user.open('/')
        form = editor.form
        form.browser = BrowserKind.ABS
        editor._refresh()
        first = (form.seed, form.device)
        assert form.device == draw_name(form.seed)
        form.proxy_id = proxy_id
        editor._refresh()
        assert form.device == draw_name(form.seed)
        assert not set(read_cores(store, [editor._generate_form_profile()])) & taken
        form.proxy_id = None
        editor._refresh()
        assert (form.seed, form.device) == first
        editor._renew_fingerprint()
        assert form.device not in ('', first[1])
        select = editor.mapper.device_fields.device_select
        assert HOST_DEVICE in select.options
        select.set_value(HOST_DEVICE)
        editor._refresh()
        form.proxy_id = proxy_id
        editor._refresh()
        assert form.device == HOST_DEVICE
        with user:
            await editor._create(is_started=False)
    assert store.list_profiles()[-1].device == HOST_DEVICE


@needs_windows
async def test_typed_seed_moves_drawn_pc(manager: ProfileManager):
    """Номер, вписанный в окне, меняет компьютер прежнего номера, а выбранный остаётся."""
    store = manager.store
    other_seed = find_other_seed(7)
    profile = store.save_profile(Profile(name='Shop', browser=BrowserKind.ABS, seed=7))
    assert profile.device == draw_name(7)
    state = GuiState(manager)
    editor = ProfileEditor(state=state, starter=ProfileStarter(state), on_created=lambda profile_id: None)
    async with user_simulation(partial(show_editor, editor, profile.profile_id)) as user:
        await user.open('/')
        editor.form.seed = other_seed
        editor.mapper.device_fields.refresh()
        assert editor.form.device == draw_name(other_seed)
        editor.form.device = 'windows-gtx-1650'
        editor.mapper.device_fields.refresh()
        editor.form.seed = 7
        editor.mapper.device_fields.refresh()
        assert editor.form.device == 'windows-gtx-1650'
