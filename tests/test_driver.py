import json
import os
import re
import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path

import patchright._impl._transport as transport
import pytest
from patchright._impl._browser_context import BrowserContext as ContextImpl
from patchright._impl._driver import compute_driver_executable
from patchright._impl._page import Page as PageImpl

from antidetect.constants import DRIVER_PATCHED_MARKER, DRIVER_USED_FILE
from antidetect.driver import BUNDLE, PATCHES, BrowserContextRoute, DriverPatcher
from tests.conftest import run_program

INSTALLED_BUNDLE: Path = Path(compute_driver_executable()[1]).parent / BUNDLE


@pytest.fixture
def bundle_text() -> str:
    return INSTALLED_BUNDLE.read_text(encoding='utf-8')


@pytest.fixture
def original_patchright(monkeypatch: pytest.MonkeyPatch):
    """Возвращает драйвер и inject route patchright на место после теста."""
    monkeypatch.setattr(DriverPatcher, 'is_refused', False)
    monkeypatch.setattr(transport, 'compute_driver_executable', transport.compute_driver_executable)
    monkeypatch.setattr(ContextImpl, 'install_inject_route', ContextImpl.install_inject_route)
    monkeypatch.setattr(PageImpl, 'install_inject_route', PageImpl.install_inject_route)


def test_installed_driver_takes_every_patch(bundle_text: str):
    """Канарейка: каждая правка находит свой текст в драйвере установленного patchright столько раз, сколько ждёт."""
    patched = DriverPatcher.patch_bundle(bundle_text)
    assert patched is not None
    for patch in PATCHES:
        assert patched.count(patch.old) == 0
        assert patched.count(patch.new) >= patch.count


def cut_driver(bundle_text: str, start: str, end: str) -> str:
    """Кусок драйвера после правок, от первой строки функции до следующей за ней."""
    patched = DriverPatcher.patch_bundle(bundle_text)
    start_index = patched.index(start)

    return patched[start_index:patched.index(end, start_index)]


def run_node(script: str) -> dict | list | str:
    """То, что скрипт напечатал в node драйвера."""
    node, _ = compute_driver_executable()

    return json.loads(subprocess.run([node, '--eval', script], capture_output=True, check=True, timeout=30).stdout)


def grant_permissions(bundle_text: str, names: list[str]) -> list[list]:
    """Команды, которые драйвер после правки шлёт Chrome на grant_permissions, или текст его ошибки."""
    return run_node(f"""
        const commands = [];
        const context = {{
          _browser: {{ _session: {{ send: async (...command) => commands.push(command) }} }},
          {cut_driver(bundle_text, 'async doGrantPermissions(origin, permissions) {', 'async doClearPermissions()')}
        }};
        context.doGrantPermissions('https://example.com', {json.dumps(names)})
          .then(() => console.log(JSON.stringify(commands)), error => console.log(JSON.stringify(error.message)));
    """)


HINTS_ENV = [{'name': 'ANTIDETECT_CLIENT_HINTS', 'value': '{"model": "", "architecture": "arm"}'}]


@pytest.mark.parametrize(('options', 'expected'), [
    ({'userAgent': 'Chrome', 'env': [{'name': 'PATH', 'value': '/bin'}, *HINTS_ENV]}, {'model': '', 'architecture': 'arm'}),
    ({'env': [{'name': 'PATH', 'value': '/bin'}]}, None),
    ({}, None),
])
def test_driver_sends_given_hints(bundle_text: str, options: dict, expected: dict | None):
    """Chrome с чужим User-Agent получает подсказки настоящего, без него драйвер их, как и раньше, не трогает."""
    script = cut_driver(bundle_text, 'function calculateUserAgentMetadata(options) {', '\n}\n')
    metadata = run_node(f'{script}\n}}\nconsole.log(JSON.stringify(calculateUserAgentMetadata({json.dumps(options)}) ?? null));')
    assert metadata == expected


