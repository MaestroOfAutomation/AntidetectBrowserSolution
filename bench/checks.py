"""Turn the probe page report and request headers into named pass/fail checks."""

import re
from typing import Any, NamedTuple

PLATFORM_BY_UA_TOKEN: dict[str, str] = {
    'Windows': 'Windows',
    'Macintosh': 'macOS',
    'Android': 'Android',
    'CrOS': 'Chrome OS',
    'Linux': 'Linux',
}

NAVIGATOR_PLATFORM_BY_UA_PLATFORM: dict[str, tuple[str, ...]] = {
    'Windows': ('Win32',),
    'macOS': ('MacIntel',),
    'Linux': ('Linux x86_64', 'Linux aarch64', 'Linux armv81'),
    'Chrome OS': ('Linux x86_64',),
}

# The first Chrome release that ships each feature.
FEATURE_MIN_MAJOR: dict[str, int] = {
    'promiseTry': 128,
    'float16Array': 135,
    'regexpEscape': 136,
}

# The major from which every Google Chrome has the field trials UniversalOptOutSettings and
# FencedFramesDeprecation: navigator.globalPrivacyControl appears, window.fence disappears.
TRIALS_MAJOR = 157

# Firefox has no navigator.userAgentData, window.chrome or Sec-CH-UA headers.
CHROMIUM_ONLY_CHECK_IDS: frozenset[str] = frozenset({
    'ua_major_eq_brands',
    'ua_major_eq_full_version_list',
    'ua_platform_eq_ua_data',
    'window_chrome_present',
    'worker_ua_data_platform_eq_main',
    'header_sec_ch_ua_eq_brands',
    'header_platform_eq_ua_data',
})

WORKER_FIELDS: tuple[str, ...] = (
    'ua',
    'platform',
    'languages',
    'hardwareConcurrency',
    'deviceMemory',
    'timezone',
)

# console.table of 200 rows takes 0.03 ms without a CDP client and 10 ms with Runtime.enable.
CDP_TABLE_MAX_MS = 2.0


class Check(NamedTuple):
    """One coherence check of the probe page."""
    id: str
    passed: bool
    actual: Any
    expected: Any = None


def parse_ua_major(ua: str) -> int | None:
    match = re.search(r'(?:Headless)?Chrome/(\d+)', ua or '')
    return int(match.group(1)) if match else None


def parse_ua_platform(ua: str) -> str | None:
    for token, platform in PLATFORM_BY_UA_TOKEN.items():
        if token in (ua or ''):
            return platform

    return None


def parse_sec_ch_ua(header: str | None) -> list[tuple[str, str]]:
    """Parse '"Chromium";v="158", "Not-A.Brand";v="24"' into brand, version pairs."""
    return re.findall(r'"([^"]*)"\s*;\s*v\s*=\s*"([^"]*)"', header or '')


def extract_brand_major(brands: list[dict] | None) -> int | None:
    for brand in brands or []:
        if brand['brand'] in ('Google Chrome', 'Chromium', 'Microsoft Edge'):
            return int(str(brand['version']).split('.')[0])

    return None


def find_request(requests: list[dict], path_suffix: str) -> dict | None:
    for request in requests:
        if request['path'].split('?')[0].endswith(path_suffix):
            return request

    return None


