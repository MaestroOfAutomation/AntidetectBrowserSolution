from pathlib import Path

import pytest

from antidetect.gui.profiles import ProfilesPage
from antidetect.gui.state import GuiState
from antidetect.gui.table_page import TablePage
from antidetect.manager import ProfileManager
from antidetect.structures import GeoInfo, Profile, ProxyCheck


@pytest.fixture
def page(tmp_path: Path) -> TablePage:
    """Таблица без страницы."""
    return TablePage(state=GuiState(ProfileManager(tmp_path)), row_key='profile_id', noun='profiles')


@pytest.mark.parametrize(
    ('search', 'text', 'is_found'),
    [
        ('Ads DE', 'Ads 01 DE Berlin', True),
        ('Ads DE', 'Shop BR ads the code of the shop', False),
        ('shop', 'client_shop-2', True),
        ('100.17', 'socks5://user@198.51.100.17:1080', True),
        (':1080', 'socks5://user@198.51.100.17:1080', True),
        ('магаз', 'Мой магазин', True),
        ('(1', 'Shop (1)', True),
        ('', 'Shop', True),
    ],
)
def test_search_matches_word_starts(page: TablePage, search: str, text: str, is_found: bool):
    """Слово поиска ищется с начала слова: «de» внутри «code» из заметки не должно запускать чужой профиль."""
    page.search = search
    assert page.is_text_found(text) is is_found


@pytest.mark.parametrize(
    ('search', 'reason'),
    [
        ('Shop DE', None),
        ('berlin', None),
        ('dec', 'Note: …28 Dec'),
        ('shop customer', 'Proxy: socks5://customer@203.0.113.7:1080'),
        ('office', None),
    ],
)
def test_hidden_match_is_explained(tmp_path: Path, search: str, reason: str | None):
    """Слово нашлось только в заметке или логине прокси, которых в строке нет: строка говорит, где оно. Название прокси в ней есть."""
    state = GuiState(ProfileManager(tmp_path))
    store = state.manager.store
    proxy = store.parser.parse('socks5://customer:secret@203.0.113.7:1080')
    entry = store.add_proxies(proxies=[proxy], tags=[])[0]
    geo = GeoInfo(ip='203.0.113.7', country_code='DE', city='Berlin', timezone='Europe/Berlin')
    store.save_proxy_check(proxy_id=entry.proxy_id, check=ProxyCheck(is_ok=True, geo=geo))
    store.update_proxy(proxy_id=entry.proxy_id, changes={'label': 'office line'})
    profile = store.save_profile(Profile(name='Shop', notes='Warm up until 28 Dec', proxy_id=entry.proxy_id))
    page = ProfilesPage(state=state, open_proxies=lambda: None, connect_script=lambda profile_id: None, open_run=print, open_logins=print)
    page.search = search
    assert page._is_shown(profile)
    assert page._generate_row(profile).get('match') == reason
