import json
import subprocess
import sys
from datetime import datetime, timedelta, tzinfo
from pathlib import Path

import pytest
from loguru import logger

from antidetect.browser import ChromeSetup
from antidetect.history import ProfileHistory
from antidetect.proxy import ProxyParser
from antidetect.store import Store
from antidetect.structures import (
    BrowserKind,
    FingerprintPlatform,
    GeoInfo,
    HeadlessDisplay,
    HistoryChangeCode,
    HistoryEvent,
    Profile,
    ProxyCheck,
    StickyExit,
    utc_now,
)

BERLIN = GeoInfo(ip='198.51.100.4', country_code='DE', timezone='Europe/Berlin', city='Berlin')
MUNICH = GeoInfo(ip='198.51.100.5', country_code='DE', timezone='Europe/Berlin', city='Munich')
WARSAW = GeoInfo(ip='198.51.100.7', country_code='PL', timezone='Europe/Warsaw', city='Warsaw')
WRITER_CODE = """
import sys
from pathlib import Path

from antidetect.history import ProfileHistory
from antidetect.store import Store

history = ProfileHistory(Store(Path(sys.argv[1])))
print('ready', flush=True)
input()
for number in range(20):
    history.add_cookies(profile_id='shop', cookie_count=int(sys.argv[2]) + number)
"""


@pytest.fixture
def store(tmp_path: Path) -> Store:
    """Папка данных с одним профилем под Windows."""
    store = Store(tmp_path)
    store.load()
    store.save_profile(Profile(
        profile_id='shop',
        name='Shop DE',
        browser=BrowserKind.ABS,
        fingerprint_platform=FingerprintPlatform.WINDOWS,
        seed=7,
    ))

    return store


@pytest.fixture
def history(store: Store) -> ProfileHistory:
    """История этой папки."""
    return ProfileHistory(store)


@pytest.fixture
def history_path(store: Store) -> Path:
    """Файл истории профиля."""
    return store.profiles_path / 'shop' / 'history.jsonl'


def start(
    history: ProfileHistory,
    geo: GeoInfo | None = BERLIN,
    is_ok: bool = True,
    headless: bool = False,
    headless_display: HeadlessDisplay | None = None,
    extension_paths: tuple[str, ...] = (),
    started_at: datetime | None = None,
    **fields: object,
) -> datetime:
    """Запуск профиля без браузера за прокси с этим выходом, geo=None без прокси."""
    store = history.store
    profile = store.update_profile(profile_id='shop', changes=fields)
    plan = ChromeSetup(store.settings).generate_plan(
        profile=profile,
        user_data_dir=store.determine_browser_path(profile),
        proxy=ProxyParser().parse('socks5://bob:secret@203.0.113.7:1080') if geo else None,
        browser_proxy='socks5://127.0.0.1:1080' if geo else None,
        geo=geo,
        headless=headless,
        cdp=False,
        extension_paths=list(extension_paths),
    )._replace(headless_display=headless_display)
    started_at = started_at or utc_now()
    history.add_start(
        plan=plan,
        proxy_check=ProxyCheck(is_ok=is_ok, geo=geo) if geo else None,
        browser_version='159.0.8154.113-1',
        started_at=started_at,
    )

    return started_at


def list_oldest_first(history: ProfileHistory) -> list[HistoryEvent]:
    """События профиля в том порядке, в каком они шли."""
    return history.list_events('shop')[::-1]


def list_codes(history: ProfileHistory) -> list[list[HistoryChangeCode]]:
    """Перемены каждого события от старого к новому."""
    return [[change.code for change in event.changes] for event in list_oldest_first(history)]


def test_start_and_stop_make_one_event(history: ProfileHistory):
    """Запуск и закрытие браузера это одна запись, закрытие находит свой запуск."""
    first_at = start(history, started_at=utc_now() - timedelta(minutes=5))
    second_at = start(history)
    history.add_stop(profile_id='shop', started_at=second_at)
    newest, oldest = history.list_events('shop')
    assert (oldest.at, oldest.stopped_at) == (first_at, None)
    assert newest.at == second_at
    assert newest.stopped_at >= second_at