def check_identity(main: dict, checks: list[Check]):
    ua_major: int | None = parse_ua_major(main['ua'])
    ua_platform: str | None = parse_ua_platform(main['ua'])
    ua_data: dict = main.get('uaData') or {}
    brand_major: int | None = extract_brand_major(ua_data.get('brands'))
    high: dict = main.get('uaHigh') or {}
    full_major: int | None = extract_brand_major(high.get('fullVersionList'))

    checks.append(Check('webdriver_false', main['webdriver'] is False, main['webdriver'], False))
    checks.append(Check('ua_not_headless', 'Headless' not in main['ua'], main['ua']))
    checks.append(Check('ua_major_eq_brands', ua_major == brand_major, brand_major, ua_major))
    checks.append(Check('ua_major_eq_full_version_list', ua_major == full_major, full_major, ua_major))
    checks.append(Check('ua_platform_eq_ua_data', ua_platform == ua_data.get('platform'), ua_data.get('platform'), ua_platform))
    allowed: tuple[str, ...] = NAVIGATOR_PLATFORM_BY_UA_PLATFORM.get(ua_platform or '', ())
    checks.append(Check('navigator_platform_eq_ua', main['platform'] in allowed, main['platform'], allowed))
    for feature, min_major in FEATURE_MIN_MAJOR.items():
        if not main['features'][feature] or ua_major is None:
            continue

        checks.append(Check(f'engine_has_{feature}_so_ua_ge_{min_major}', ua_major >= min_major, ua_major, f'>= {min_major}'))
    checks.append(Check('navigator_getters_native', not main['nonNativeGetters'], main['nonNativeGetters'], []))
    checks.append(Check('navigator_no_own_props', not main['ownNavigatorProps'], main['ownNavigatorProps'], []))
    checks.append(Check('language_eq_languages0', main['language'] == (main['languages'] or [None])[0], main['languages'], main['language']))


def check_cdp_leaks(check_id: str, leaks: dict[str, float], checks: list[Check]):
    """Add the check that no CDP client reads the objects a page logs."""
    counts: list[float] = [count for name, count in leaks.items() if name != 'tableMs']
    is_absent: bool = not any(counts) and leaks['tableMs'] < CDP_TABLE_MAX_MS
    checks.append(Check(check_id, is_absent, leaks, f'0 and tableMs < {CDP_TABLE_MAX_MS}'))


def check_window(window: dict, checks: list[Check]):
    screen: dict = window['screen']
    check_cdp_leaks(check_id='cdp_runtime_leak_absent', leaks=window['cdpLeaks'], checks=checks)
    checks.append(Check('no_known_automation_globals', not window['knownLeaks'], window['knownLeaks'], []))
    checks.append(Check('no_extra_globals', not window['extraGlobals'], window['extraGlobals'], []))
    checks.append(Check('plugins_present', window['plugins'] > 0, window['plugins'], '> 0'))
    checks.append(Check('window_chrome_present', bool(window['chrome']), window['chrome']))
    notification: dict = window['notification'] or {}
    consistent: bool = not (notification.get('permission') == 'denied' and notification.get('query') == 'prompt')
    checks.append(Check('notification_permission_consistent', consistent, notification))
    viewport_is_screen: bool = screen['innerWidth'] == screen['width'] and screen['innerHeight'] == screen['height']
    checks.append(Check('viewport_differs_from_screen', not viewport_is_screen, screen))
    checks.append(Check('outer_le_screen', screen['outerWidth'] <= screen['width'], screen))
    checks.append(Check('inner_le_outer', screen['innerWidth'] <= screen['outerWidth'] and screen['innerHeight'] <= screen['outerHeight'], screen))


def check_surface(main: dict, surface: dict[str, bool], checks: list[Check]):
    """Add the checks of the interfaces that Google Chrome has and an own build of Chromium has not."""
    ua_data: dict = main.get('uaData') or {}
    brands: list[str] = [brand['brand'] for brand in ua_data.get('brands') or []]
    ua_major: int | None = parse_ua_major(main['ua'])
    if 'Google Chrome' not in brands or ua_major is None:
        return

    has_trials: bool = ua_major >= TRIALS_MAJOR
    expected_by_name: dict[str, bool] = {
        'fence': not has_trials,
        'globalPrivacyControl': has_trials,
        'hrefTranslate': True,
    }
    for name, expected in expected_by_name.items():
        checks.append(Check(f'{name}_as_in_google_chrome', surface[name] is expected, surface[name], expected))