@pytest.mark.parametrize(('options', 'user_agent', 'has_hints'), [
    ({}, 'Chrome', True),
    ({'userAgent': 'Own'}, 'Own', False),
])
def test_new_context_gets_hints(bundle_text: str, options: dict, user_agent: str, has_hints: bool):
    """context.browser.new_context() показывает тот же браузер, что и контекст профиля, свой user_agent скрипта важнее."""
    created = run_node(f"""
        class CRBrowserContext {{
          constructor(browser, contextId, options) {{ this.options = options; }}
          async initialize() {{}}
        }}
        const browser = {{
          _defaultContext: {{ _options: {{ userAgent: 'Chrome', env: {json.dumps(HINTS_ENV)}, noViewport: true }} }},
          _contexts: new Map(),
          _session: {{ send: async () => ({{ browserContextId: '1' }}) }},
          {cut_driver(bundle_text, 'async doCreateNewContext(options) {', 'contexts() {')}
        }};
        browser.doCreateNewContext({json.dumps(options)}).then(context => console.log(JSON.stringify(context.options)));
    """)
    assert created == {'userAgent': user_agent, **({'env': HINTS_ENV} if has_hints else {})}


@pytest.mark.parametrize(('env', 'behaviors'), [
    ([{'name': 'PATH', 'value': '/bin'}], ['allowAndName']),
    (None, ['allowAndName']),
    ([{'name': 'ANTIDETECT_NATIVE_DOWNLOADS', 'value': '1'}], []),
])
def test_browser_saves_files_itself(bundle_text: str, env: list[dict] | None, behaviors: list[str]):
    """С меткой драйвер не забирает файлы сайтов в свою папку, без неё page.expect_download() работает как раньше."""
    sent = run_node(f"""
        const assert = value => {{ if (!value) throw new Error('assert'); }};
        const sent = [];
        class Context {{ async initialize() {{}} }}
        class CRContext extends Context {{
          {cut_driver(bundle_text, 'async initialize() {', '_crPages() {')}
        }}
        const context = Object.assign(new CRContext(), {{
          _options: {{ acceptDownloads: 'accept', ...{json.dumps({'env': env} if env else {})} }},
          _browser: {{
            _crPages: new Map(),
            options: {{ name: 'chromium', downloadsPath: '/tmp/x' }},
            _session: {{ send: async (method, params) => sent.push(params.behavior) }},
          }},
        }});
        context.initialize().then(() => console.log(JSON.stringify(sent)));
    """)
    assert sent == behaviors


@pytest.mark.parametrize(('switches', 'opened'), [(['--no-startup-window'], 1), ([], 0)])
def test_driver_opens_first_tab(bundle_text: str, switches: list[str], opened: int):
    """Chrome с --no-startup-window запускается без вкладок: первую открывает драйвер, у остальных она своя."""
    count = run_node(f"""
        let opened = 0;
        const helper = {{ waitForEvent: () => ({{ promise: Promise.resolve() }}) }};
        const _BrowserContext = {{ Events: {{}} }};
        const context = {{
          _browser: {{ options: {{ originalLaunchOptions: {{ args: {json.dumps(switches)} }} }} }},
          possiblyUninitializedPages: () => [],
          doCreateNewPage: async () => {{ opened += 1; }},
          {cut_driver(bundle_text, 'async loadDefaultContextAsIs(progress2) {', 'async loadDefaultContext(')}
        }};
        context.loadDefaultContextAsIs({{ race: promise => promise }}).then(() => console.log(opened));
    """)
    assert count == opened


@pytest.mark.parametrize(('system', 'answer', 'started'), [
    ('darwin', '1\n', ['/usr/bin/arch', '-arm64', '-x86_64', '/Chrome', '--no-first-run']),
    ('darwin', '0\n', ['/Chrome', '--no-first-run']),
    ('darwin', '', ['/Chrome', '--no-first-run']),
    ('linux', None, ['/Chrome', '--no-first-run']),
])
def test_chrome_native_on_rosetta(bundle_text: str, system: str, answer: str | None, started: list[str]):
    """Дети драйвера идут через Rosetta: Chrome запускается для ARM. Intel-Мак про sysctl.proc_translated не знает и печатает пустоту."""
    command = run_node(f"""
        const childProcess = {{
          spawnSync: (command, args) => ({{ stdout: args[1] === 'sysctl.proc_translated' ? {json.dumps(answer)} : '1' }}),
          spawn: (command, args) => {{ console.log(JSON.stringify([command, ...args])); }}
        }};
        Object.defineProperty(process, 'platform', {{ value: {json.dumps(system)} }});
        {cut_driver(bundle_text, 'async function launchProcess(options) {', 'const cleanup = async () => {')}
        }}
        launchProcess({{ log() {{}}, command: '/Chrome', args: ['--no-first-run'] }});
    """)
    assert command == started


