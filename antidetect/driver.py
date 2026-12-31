"""
A copy of the driver of patchright without the traces of automation that pages can see:

- evaluate runs with userGesture: false, so a script of the client gives the page no user
  activation (navigator.userActivation) without real input;
- the driver finds the main world with the expression "this", not "globalThis", which a page can
  trap with a getter;
- wait_for_selector, element_handle, bounding_box and the other calls that return an element keep
  it in the isolated world, and so does the element of an iframe that an action inside the iframe
  checks: the InjectedScript of Playwright no longer starts in the main world of the page, where
  its listeners and observers show up in the stacks of page hooks;
- the driver sends no events of its own into the document, a page hears the events of every world:
  '__playwright_mark_target__' before each action, '__playwright_global_listeners_check__' when the
  page replaces its root element. The driver then sets its listeners again without that question.
  The trace viewer no longer highlights the element of an action;
- a click that something covers at the last moment comes to the page whole: the driver stopped its
  pointerdown, Chrome then sends no mousedown, and the page heard a click without a press;
- the driver leaves the service workers of sites alone: one with DevTools attached never stops when
  idle, a real one stops after 30 seconds. Service workers of extensions stay attached, but for
  those of Chrome itself: a script takes the one of its extension as context.service_workers[0];
- a screenshot leaves the inputs of the page alone without caret='hide': by default Playwright sets
  caret-color in the style of each input, and a MutationObserver of the page sees it;
- grant_permissions leaves the other permissions as they are: the command of the driver denies them
  all, and a page reads 'denied' for clipboard-write, which Chrome grants to every site;
- headless Chrome takes its client hints from ANTIDETECT_CLIENT_HINTS, in the shared and service
  workers of sites and in the contexts of browser.new_context() too. A service worker reads them
  when it starts, so the driver leaves it after 20 seconds, before Chrome would stop it;
- the driver opens the first tab of a Chrome that starts with --no-startup-window: it waited for a
  tab of Chrome until the timeout;
- headless Chrome keeps its own fonts: the driver sets Courier for monospace, Chrome has Menlo;
- Chrome saves the files of sites itself, under their names in the folder of a person, when
  ANTIDETECT_NATIVE_DOWNLOADS is set: the driver put them into a temporary folder until the end.
  There are no 'download' events then, see antidetect/downloads.py;
- a route leaves the cache on and the icon of a site alone. Without the cache Chrome adds
  'Pragma: no-cache' and 'Cache-Control: no-cache' to every request of the page, and the driver
  stopped the request for favicon.ico;
- a click on a link that the site answers with 204 ends, and the page works on: the driver waited
  for the next page in every later call, until the timeout;
- go_back and go_forward end when Chrome takes the page from its back/forward cache: such a page
  has no load event, and the driver waited for it until the timeout. Chrome does not name the
  frames of that page again, so the driver asks for them. Its elements get new numbers in
  aria_snapshot(mode='ai'): the driver refused the old ones with "Invalid frame in aria-ref
  selector", and the snapshot had no others;
- the driver starts the Chrome of Apple silicon on Apple silicon: macOS gives the children of a
  process on Rosetta their Intel half, where each new script of a page waits for the translation. A
  native Python and a native driver in between change nothing, and macOS 15 opens an app whose
  program is a script on Rosetta.

Each change replaces an exact text a known number of times. When the driver of an installed
patchright has other text, the original driver runs and the log says so.

add_init_script, expose_function, expose_binding, the clock and tracing also make patchright route
every request of the context, to put the init scripts into the HTML of each document. The driver
never fills the list of those scripts, so the HTML stays the same, but the document is fetched by
the driver and served again: the page sees an empty nextHopProtocol, and Chrome takes the served
document for a public one and blocks its requests to local addresses. Chrome runs the init scripts
in every frame on its own, so the route is dropped while the driver keeps the list empty.
"""
import hashlib
import json
import os
import shutil
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import patchright._impl._transport as transport
from loguru import logger
from patchright._impl._browser_context import BrowserContext as ContextImpl
from patchright._impl._driver import compute_driver_executable
from patchright._impl._page import Page as PageImpl
from patchright._repo_version import version as patchright_version

