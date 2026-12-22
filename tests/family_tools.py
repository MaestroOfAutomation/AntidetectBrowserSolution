from pathlib import Path

from antidetect.manager import ProfileManager
from antidetect.proxy_family import ProxyFamilies
from antidetect.structures import FamilyKind, Profile, ProfileStatus, ProxyEntry
from tests.provider_proxy import ProviderProxy

TEMPLATE = '{user}-s-{session}'


def make_families(data_path: Path) -> ProxyFamilies:
    """Прокси со своими профилями в папке теста, паузы между повторами короткие."""
    manager = ProfileManager(data_path)
    manager.rotate_interval_s = 0.01
    manager.rotate_wait_s = 0.1
    manager.exit_renewal.pause_s = 0.05
    families = ProxyFamilies(manager)
    families.pause_s = 0.05

    return families


def add_parent(families: ProxyFamilies, line: str, template: str | None = None) -> ProxyEntry:
    """Сохраняет вставленную строку как общий прокси."""
    store = families.store
    entry = store.add_pasted(pasted=[store.parser.parse_line(line)], tags=[])[0]

    return store.update_proxy(proxy_id=entry.proxy_id, changes={'sticky_template': template})


async def make_parent(families: ProxyFamilies, provider: ProviderProxy, kind: FamilyKind) -> ProxyEntry:
    """Общий прокси нужного вида на прокси из теста."""
    if kind is FamilyKind.PORTS:
        ports = await provider.start_ports(8)
        return add_parent(families, f'127.0.0.1:{ports.start}-{ports.stop - 1}:bob:secret')

    line = f'http://bob:secret@127.0.0.1:{provider.port}'
    if kind is FamilyKind.ROTATION:
        provider.is_modem = True
        return add_parent(families, f'{line} {provider.rotate_url}')

    return add_parent(families, line, template=TEMPLATE if kind is FamilyKind.SESSION else None)


def add_children(families: ProxyFamilies, entry: ProxyEntry, count: int) -> list[Profile]:
    """Профили, которым раздали один прокси."""
    first = len(families.store.profile_by_id) + 1
    profiles = [
        families.store.save_profile(Profile(name=f'Shop {index}'))
        for index in range(first, first + count)
    ]
    families.assign(
        proxy_by_profile={profile.profile_id: entry.proxy_id for profile in profiles},
        keep_one_ip=True,
    )

    return [families.store.get_profile(profile.profile_id) for profile in profiles]


def list_ips(families: ProxyFamilies, entry: ProxyEntry) -> list[str | None]:
    """Адреса профилей прокси по порядку."""
    return [child.ip for child in families.list_children(entry.proxy_id)]


def set_status(families: ProxyFamilies, profile: Profile, status: ProfileStatus = ProfileStatus.RUNNING):
    """Делает вид, что браузер профиля открыт."""
    families.manager.determine_state(profile.profile_id).status = status