@pytest.mark.parametrize(('kind', 'url', 'has_hints', 'commands'), [
    ('service_worker', 'https://example.com/worker.js', True, ['Emulation.setUserAgentOverride', 'Runtime.runIfWaitingForDebugger']),
    ('shared_worker', 'https://example.com/worker.js', True, ['Emulation.setUserAgentOverride', 'Runtime.runIfWaitingForDebugger']),
    ('service_worker', 'https://example.com/worker.js', False, ['detach']),
    ('service_worker', 'chrome-extension://abcdefghijklmnopabcdefghijklmnop/worker.js', True, ['driver']),
    ('service_worker', 'chrome-extension://nkeimhogjdpnpccoofpliimaahmaaome/worker.js', True, ['detach']),
])
def test_workers_of_sites_get_hints(bundle_text: str, kind: str, url: str, has_hints: bool, commands: list[str]):
    """Воркеры сайтов живут вне страниц и получают подсказки отдельно. Воркер своего расширения драйвер ведёт сам, служебные расширения Chrome ему не нужны."""
    found = run_node(f"""
        const commands = [];
        const session = {{ detach: async () => commands.push('detach'), _sendMayFail: name => commands.push(name) }};
        const assert = () => {{}};
        const calculateUserAgentMetadata = () => ({'{}' if has_hints else 'undefined'});
        class CRServiceWorker {{ constructor() {{ commands.push('driver'); }} }}
        class CRBrowserContext {{ static CREvents = {{}}; }}
        const browser = {{
          _session: {{ createChildSession: () => session }},
          _contexts: new Map(), _crPages: new Map(), _serviceWorkers: new Map(),
          _defaultContext: {{ _options: {{ userAgent: 'Chrome' }}, emit() {{}} }},
          {cut_driver(bundle_text, '_onAttachedToTarget({ targetInfo', '_onDetachedFromTarget(payload) {')}
        }};
        browser._onAttachedToTarget({{ targetInfo: {{ type: {json.dumps(kind)}, url: {json.dumps(url)}, targetId: '1' }} }});
        console.log(JSON.stringify(commands));
        process.exit();
    """)
    assert found == commands


def test_grant_leaves_other_permissions(bundle_text: str):
    """Своя команда драйвера запретила бы странице всё, чего нет в списке, поэтому разрешения идут по одному."""
    assert grant_permissions(bundle_text, ['geolocation', 'midi-sysex']) == [
        ['Browser.setPermission', {'origin': 'https://example.com', 'permission': permission, 'setting': 'granted'}]
        for permission in ({'name': 'geolocation'}, {'name': 'midi', 'sysex': True})
    ]


def test_grant_knows_every_permission(bundle_text: str):
    """У каждого разрешения, которое знает драйвер, есть имя для Browser.setPermission."""
    start = bundle_text.index('const webPermissionToProtocol')
    names = re.findall(r'\["([a-z-]+)", ', bundle_text[start:bundle_text.index(']);', start)])
    commands = grant_permissions(bundle_text, names)
    assert len(names) > 10
    assert len(commands) >= len(names)
    assert all(parameters['permission']['name'] for _, parameters in commands)


@pytest.mark.parametrize(('names', 'expected'), [
    ([], [['Browser.grantPermissions', {'origin': 'https://example.com', 'permissions': []}]]),
    (['no-such'], 'Unknown permission: no-such'),
])
def test_grant_of_nothing_and_of_unknown(bundle_text: str, names: list[str], expected: list | str):
    """Пустой список по-прежнему запрещает всё, незнакомое имя даёт прежнюю ошибку."""
    assert grant_permissions(bundle_text, names) == expected