from antidetect.abs_install import AbsInstallation
from antidetect.constants import (
    BROWSERS_PATH_ENV,
    CDP_DESCRIPTOR_BY_PERMISSION,
    CHROME_EXTENSION_IDS,
    CLIENT_HINTS_ENV,
    DRIVER_DIR,
    DRIVER_LOCAL_BROWSERS,
    DRIVER_PATCHED_MARKER,
    DRIVER_USED_FILE,
    NATIVE_DOWNLOADS_ENV,
    STOPPED_PRESS,
    STOPPED_PRESS_IN_ORDER,
)

BUNDLE = Path('lib') / 'coreBundle.js'
# The list of init scripts the inject route puts into documents: created empty, filtered, read.
INJECTION_LIST = '_evaluateOnNewDocumentScripts'
INJECTION_LIST_USES = (
    'this._evaluateOnNewDocumentScripts = [];',
    'this._evaluateOnNewDocumentScripts = this._evaluateOnNewDocumentScripts.filter(',
    '[...pageDelegate._mainFrameSession._evaluateOnNewDocumentScripts]',
)
# Trap: the bundle keeps this script in a string, a line of it ends in the two characters '\\n'.
EVENT_FIELDS = (
    '{\\n      bubbles: true,\\n      cancelable: true,\\n      composed: true\\n'
    '    });\\n'
)
MARK_TARGETS = (
    f'    const resetEvent = new CustomEvent("__playwright_reset_targets__", {EVENT_FIELDS}'
    '    this.document.dispatchEvent(resetEvent);\\n'
    f'    const markEvent = new CustomEvent("__playwright_mark_target__", {EVENT_FIELDS}'
    '    for (const element of markedElements)\\n'
    '      element.dispatchEvent(markEvent);\\n'
)
AUTO_ATTACH = '{ autoAttach: true, waitForDebuggerOnStart: true, flatten: true }'
AUTO_ATTACH_FILTERED = (
    '{ autoAttach: true, waitForDebuggerOnStart: true, flatten: true, filter: ['
    '{ type: "service_worker", exclude: true }, { type: "browser", exclude: true }, '
    '{ type: "tab", exclude: true }, {}] }'
)
GRANT_TARGET = 'origin: origin === "*" ? void 0 : origin'
GRANT = (
    'await this._browser._session.send("Browser.grantPermissions", {\n'
    f'            {GRANT_TARGET},\n'
    '            browserContextId: this._browserContextId,\n'
    '            permissions: filtered\n'
    '          });'
)
# Without permissions Playwright asks to deny all of them.
GRANT_ONE_BY_ONE = (
    f'const target = {{ {GRANT_TARGET}, browserContextId: this._browserContextId }};\n'
    f'          const descriptors = {json.dumps(CDP_DESCRIPTOR_BY_PERMISSION)};\n'
    '          for (const type of filtered)\n'
    '            await this._browser._session.send("Browser.setPermission", '
    '{ ...target, permission: descriptors[type], setting: "granted" });\n'
    '          if (!filtered.length)\n'
    '            await this._browser._session.send("Browser.grantPermissions", '
    '{ ...target, permissions: [] });'
)
EXTENSION_WORKER = (
    f'const isOfChrome = {json.dumps(CHROME_EXTENSION_IDS)}'
    '.some((id) => targetInfo.url.includes(id));\n'
    '        if (targetInfo.type === "service_worker" && !isOfChrome && '
    'targetInfo.url.startsWith("chrome-extension://")) {\n          const serviceWorker'
)
SITE_WORKER = (
    'const metadata = calculateUserAgentMetadata(context._options);\n'
    '        const isSite = !targetInfo.url.startsWith("chrome-extension://");\n'
    '        const isShared = ["shared_worker", "service_worker"].includes(targetInfo.type);\n'
    '        if (metadata && isSite && isShared) {\n'
    '          session._sendMayFail("Emulation.setUserAgentOverride", '
    '{ userAgent: context._options.userAgent, userAgentMetadata: metadata });\n'
    '          session._sendMayFail("Runtime.runIfWaitingForDebugger");\n'
    '          if (targetInfo.type === "service_worker")\n'
    '            setTimeout(() => session.detach().catch(() => {}), 20000);\n'
    '          return;\n'
    '        }\n'
)
HINTS_START = 'function calculateUserAgentMetadata(options) {\n'
GIVEN_HINTS = (
    f'  const given = options.env?.find((entry) => entry.name === "{CLIENT_HINTS_ENV}");\n'
    '  if (given) return JSON.parse(given.value);\n'
)
NEW_CONTEXT_START = '          proxyBypassList\n        });\n'
HINTS_OF_FIRST_CONTEXT = (
    '        const first = this._defaultContext?._options;\n'
    '        if (first && !options.userAgent)\n'
    '          options = { ...options, userAgent: first.userAgent, env: first.env };\n'
)
DOWNLOADS_TAKEN = 'this._options.acceptDownloads !== "internal-browser-default"'
DOWNLOADS_LEFT = (
    f'!this._options.env?.some((entry) => entry.name === "{NATIVE_DOWNLOADS_ENV}")'
)
FIRST_PAGE_START = 'if (!this.possiblyUninitializedPages().length) {\n'
FIRST_PAGE = (
    '          const { args } = this._browser.options.originalLaunchOptions || {};\n'
    '          if (args?.includes("--no-startup-window")) this.doCreateNewPage().catch(() => {});\n'
)
FRAME_NAVIGATED = '"Page.frameNavigated",\n              '
FRAME_REQUESTED = '      _onFrameRequestedNavigation(payload) {\n'
# Chrome names a frame of another site before the page itself, and the driver drops it then.
ATTACH_RESTORED_FRAMES = (
    '      async _attachRestoredFrames() {\n'
    '        const manager = this._page.frameManager, frames = [];\n'
    '        const tree = await this._client._sendMayFail("Page.getFrameTree");\n'
    '        for (const child of tree?.frameTree.childFrames || [])\n'
    '          if (!manager.frame(child.frame.id)) this._handleFrameTree(child, frames);\n'
    '        const browser = this._crPage._browserContext._browser._session;\n'
    '        for (const [targetId, session] of this._crPage._sessions) {\n'
    '          if (manager.frame(targetId)) continue;\n'
    '          const target = await browser._sendMayFail("Target.getTargetInfo", { targetId });\n'
    '          const parent = manager.frame(target?.targetInfo.parentFrameId);\n'
    '          if (!parent || manager.frame(targetId)) continue;\n'
    '          manager.frameAttached(targetId, parent._id);\n'
    '          const part = await session._client._sendMayFail("Page.getFrameTree");\n'
    '          if (part && manager.frame(targetId)?.url() === "")\n'
    '            session._handleFrameTree(part.frameTree, frames);\n'
    '        }\n'
    '        return frames.map((frame) => frame._id);\n'
    '      }\n'
)
# '-arm64 -x86_64' is the order in which arch tries the halves: an old Chrome has the second only.
SPAWN = 'const spawnedProcess = childProcess.spawn(options.command, options.args || [], '
# sysctl is universal, as Google Chrome: on Rosetta it answers '1', an Intel Mac has no such name.
SPAWN_NATIVE = (
    'const isOnRosetta = process.platform === "darwin" && '
    'childProcess.spawnSync("/usr/sbin/sysctl", ["-n", "sysctl.proc_translated"], '
    '{ encoding: "utf8" }).stdout === "1\\n";\n'
    '  const [command, ...args] = [...isOnRosetta ? ["/usr/bin/arch", "-arm64", "-x86_64"] : [], '
    'options.command, ...options.args || []];\n'
    '  const spawnedProcess = childProcess.spawn(command, args, '
)