def test_time_on_coarse_clock(history: ProfileHistory, history_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Часы Windows до Python 3.13 идут шагом 15,6 мс: время, равное «сейчас», остаётся в файле."""
    now = utc_now()

    class StoppedClock(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return now

    monkeypatch.setattr('antidetect.structures.datetime', StoppedClock)
    start(history)
    history.add_exit(profile_id='shop', geo=GeoInfo(ip='198.51.100.7', country_code='PL', timezone='Europe/Warsaw'))
    history.add_reset('shop')
    lines = [json.loads(line) for line in history_path.read_text(encoding='utf-8').splitlines()]
    assert [line['event'] for line in lines] == ['started', 'exit_changed', 'reset']
    assert all('at' in line for line in lines)
    assert 'checked_at' in lines[1]['geo']


def test_last_open_is_read_from_end(history: ProfileHistory):
    """Строка таблицы берёт последний запуск из конца файла, перечитывает его после перемены, а без файла молчит."""
    assert history.find_last_open('shop') is None
    start(history, started_at=utc_now() - timedelta(minutes=5))
    history.tail_size = 64
    assert history.find_last_open('shop') is None
    history.tail_size = 16 * 1024
    second_at = start(history)
    assert history.find_last_open('shop').stopped_at is None
    history.add_stop(profile_id='shop', started_at=second_at)
    event = history.find_last_open('shop')
    assert event.at == second_at
    assert event.stopped_at >= second_at


def test_file_has_no_secrets(history: ProfileHistory, history_path: Path):
    """В файле нет логина и адреса прокси, адресов вкладок и заметок."""
    start(history, tabs=['https://bank.example/account'], notes='pin of the card')
    text = history_path.read_text(encoding='utf-8')
    for secret in ('bob', 'secret', '203.0.113.7', 'bank.example', 'pin of'):
        assert secret not in text


@pytest.mark.parametrize(('second', 'codes'), [
    ({'geo': BERLIN}, []),
    ({'geo': MUNICH}, []),
    ({'geo': WARSAW}, ['country']),
    ({'geo': None}, ['own_ip']),
    ({'geo': WARSAW, 'is_ok': False}, []),
    ({'seed': 8}, ['device']),
    ({'fingerprint_config': {'battery': '0.82,charging'}}, ['fingerprint']),
    ({'browser': BrowserKind.CHROME}, ['device', 'browser']),
    ({'notes': 'nothing for sites'}, []),
    ({'headless': True}, []),
    ({'geo': WARSAW, 'seed': 8}, ['country', 'device']),
    ({'extension_paths': ('/data/extensions/sample-wallet',)}, ['extensions']),
])
@pytest.mark.usefixtures('host_mac')
def test_change_since_last_start(history: ProfileHistory, second: dict[str, object], codes: list[str]):
    """
    Запись называет то, что сайты увидели другим, чем в прошлый раз, и молчит об остальном. На
    компьютере с Windows профиль под Windows показал бы сам этот компьютер.
    """
    start(history)
    start(history, **second)
    assert list_codes(history) == [[], codes]


def test_proxy_after_own_ip_is_told(history: ProfileHistory):
    """Сайты видели адрес компьютера, а теперь прокси: сам адрес в записи не хранится."""
    start(history, geo=None)
    start(history)
    assert history.list_events('shop')[0].changes[0].model_dump() == {'code': 'proxy', 'before': 'your own IP'}


def test_new_device_title_is_no_change(history: ProfileHistory, history_path: Path):
    """Новая версия приложения назвала то же устройство иначе: сайты видят прежнее."""
    start(history)
    title = history.list_events('shop')[0].device
    text = history_path.read_text(encoding='utf-8')
    history_path.write_text(text.replace(title, 'Windows · Another title'), encoding='utf-8')
    start(history)
    assert list_codes(history) == [[], []]


@pytest.mark.parametrize('is_first_headless', [True, False])
@pytest.mark.usefixtures('host_mac')
def test_other_way_of_start_of_mac_is_no_change(history: ProfileHistory, is_first_headless: bool):
    """Другой Мак держит один экран в окне и без окна: в записи перемены нет."""
    history.store.update_profile(profile_id='shop', changes={'fingerprint_platform': FingerprintPlatform.MACOS})
    for headless in (is_first_headless, not is_first_headless):
        start(history, headless=headless, claims_screen=is_first_headless)
    assert list_codes(history) == [[], []]


def test_chrome_without_window_is_told(history: ProfileHistory):
    """Chrome без окна показывает сайтам другой монитор: перемена названа, его размер в записи."""
    display = HeadlessDisplay(width=2560, height=1440, scale=1.0, menu_bar_height=0, taskbar_height=48)
    start(history, browser=BrowserKind.CHROME)
    start(history, headless=True, headless_display=display)
    start(history)
    assert list_codes(history) == [[], ['window'], ['window']]
    assert [event.screen_width for event in list_oldest_first(history)] == [None, 2560, None]


def test_extensions_are_told_by_folder(history: ProfileHistory):
    """В записи только имена папок расширений, их порядок сайтам не виден."""
    start(history, extension_paths=('/data/extensions/sample-wallet', '/data/extensions/old-helper'))
    start(history, extension_paths=('/data/extensions/old-helper', '/data/extensions/sample-wallet'))
    start(history)
    start(history, extension_paths=('/data/extensions/sample-wallet',))
    events = list_oldest_first(history)
    assert events[0].extension_names == ['old-helper', 'sample-wallet']
    assert [[change.before for change in event.changes] for event in events] == [
        [],
        [],
        ['old-helper, sample-wallet'],
        ['no extensions'],
    ]


@pytest.mark.parametrize(('saved_geo', 'expected'), [(BERLIN, True), (WARSAW, None), (None, None)])
def test_ip_that_changes_with_each_request(history: ProfileHistory, saved_geo: GeoInfo | None, expected: bool | None):
    """Проверка сказала, что IP меняется с каждым запросом: запись говорит это только о том же выходе."""
    start(history, sticky_exit=StickyExit(login_id='1', geo=saved_geo, ip_changes=True))
    assert history.list_events('shop')[0].ip_changes is expected


def test_rotating_exit_is_told_once(history: ProfileHistory):
    """IP меняется с каждым запросом: запуск уже сказал это, записей о каждом адресе нет."""
    start(history, sticky_exit=StickyExit(login_id='1', geo=BERLIN, ip_changes=True))
    history.add_exit(profile_id='shop', geo=WARSAW)
    assert len(history.list_events('shop')) == 1


def test_start_without_saved_exit(history: ProfileHistory):
    """Логин прокси сменили во время проверки, выход не сохранён: запись о запуске есть."""
    start(history, sticky_exit=None)
    assert history.list_events('shop')[0].geo == BERLIN


def test_imports_leave_events(history: ProfileHistory):
    """Импорт cookies и истории: число без имён сайтов, следующий запуск сравнивают с тем, что было до них."""
    start(history)
    history.add_cookies(profile_id='shop', cookie_count=211)
    history.add_visits(profile_id='shop', visit_count=4120)
    start(history, geo=WARSAW)
    visits, cookies = history.list_events('shop')[1:3]
    assert (cookies.event.value, cookies.cookie_count) == ('cookies_imported', 211)
    assert (visits.event.value, visits.visit_count) == ('visits_imported', 4120)
    assert list_codes(history) == [[], [], [], ['country']]


def test_dead_proxy_keeps_known_exit(history: ProfileHistory):
    """Мёртвый прокси страниц не открывает: следующий запуск сравнивают с последним живым выходом."""
    start(history)
    start(history, is_ok=False)
    start(history, geo=WARSAW)
    assert list_codes(history) == [[], [], ['country']]
    newest, dead, _ = history.list_events('shop')
    assert newest.changes[0].before == 'DE Berlin'
    assert dead.geo is None


def test_exit_of_running_browser(history: ProfileHistory):
    """Провайдер сменил IP на ходу: запись одна на каждый новый адрес, страну сравнивают с прошлой."""
    start(history)
    for geo in (BERLIN, MUNICH, MUNICH, WARSAW):
        history.add_exit(profile_id='shop', geo=geo)
    start(history, geo=WARSAW)
    assert [event.geo.city for event in list_oldest_first(history)] == ['Berlin', 'Munich', 'Warsaw', 'Warsaw']
    assert list_codes(history) == [[], [], ['country'], []]


def test_proxy_that_answers_later(history: ProfileHistory):
    """Прокси молчал при запуске и ожил с прежним IP: запись говорит, что увидели сайты."""
    start(history)
    start(history, is_ok=False)
    history.add_exit(profile_id='shop', geo=BERLIN)
    newest = history.list_events('shop')[0]
    assert (newest.event.value, newest.geo, newest.changes) == ('exit_changed', BERLIN, [])


def test_exit_before_first_start(history: ProfileHistory):
    """Браузер открыла старая версия, и начала истории нет: новый запуск сравнивают только по стране."""
    history.add_exit(profile_id='shop', geo=BERLIN)
    start(history, geo=WARSAW)
    assert list_codes(history) == [[], ['country']]


def test_reset_leaves_event(history: ProfileHistory):
    """После сброса история остаётся, и новый запуск сравнивают с тем, что было до него."""
    start(history)
    history.add_reset('shop')
    start(history, geo=WARSAW)
    assert [event.event.value for event in list_oldest_first(history)] == ['started', 'reset', 'started']
    assert list_codes(history) == [[], [], ['country']]


def test_old_events_go_but_last_start(history: ProfileHistory, history_path: Path):
    """Старше 90 дней уходит всё, кроме последнего запуска: после долгой паузы новый сравнивают с ним."""
    for _ in range(3):
        start(history)
    events = list_oldest_first(history)
    for event, days in zip(events, (200, 120, 100), strict=True):
        event.at = utc_now() - timedelta(days=days)
    history_path.write_text('\n'.join(event.model_dump_json() for event in events), encoding='utf-8')
    history.add_reset('shop')
    assert [event.event.value for event in list_oldest_first(history)] == ['started', 'reset']
    start(history, geo=WARSAW)
    assert [event.event.value for event in list_oldest_first(history)] == ['reset', 'started']
    assert list_codes(history)[-1] == ['country']


def test_limit_spares_changes(history: ProfileHistory):
    """Сверх предела первыми уходят другие IP той же страны, за ними запуски без перемен."""
    history.max_count = 6
    start(history)
    start(history, geo=WARSAW)
    history.add_cookies(profile_id='shop', cookie_count=3)
    history.add_visits(profile_id='shop', visit_count=8)
    for _ in range(3):
        history.add_exit(profile_id='shop', geo=WARSAW.model_copy(update={'ip': '198.51.100.8'}))
        history.add_exit(profile_id='shop', geo=WARSAW)
    assert [event.event.value for event in list_oldest_first(history)] == [
        'started',
        'started',
        'cookies_imported',
        'visits_imported',
        'exit_changed',
        'exit_changed',
    ]
    for _ in range(6):
        start(history, geo=WARSAW)
    events = list_oldest_first(history)
    assert [event.cookie_count for event in events] == [None, 3, None, None, None, None]
    assert [event.visit_count for event in events] == [None, None, 8, None, None, None]
    assert list_codes(history) == [['country'], [], [], [], [], []]


def test_limit_after_clock_is_set_back(history: ProfileHistory):
    """Часы компьютера перевели назад: сверх предела уходит начало файла, а не последние запуски."""
    history.max_count = 3
    now = utc_now()
    times = [start(history, started_at=now - timedelta(minutes=minutes)) for minutes in (0, 10, 20, 30)]
    assert [event.at for event in list_oldest_first(history)] == times[1:]


def test_deleted_profile_stays_deleted(history: ProfileHistory, history_path: Path):
    """Запись о закрытии браузера не возвращает папку удалённого профиля."""
    started_at = start(history)
    history.store.delete_profile('shop')
    history.add_stop(profile_id='shop', started_at=started_at)
    assert not history_path.parent.exists()


@pytest.mark.parametrize('line', [
    '{"event":"start',
    '{"event":"moved","at":"2026-12-22T10:00:00Z"}',
    '\x00\x00',
    '[]',
    '{"event":"reset"}',
    '{"event":"reset","at":"2026-12-22T10:00:00"}',
    '{"event":"started","at":"2026-12-22T10:00:00Z"}',
])
def test_broken_line_is_skipped(history: ProfileHistory, history_path: Path, line: str):
    """Битая строка, событие из новой версии и правка руками не мешают остальным."""
    start(history)
    history_path.write_text(f'{history_path.read_text(encoding="utf-8")}{line}\n', encoding='utf-8')
    started_at = start(history)
    history.add_stop(profile_id='shop', started_at=started_at)
    newest, _ = history.list_events('shop')
    assert newest.stopped_at


def test_broken_line_logs_no_ip(history: ProfileHistory, history_path: Path):
    """О битой строке лог называет поле, а IP из неё не пишет."""
    history_path.write_text('{"event":"reset","geo":{"ip":"198.51.100.7"}}\n', encoding='utf-8')
    lines = []
    logger.enable('antidetect')
    sink_id = logger.add(lines.append, format='{message} {extra}')
    events = history.list_events('shop')
    logger.remove(sink_id)
    logger.disable('antidetect')
    assert events == []
    assert 'country_code' in ''.join(lines)
    assert '198.51.100.7' not in ''.join(lines)


def test_extension_folder_is_not_utf8(history: ProfileHistory):
    """Папка расширения на Linux с именем не в UTF-8 не мешает запуску, в истории вместо таких байтов вопрос."""
    start(history, extension_paths=('/ext/caf\udce9',))
    [event] = history.list_events('shop')
    assert event.extension_names == ['caf?']


def test_city_with_line_separator(history: ProfileHistory):
    """U+2028 в названии города не рвёт строку файла."""
    start(history, geo=BERLIN.model_copy(update={'city': 'Ber\u2028lin'}))
    start(history)
    assert len(history.list_events('shop')) == 2


@pytest.mark.parametrize('error', [OSError(28, 'No space left on device'), ValueError('surrogates not allowed')])
def test_failed_write_stops_no_browser(history: ProfileHistory, monkeypatch: pytest.MonkeyPatch, error: Exception):
    """Диск полон или запись не получилась иначе: браузер работает дальше, а событие пропало."""

    def refuse(**_: object):
        raise error

    monkeypatch.setattr(Store, 'write_atomic', staticmethod(refuse))
    history.add_reset('shop')
    assert history.list_events('shop') == []


def test_two_processes_lose_nothing(history: ProfileHistory, tmp_path: Path):
    """Приложение и скрипт пишут об одном профиле разом: замок файла хранит записи обоих."""
    writers = [
        subprocess.Popen(
            [sys.executable, '-c', WRITER_CODE, str(tmp_path), first],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        for first in ('0', '100')
    ]
    for writer in writers:
        assert writer.stdout.readline() == 'ready\n'
    for writer in writers:
        writer.stdin.write('\n')
        writer.stdin.flush()
    for writer in writers:
        writer.communicate(timeout=60)
        assert writer.returncode == 0
    counts = sorted(event.cookie_count for event in history.list_events('shop'))
    assert counts == [*range(20), *range(100, 120)]