def test_route_leaves_cache_on(bundle_text: str):
    """Без кэша Chrome шлёт с каждым запросом страницы «Pragma: no-cache»: перехват кэш не трогает."""
    methods = cut_driver(bundle_text, 'async setRequestInterception(value2) {', 'async setExtraHTTPHeaders(')
    commands = run_node(f"""
        const commands = [];
        const session = {{ send: async (...command) => commands.push(command) }};
        const network = {{
          _page: {{ needsRequestInterception: () => true, browserContext: {{ _harRecorders: new Set([1]) }} }},
          _forEachSession: async callback => callback({{ session }}),
          {methods.replace('async _update', ', async _update').strip()}
        }};
        network.setRequestInterception(true).then(() => console.log(JSON.stringify(commands)));
    """)
    assert [command for command in commands if command[0] == 'Network.setCacheDisabled'] == [
        ['Network.setCacheDisabled', {'cacheDisabled': False}],
    ] * 2
    assert 'Fetch.enable' in [method for method, _ in commands]


def test_route_lets_site_icon_go(bundle_text: str):
    """Без запроса favicon.ico сайт видит, что запросы перехватывают."""
    method = cut_driver(bundle_text, 'requestStarted(request2, route2) {', 'requestReceivedResponse(response2) {')
    called = run_node(f"""
        const called = [];
        const manager = {{ _inflightRequestStarted: () => {{}}, {method} }};
        const route = new Proxy({{}}, {{ get: (_, name) => async () => called.push(name) }});
        manager.requestStarted({{ frame: () => null, _isFavicon: true }}, route);
        console.log(JSON.stringify(called));
    """)
    assert called == ['continue']


@pytest.mark.parametrize(('number', 'prefix', 'expected'), [
    # Страница вернулась из кеша «назад/вперёд»: у её элементов номера прошлого раза, драйвер их больше не берёт.
    ('f1e4', 'f4', 'f4e8'),
    ('e4', 'f1', 'f1e8'),
    ('f1e4', '', 'e8'),
    # Та же страница: номер остаётся, модель ссылается на него из прошлого снимка.
    ('f4e4', 'f4', 'f4e4'),
    ('e4', '', 'e4'),
])
def test_restored_page_gets_new_numbers(bundle_text: str, number: str, prefix: str, expected: str):
    """Номер элемента живёт до следующей загрузки страницы."""
    function = cut_driver(bundle_text, 'function computeAriaRef(', 'function toAriaNode(')
    node = run_node(f"""
        const node = {{ role: 'link', name: 'Lamp', element: {{ _ariaRef: {{ role: 'link', name: 'Lamp', ref: '{number}' }} }} }};
        eval('let lastRef = 7; const ariaNodeElement = (node) => node.element; {function} computeAriaRef(node, {{ refs: "all", refPrefix: "{prefix}" }})');
        console.log(JSON.stringify(node));
    """)
    assert node['ref'] == node['element']['_ariaRef']['ref'] == expected


def test_frames_of_restored_page_come_back(bundle_text: str):
    """О рамках страницы из кеша Chrome не сообщает, а рамку чужого сайта называет до страницы, и драйвер её теряет."""
    method = cut_driver(bundle_text, 'async _attachRestoredFrames() {', '_onFrameRequestedNavigation(payload) {')
    answer = run_node(f"""
        const urls = new Map([['page', 'https://shop.example/']]);
        const manager = {{
          frame: (id) => urls.has(id) ? {{ _id: id, url: () => urls.get(id) }} : undefined,
          frameAttached: (id, parentId) => urls.set(id, '') && attached.push([id, parentId]),
        }};
        const attached = [];
        const make = (tree) => ({{
          _client: {{ _sendMayFail: async () => ({{ frameTree: tree }}) }},
          _handleFrameTree: ({{ frame, childFrames = [] }}, frames) => {{
            urls.set(frame.id, frame.url);
            frames.push({{ _id: frame.id }});
            childFrames.forEach((child) => session._handleFrameTree(child, frames));
          }},
        }});
        const near = {{ frame: {{ id: 'near', url: 'https://shop.example/near' }} }};
        const session = Object.assign(make({{ frame: {{ id: 'page' }}, childFrames: [near] }}), {{
          _page: {{ frameManager: manager }},
          _crPage: {{
            _sessions: new Map(),
            _browserContext: {{ _browser: {{ _session: {{
              _sendMayFail: async (_, {{ targetId }}) => ({{ targetInfo: {{ parentFrameId: targetId === 'pay' ? 'near' : 'gone' }} }}),
            }} }} }},
          }},
          {method.strip()}
        }});
        session._crPage._sessions.set('page', session);
        session._crPage._sessions.set('pay', make({{ frame: {{ id: 'pay', url: 'https://pay.example/' }} }}));
        session._crPage._sessions.set('old', make({{ frame: {{ id: 'old', url: 'https://old.example/' }} }}));
        session._attachRestoredFrames().then((ids) => console.log(JSON.stringify({{ ids, attached }})));
    """)
    assert answer == {'ids': ['near', 'pay'], 'attached': [['pay', 'near']]}