class DriverPatch(NamedTuple):
    """
    One replacement in the bundle of the driver.
    """
    old: str
    new: str
    count: int


PATCHES: tuple[DriverPatch, ...] = (
    DriverPatch(
        old='awaitPromise: true,\n          userGesture: true\n        }).catch(rewriteError);',
        new='awaitPromise: true,\n          userGesture: false\n        }).catch(rewriteError);',
        count=1,
    ),
    DriverPatch(old='expression: "globalThis",', new='expression: "this",', count=3),
    DriverPatch(
        old='const mainContext = await progress3.race(handle._frame.mainContext());',
        new='const mainContext = await progress3.race(handle._frame.utilityContext());',
        count=1,
    ),
    DriverPatch(
        old='const mainContext = await progress3.race(resolved.frame.mainContext());',
        new='const mainContext = await progress3.race(resolved.frame.utilityContext());',
        count=1,
    ),
    DriverPatch(
        old='_adoptBackendNodeId(backendNodeId, await parent.mainContext());',
        new='_adoptBackendNodeId(backendNodeId, await parent.utilityContext());',
        count=1,
    ),
    DriverPatch(old=MARK_TARGETS, new='', count=1),
    DriverPatch(
        old=STOPPED_PRESS.replace('\n', '\\n'),
        new=STOPPED_PRESS_IN_ORDER.replace('\n', '\\n'),
        count=1,
    ),
    DriverPatch(
        old='      this.window.dispatchEvent(new CustomEvent(customEventName));\\n',
        new='',
        count=1,
    ),
    DriverPatch(
        old='          window.dispatchEvent(new CustomEvent(customEventName));\n',
        new='',
        count=1,
    ),
    DriverPatch(
        old=f'this._client.send("Target.setAutoAttach", {AUTO_ATTACH})',
        new=f'this._client.send("Target.setAutoAttach", {AUTO_ATTACH_FILTERED})',
        count=1,
    ),
    DriverPatch(
        old=f'session._sendMayFail("Target.setAutoAttach", {AUTO_ATTACH})',
        new=f'session._sendMayFail("Target.setAutoAttach", {AUTO_ATTACH_FILTERED})',
        count=1,
    ),
    DriverPatch(
        old='if (targetInfo.type === "service_worker") {\n          const serviceWorker',
        new=f'{SITE_WORKER}        {EXTENSION_WORKER}',
        count=1,
    ),
    DriverPatch(
        old=f'{HINTS_START}  const ua',
        new=f'{HINTS_START}{GIVEN_HINTS}  const ua',
        count=1,
    ),
    DriverPatch(
        old=f'{NEW_CONTEXT_START}        const context',
        new=f'{NEW_CONTEXT_START}{HINTS_OF_FIRST_CONTEXT}        const context',
        count=1,
    ),
    DriverPatch(
        old=f'{FIRST_PAGE_START}          const waitForEvent',
        new=f'{FIRST_PAGE_START}{FIRST_PAGE}          const waitForEvent',
        count=1,
    ),
    DriverPatch(
        old=f'this._browser.options.name !== "clank" && {DOWNLOADS_TAKEN}',
        new=f'this._browser.options.name !== "clank" && {DOWNLOADS_LEFT} && {DOWNLOADS_TAKEN}',
        count=1,
    ),
    DriverPatch(old=GRANT, new=GRANT_ONE_BY_ONE, count=1),
    DriverPatch(old=SPAWN, new=SPAWN_NATIVE, count=1),
    DriverPatch(
        old='options.caret !== "initial",',
        new='options.caret === "hide",',
        count=2,
    ),
    DriverPatch(
        old=(
            'if (!browserOptions.headful) '
            'promises2.push(this._setDefaultFontFamilies(this._client));'
        ),
        new='',
        count=1,
    ),
    DriverPatch(
        old='if (response2?.status() === 204) {',
        new='if (response2?.status() === 204 && !request2.request.isNavigationRequest()) {',
        count=1,
    ),
    DriverPatch(
        old='cacheDisabled: this._page.needsRequestInterception()',
        new='cacheDisabled: false',
        count=1,
    ),
    DriverPatch(
        old='cacheDisabled: userInterception || hasHarRecorders',
        new='cacheDisabled: false',
        count=1,
    ),
    DriverPatch(
        old='route2?.abort("aborted").catch(',
        new='route2?.continue({}).catch(',
        count=1,
    ),
    DriverPatch(
        old=f'{FRAME_NAVIGATED}(event) => this._onFrameNavigated(event.frame, false)\n',
        new=(
            f'{FRAME_NAVIGATED}(event) => {{\n'
            '                this._onFrameNavigated(event.frame, false);\n'
            '                if (event.type !== "BackForwardCacheRestore") return;\n'
            '                this._attachRestoredFrames().catch(() => []).then((frameIds) => {\n'
            '                  for (const frameId of [event.frame.id, ...frameIds])\n'
            '                    for (const name of ["domcontentloaded", "load"])\n'
            '                      this._page.frameManager.frameLifecycleEvent(frameId, name);\n'
            '                });\n'
            '              }\n'
        ),
        count=1,
    ),
    DriverPatch(
        old=f'        }}\n      }}\n{FRAME_REQUESTED}',
        new=f'        }}\n      }}\n{ATTACH_RESTORED_FRAMES}{FRAME_REQUESTED}',
        count=1,
    ),
    DriverPatch(
        old='ariaRef.name !== ariaNode.name) {\\n    ariaRef = {',
        new=(
            'ariaRef.name !== ariaNode.name || '
            'ariaRef.ref.split("e")[0] !== (options.refPrefix || "")) {\\n    ariaRef = {'
        ),
        count=1,
    ),
)