def check_worker(main: dict, worker: dict, checks: list[Check]):
    if 'error' in worker:
        checks.append(Check('worker_starts', False, worker['error']))
        return

    checks.append(Check('worker_starts', True, None))
    check_cdp_leaks(check_id='worker_cdp_runtime_leak_absent', leaks=worker['cdpLeaks'], checks=checks)
    for field_name in WORKER_FIELDS:
        checks.append(Check(f'worker_{field_name}_eq_main', worker.get(field_name) == main.get(field_name), worker.get(field_name), main.get(field_name)))
    worker_platform: str | None = (worker.get('uaData') or {}).get('platform')
    main_platform: str | None = (main.get('uaData') or {}).get('platform')
    checks.append(Check('worker_ua_data_platform_eq_main', worker_platform == main_platform, worker_platform, main_platform))
    worker_gl: dict = worker.get('webgl') or {}
    main_gl: dict = main.get('webgl') or {}
    checks.append(Check('worker_webgl_renderer_eq_main', worker_gl.get('unmaskedRenderer') == main_gl.get('unmaskedRenderer'), worker_gl.get('unmaskedRenderer'), main_gl.get('unmaskedRenderer')))
    checks.append(Check('worker_webdriver_not_true', worker.get('webdriver') is not True, worker.get('webdriver'), 'not true'))
    checks.append(Check('worker_getters_native', not worker.get('nonNativeGetters'), worker.get('nonNativeGetters'), []))


def check_headers(main: dict, requests: list[dict], checks: list[Check]):
    page: dict | None = find_request(requests, 'probe.html')
    if not page:
        checks.append(Check('page_request_seen', False, None))
        return

    headers: dict[str, str] = page['headers']
    ua_data: dict = main.get('uaData') or {}
    checks.append(Check('header_ua_eq_navigator', headers.get('user-agent') == main['ua'], headers.get('user-agent'), main['ua']))
    header_brands: list[tuple[str, str]] = parse_sec_ch_ua(headers.get('sec-ch-ua'))
    js_brands: list[tuple[str, str]] = [(b['brand'], str(b['version'])) for b in ua_data.get('brands') or []]
    checks.append(Check('header_sec_ch_ua_eq_brands', sorted(header_brands) == sorted(js_brands), header_brands, js_brands))
    header_platform: str = (headers.get('sec-ch-ua-platform') or '').strip('"')
    checks.append(Check('header_platform_eq_ua_data', header_platform == ua_data.get('platform'), header_platform, ua_data.get('platform')))
    first_language: str = (headers.get('accept-language') or '').split(',')[0].split(';')[0]
    checks.append(Check('header_accept_language_eq_navigator', first_language == main['language'], headers.get('accept-language'), main['language']))
    hinted: list[dict] = [request for request in requests if 'sec-ch-ua-full-version-list' in request['headers']]
    if not hinted:
        return

    full_version_list: list[tuple[str, str]] = parse_sec_ch_ua(hinted[0]['headers']['sec-ch-ua-full-version-list'])
    js_full: list[tuple[str, str]] = [(b['brand'], b['version']) for b in (main.get('uaHigh') or {}).get('fullVersionList') or []]
    if full_version_list or js_full:
        checks.append(Check('header_full_version_list_eq_js', sorted(full_version_list) == sorted(js_full), full_version_list, js_full))


def evaluate_probe(report: dict, requests: list[dict]) -> list[Check]:
    """Return every check for one probe run."""
    checks: list[Check] = []
    main: dict | None = report.get('main')
    if not main:
        return [Check('probe_ran', False, report.get('errors'))]

    check_identity(main=main, checks=checks)
    check_window(window=report['window'], checks=checks)
    check_surface(main=main, surface=report['window']['surface'], checks=checks)
    check_worker(main=main, worker=report['worker'], checks=checks)
    check_headers(main=main, requests=requests, checks=checks)
    if 'Firefox/' in main['ua']:
        return [check for check in checks if check.id not in CHROMIUM_ONLY_CHECK_IDS]

    return checks