def test_page_hears_no_event_of_driver(bundle_text: str):
    """События DOM из любого мира слышит и страница: драйвер их не шлёт, а слушатели после замены корня ставит заново."""
    methods = cut_driver(bundle_text, 'markTargetElements(markedElements) {', '_setupHitTargetInterceptors() {')
    heard = run_node(f"""
        const heard = [];
        const node = {{ dispatchEvent: event => heard.push(event.type), addEventListener: () => {{}} }};
        let notice;
        globalThis.MutationObserver = class {{ constructor(callback) {{ notice = callback; }} observe() {{}} }};
        const injected = eval('new (class {{ {methods} }})()');
        Object.assign(injected, {{ window: node, document: {{ ...node, documentElement: node }} }});
        injected.onGlobalListenersRemoved = [() => heard.push('listeners')];
        injected.markTargetElements(new Set([node]));
        injected._setupGlobalListenersRemovalDetection();
        notice([{{ addedNodes: [{{}}] }}]);
        notice([{{ addedNodes: [node] }}]);
        console.log(JSON.stringify(heard));
    """)
    assert heard == ['listeners']


def test_covered_click_comes_in_order(bundle_text: str):
    """
    В последний миг под мышь выехала шторка, и Playwright останавливает нажатие. После остановленного pointerdown Chrome
    не шлёт mousedown: страница слышала click без нажатия, у человека так не бывает. Щелчок всё так же остановлен.
    """
    lines = cut_driver(bundle_text, 'let listener = (event) => {', 'const stop = () => {')
    heard = run_node(f"""
        const events = new Set(['pointerdown', 'mousedown', 'click']), result = {{}}, blockAllEvents = false;
        const listen = eval('(function () {{ {lines} return listener; }})').call({{ window: {{}} }});
        console.log(JSON.stringify([...events].map((type) => {{
          const calls = [];
          const event = {{ type, isTrusted: true, preventDefault: () => calls.push('default') }};
          event.stopPropagation = event.stopImmediatePropagation = () => calls.push('stop');
          listen(event);
          return [type, ...calls];
        }})));
    """)
    assert heard == [
        ['pointerdown', 'stop', 'stop'],
        ['mousedown', 'stop', 'default', 'stop'],
        ['click', 'stop', 'default', 'stop'],
    ]


@pytest.mark.parametrize(('is_navigation', 'expected'), [(True, 'failed'), (False, 'finished')])
def test_link_without_content_ends(bundle_text: str, is_navigation: bool, expected: str):
    """Сайт ответил на ссылку 204, страница осталась прежней: драйвер ждал новую, и вставал каждый следующий вызов."""
    method = cut_driver(bundle_text, '_onLoadingFailed(sessionInfo, event) {', '_onWebSocketWillSendHandshakeRequest(event)')
    answer = run_node(f"""
        const heard = [];
        const helper = {{ secondsToRoundishMillis: () => 0 }};
        const manager = new (class {{ {method} }})();
        const response = {{ status: () => 204, setTransferSize() {{}}, setEncodedBodySize() {{}}, _requestFinished() {{}} }};
        const request = {{ isNavigationRequest: () => {json.dumps(is_navigation)}, _existingResponse: () => response }};
        request._setFailureText = () => {{}};
        Object.assign(manager, {{
          _responseExtraInfoTracker: {{ loadingFailed() {{}} }},
          _requestIdToRequest: new Map([['1', {{ request }}]]), _maybeUpdateRequestSession() {{}}, _deleteRequest() {{}},
          _page: {{ frameManager: {{
            requestFailed: () => heard.push('failed'), reportRequestFinished: () => heard.push('finished'),
          }} }},
        }});
        manager._onLoadingFailed({{}}, {{ requestId: '1', errorText: 'net::ERR_ABORTED', canceled: true }});
        console.log(JSON.stringify(heard));
    """)
    assert answer == [expected]