class DriverPatcher:
    """
    Keeps the patched copy of the driver under the data folder and points patchright at it.
    """

    # The bundle of this patchright did not take the patches: it is not read again.
    is_refused: bool = False

    def __init__(self, root: Path = DRIVER_DIR):
        self.root: Path = root
        self.keep_s: float = 60 * 60 * 24 * 30  # 30 days

    @staticmethod
    def determine_key() -> str:
        """
        Name the copy after the version of patchright and the patches, so a change of either makes
        a new copy.
        """
        digest: str = hashlib.sha256(repr(PATCHES).encode()).hexdigest()[:12]

        return f'patchright-{patchright_version}-{digest}'

    @staticmethod
    def is_complete(package: Path, key: str) -> bool:
        """
        Tell whether a copy holds its marker with the key, the cli and the bundle.
        """
        try:
            marker: str = (package / DRIVER_PATCHED_MARKER).read_text(encoding='utf-8')

        except OSError:
            return False

        return marker == key and (package / 'cli.js').is_file() and (package / BUNDLE).is_file()

    @staticmethod
    def patch_bundle(text: str) -> str | None:
        """
        Apply every patch to the text of the bundle, None if one of them does not fit.
        """
        for patch in PATCHES:
            found: int = text.count(patch.old)
            if found != patch.count:
                logger.warning(
                    'The driver of patchright differs from the expected one: it runs unpatched',
                    version=patchright_version,
                    expected=patch.count,
                    found=found,
                    text=patch.old[:60],
                )
                return None

            text = text.replace(patch.old, patch.new)

        return text

    @staticmethod
    def is_inject_route_inert(text: str) -> bool:
        """
        Tell whether the driver never fills the list of injected scripts.
        """
        expected: int = sum(use.count(INJECTION_LIST) for use in INJECTION_LIST_USES)
        return text.count(INJECTION_LIST) == expected and all(
            text.count(use) == 1 for use in INJECTION_LIST_USES
        )

    @staticmethod
    def _mark_use(copy_path: Path):
        """
        Write down that a driver starts from a copy now.
        """
        try:
            (copy_path / DRIVER_USED_FILE).touch()

        except OSError as error:
            logger.debug('Use of a driver copy not written down', error=str(error))

    def delete_unused(self):
        """
        Delete the copies that no driver has started from for 30 days.
        """
        for used_path in self.root.glob(f'*/{DRIVER_USED_FILE}'):
            copy_path: Path = used_path.parent
            try:
                unused_s: float = time.time() - used_path.stat().st_mtime

            except OSError:
                continue

            if unused_s < self.keep_s or AbsInstallation.is_in_use(copy_path):
                continue

            shutil.rmtree(copy_path, ignore_errors=True)
            logger.info('Unused copy of the driver deleted', path=str(copy_path))

    def prepare(self) -> tuple[str, str] | None:
        """
        Return the node and cli.js of the patched copy, made on first use; None to run the original.
        """
        node, cli = compute_driver_executable()
        source: Path = Path(cli).parent
        key: str = self.determine_key()
        target: Path = self.root / key / 'package'
        if self.is_complete(target, key):
            self._mark_use(target.parent)

            return node, str(target / 'cli.js')

        if DriverPatcher.is_refused:
            return None

        try:
            patched: str | None = self.patch_bundle((source / BUNDLE).read_text(encoding='utf-8'))
            if patched is None:
                DriverPatcher.is_refused = True
                return None

            target.parent.mkdir(parents=True, exist_ok=True)
            staging: Path = Path(tempfile.mkdtemp(dir=target.parent)) / 'package'
            try:
                # The driver looks for browsers next to itself only with PLAYWRIGHT_BROWSERS_PATH=0,
                # and then the copy does not run: no need to copy them.
                ignored: Callable = shutil.ignore_patterns(DRIVER_LOCAL_BROWSERS)
                shutil.copytree(source, staging, ignore=ignored)
                (staging / BUNDLE).write_text(patched, encoding='utf-8')
                (staging / DRIVER_PATCHED_MARKER).write_text(key, encoding='utf-8')
                self.publish(staging, target, key)

            finally:
                shutil.rmtree(staging.parent, ignore_errors=True)

        except OSError as error:
            logger.warning('Could not copy the driver of patchright', error=error)
            return None

        self._mark_use(target.parent)

        return node, str(target / 'cli.js')

    @classmethod
    def publish(cls, staging: Path, target: Path, key: str):
        """
        Move a finished copy into place in one rename; a complete copy of another process stays.
        """
        try:
            staging.rename(target)
            return

        except OSError:
            if cls.is_complete(target, key):
                return

        # A broken copy, left by a crash or a cleaner: replace it.
        shutil.rmtree(target, ignore_errors=True)
        try:
            staging.rename(target)

        except OSError:
            if not cls.is_complete(target, key):
                raise

    @staticmethod
    def drop_inject_route(bundle: Path):
        """
        Turn the inject route of contexts and pages into a no-op while the driver leaves it inert.
        """
        if not BrowserContextRoute.is_original():
            return

        try:
            inert: bool = DriverPatcher.is_inject_route_inert(bundle.read_text(encoding='utf-8'))

        except OSError as error:
            logger.warning('Could not read the driver of patchright', error=error)
            return

        if not inert:
            logger.warning(
                'The driver of patchright injects scripts into documents: the inject route stays',
                version=patchright_version,
            )
            return

        BrowserContextRoute.drop()

    @staticmethod
    def is_installed() -> bool:
        """
        Check if patchright of this process runs the patched driver.
        """
        return getattr(transport.compute_driver_executable, 'antidetect', False)

    def install(self):
        """
        Let every later start of patchright in this process run the patched driver.
        """
        if self.is_installed():
            return

        if os.environ.get(BROWSERS_PATH_ENV) == '0':
            logger.info('PLAYWRIGHT_BROWSERS_PATH=0: the driver of patchright runs unpatched')
            return

        self.drop_inject_route(Path(compute_driver_executable()[1]).parent / BUNDLE)
        if not self.prepare():
            return

        self.delete_unused()

        def compute_patched_driver() -> tuple[str, str]:
            return self.prepare() or compute_driver_executable()

        compute_patched_driver.antidetect = True
        transport.compute_driver_executable = compute_patched_driver


class BrowserContextRoute:
    """
    The inject route of patchright on BrowserContext and Page.
    """

    @staticmethod
    async def skip(_impl: ContextImpl | PageImpl):
        """
        Install nothing: Chrome runs the init scripts in every frame itself.
        """

    @classmethod
    def is_original(cls) -> bool:
        """
        Tell whether the route of patchright is still in place.
        """
        return ContextImpl.install_inject_route is not cls.skip

    @classmethod
    def drop(cls):
        """
        Replace the route of contexts and pages with the no-op.
        """
        ContextImpl.install_inject_route = cls.skip
        PageImpl.install_inject_route = cls.skip