def test_driver_sends_no_named_event(bundle_text: str):
    """Канарейка: в тексте, который уходит в страницу, нет события с именем Playwright, и в новом patchright тоже."""
    pattern = r"""new CustomEvent\(\\?["']__playwright"""
    assert re.search(pattern, bundle_text)
    assert not re.search(pattern, DriverPatcher.patch_bundle(bundle_text))


def test_installed_driver_leaves_inject_route_inert(bundle_text: str):
    """Канарейка: драйвер не наполняет список скриптов для документов, поэтому route ничего в них не кладёт."""
    assert DriverPatcher.is_inject_route_inert(bundle_text)


def test_injected_scripts_keep_inject_route(bundle_text: str):
    """Драйвер, который начал класть скрипты в документы, оставляет inject route."""
    filled = bundle_text.replace(
        'this._evaluateOnNewDocumentScripts = [];',
        'this._evaluateOnNewDocumentScripts = [];\nthis._evaluateOnNewDocumentScripts.push(script);',
    )
    assert not DriverPatcher.is_inject_route_inert(filled)


def test_changed_driver_runs_unpatched(bundle_text: str):
    """Если текст правки не нашёлся, копии нет: работает драйвер patchright как есть."""
    assert DriverPatcher.patch_bundle(bundle_text.replace('userGesture: true', 'userGesture: !0')) is None


def test_copy_made_once(tmp_path: Path, bundle_text: str):
    """Копия драйвера лежит в папке данных с меткой, второй запуск берёт её без копирования."""
    patcher = DriverPatcher(tmp_path)
    node, cli = patcher.prepare()
    package = Path(cli).parent
    assert node == compute_driver_executable()[0]
    assert package.parent.name == DriverPatcher.determine_key()
    assert (package / DRIVER_PATCHED_MARKER).read_text(encoding='utf-8') == DriverPatcher.determine_key()
    assert (package / BUNDLE).read_text(encoding='utf-8') == DriverPatcher.patch_bundle(bundle_text)
    assert [path.name for path in package.parent.parent.iterdir()] == [package.parent.name]
    (package / BUNDLE).write_text('kept', encoding='utf-8')
    assert patcher.prepare() == (node, cli)
    assert (package / BUNDLE).read_text(encoding='utf-8') == 'kept'


@pytest.mark.usefixtures('original_patchright')
def test_install_points_patchright_at_copy(tmp_path: Path):
    """После install patchright запускает копию драйвера, а inject route контекста и страницы ничего не ставит."""
    DriverPatcher(tmp_path).install()
    node, cli = transport.compute_driver_executable()
    assert Path(cli).is_relative_to(tmp_path)
    assert ContextImpl.install_inject_route is BrowserContextRoute.skip
    assert PageImpl.install_inject_route is BrowserContextRoute.skip
    DriverPatcher(tmp_path / 'other').install()
    assert transport.compute_driver_executable()[1] == cli


def make_copy(path: Path, key: str, cli: str = 'cli') -> Path:
    (path / BUNDLE).parent.mkdir(parents=True)
    (path / BUNDLE).write_text('bundle', encoding='utf-8')
    (path / 'cli.js').write_text(cli, encoding='utf-8')
    (path / DRIVER_PATCHED_MARKER).write_text(key, encoding='utf-8')
    return path


def test_copy_of_another_process_kept(tmp_path: Path):
    """Готовую копию другого процесса не трогаем: он, может быть, уже из неё работает."""
    target = make_copy(tmp_path / 'package', 'key', cli='other')
    staging = make_copy(tmp_path / 'staging', 'key', cli='mine')
    DriverPatcher.publish(staging, target, 'key')
    assert (target / 'cli.js').read_text(encoding='utf-8') == 'other'


@pytest.mark.parametrize('damage', ['marker', 'bundle', 'key'])
def test_broken_copy_replaced(tmp_path: Path, damage: str):
    """Копию без метки, без бандла или от других правок заменяет новая."""
    patcher = DriverPatcher(tmp_path)
    cli = Path(patcher.prepare()[1])
    package = cli.parent
    if damage == 'marker':
        (package / DRIVER_PATCHED_MARKER).unlink()
    elif damage == 'bundle':
        (package / BUNDLE).unlink()
    else:
        (package / DRIVER_PATCHED_MARKER).write_text('patchright-old', encoding='utf-8')
    assert not DriverPatcher.is_complete(package, DriverPatcher.determine_key())
    assert patcher.prepare()[1] == str(cli)
    assert DriverPatcher.is_complete(package, DriverPatcher.determine_key())


@pytest.mark.usefixtures('original_patchright')
def test_browsers_inside_driver_keep_original(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """С PLAYWRIGHT_BROWSERS_PATH=0 браузеры лежат рядом с драйвером: работает драйвер patchright."""
    monkeypatch.setenv('PLAYWRIGHT_BROWSERS_PATH', '0')
    original = transport.compute_driver_executable
    DriverPatcher(tmp_path).install()
    assert transport.compute_driver_executable is original
    assert not tmp_path.exists() or not any(tmp_path.iterdir())


def make_old_copy(root: Path, name: str, age_days: int | None) -> Path:
    """Копия другой версии, из которой драйвер стартовал age_days назад, с None копия версии до 3.0.2 без отметки."""
    package = make_copy(root / f'patchright-1.60.0-{name}' / 'package', key=name)
    if age_days is not None:
        used_path = package.parent / DRIVER_USED_FILE
        used_path.touch()
        used_at = time.time() - timedelta(days=age_days).total_seconds()
        os.utime(used_path, (used_at, used_at))

    return package


@pytest.mark.usefixtures('original_patchright')
def test_unused_copies_deleted(tmp_path: Path):
    """Копию, которую месяц никто не запускал, удаляем, а недавнюю, копию версии до 3.0.2 и чужую папку нет."""
    root = tmp_path / 'driver'
    for name, age_days in {'old': 31, 'recent': 29, 'unmarked': None}.items():
        make_old_copy(root, name=name, age_days=age_days)
    (root / 'mine').mkdir()
    DriverPatcher(root).install()
    left = ['mine', 'patchright-1.60.0-recent', 'patchright-1.60.0-unmarked', DriverPatcher.determine_key()]
    assert sorted(path.name for path in root.iterdir()) == left


@pytest.mark.skipif(sys.platform == 'win32', reason='на Windows работающий драйвер не ищем')
def test_copy_of_running_driver_stays(tmp_path: Path):
    """Браузер открыт дольше месяца: копия, из которой работает его драйвер, остаётся."""
    package = make_old_copy(tmp_path, name='old', age_days=40)
    with run_program(str(package / 'cli.js')):
        DriverPatcher(tmp_path).delete_unused()
        assert package.is_dir()
    DriverPatcher(tmp_path).delete_unused()
    assert not package.parent.exists()


@pytest.mark.skipif(sys.platform == 'win32', reason='на Windows работающий драйвер не ищем')
@pytest.mark.usefixtures('original_patchright')
def test_old_copy_stays_without_ps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """В тонких образах Linux нет ps: старая копия остаётся, а драйвер всё равно ставится."""
    package = make_old_copy(tmp_path, name='old', age_days=40)
    monkeypatch.setenv('PATH', str(tmp_path / 'empty'))
    DriverPatcher(tmp_path).install()
    assert Path(transport.compute_driver_executable()[1]).is_relative_to(tmp_path)
    assert package.is_dir()


@pytest.mark.usefixtures('original_patchright')
def test_deleted_copy_made_again(tmp_path: Path):
    """Копию удалили, пока приложение работало: следующий браузер запускается, а не падает с «Cannot find module»."""
    DriverPatcher(tmp_path).install()
    cli = Path(transport.compute_driver_executable()[1])
    used_path = cli.parents[1] / DRIVER_USED_FILE
    os.utime(used_path, (0, 0))
    cli.unlink()
    assert Path(transport.compute_driver_executable()[1]) == cli
    assert cli.is_file()
    assert used_path.stat().st_mtime


def test_read_only_copy_starts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Папка драйвера только для чтения: отметку не записать, а браузер запускается."""

    def refuse(_: Path):
        raise OSError(30, 'Read-only file system')

    monkeypatch.setattr(Path, 'touch', refuse)
    patcher = DriverPatcher(tmp_path)
    assert patcher.prepare()
    assert patcher.prepare()
