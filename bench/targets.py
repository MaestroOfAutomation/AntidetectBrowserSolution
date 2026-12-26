"""Ways to start the browser under test: the original 2025 code path, the current package or another tool."""

import asyncio
import sys
from collections.abc import Awaitable, Callable
from importlib.metadata import version
from pathlib import Path
from typing import Any, NamedTuple


class LaunchedTarget(NamedTuple):
    """A running browser context, facts about it and a coroutine that stops it."""
    context: Any
    info: dict
    stop: Callable[[], Awaitable[None]]
    is_chromium: bool


async def launch_legacy(legacy_src: Path, profile_name: str) -> LaunchedTarget:
    """Start a profile through the untouched code of the original repository and grab its context."""
    sys.path.insert(0, str(legacy_src))
    import profile_manager.manager as legacy

    loop = asyncio.get_running_loop()
    captured: asyncio.Future = loop.create_future()
    original_async_playwright = legacy.async_playwright

    class CapturingPlaywright:
        def __init__(self):
            self.manager = original_async_playwright()

        async def __aenter__(self):
            playwright = await self.manager.__aenter__()
            real_launch = playwright.chromium.launch_persistent_context

            async def launch_persistent_context(*args, **kwargs):
                context = await real_launch(*args, **kwargs)
                if not captured.done():
                    captured.set_result((context, kwargs))
                return context

            playwright.chromium.launch_persistent_context = launch_persistent_context
            return playwright

        async def __aexit__(self, *exc_info):
            return await self.manager.__aexit__(*exc_info)

    legacy.async_playwright = CapturingPlaywright
    manager = legacy.ProfileManager()
    if profile_name not in manager.profiles:
        await manager.create_profile(profile_name, None)
    manager.profiles[profile_name].page_urls = ['about:blank']
    await manager.launch_profile(profile_name)
    context, kwargs = await asyncio.wait_for(captured, 120)
    await asyncio.sleep(3.0)
    fingerprint = manager.profiles[profile_name].fingerprint

    async def stop():
        task = manager.running_tasks.get(profile_name)
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    info: dict = {
        'target': 'legacy',
        'user_agent': fingerprint.navigator.userAgent,
        'platform': fingerprint.navigator.platform,
        'screen': [fingerprint.screen.width, fingerprint.screen.height],
        'gpu': fingerprint.videoCard.renderer if fingerprint.videoCard else None,
        'launch_kwargs': {k: v for k, v in kwargs.items() if k not in ('extra_http_headers', 'user_data_dir')},
    }
    return LaunchedTarget(context=context, info=info, stop=stop, is_chromium=True)


async def launch_current(
    profile_name: str,
    browser: str | None,
    proxy: str | None,
    fingerprint_platform: str | None,
    device: str | None,
    headless: bool,
    data_path: Path | None,
) -> LaunchedTarget:
    """Start a profile through the current antidetect package."""
    from antidetect.manager import ProfileManager
    from antidetect.structures import BrowserKind, FingerprintPlatform, Profile

    manager = ProfileManager(data_path)
    store = manager.store
    profile = store.find_profile(profile_name) or store.save_profile(Profile(name=profile_name))
    changes: dict = {}
    if browser:
        changes['browser'] = BrowserKind(browser)
    if fingerprint_platform:
        changes['fingerprint_platform'] = FingerprintPlatform(fingerprint_platform)
    if device:
        changes['device'] = device
    if proxy:
        entries = store.add_proxies(proxies=[store.parser.parse(proxy)], tags=['bench'])
        changes['proxy_id'] = entries[0].proxy_id
    if changes:
        profile = store.update_profile(profile_id=profile.profile_id, changes=changes)
    session = await manager.start(profile_id=profile.profile_id, headless=headless)

    async def stop():
        await manager.stop(profile.profile_id)

    geo = session.proxy_check.geo if session.proxy_check else None
    info: dict = {
        'target': 'current',
        'browser': profile.browser.value,
        'fingerprint_platform': profile.fingerprint_platform,
        'device': profile.device,
        'proxy': session.plan.proxy.masked if session.plan.proxy else None,
        'exit_country': geo.country_code if geo else None,
        'timezone': session.plan.timezone,
        'languages': session.plan.languages,
        'window': session.plan.window,
        'webrtc': profile.webrtc.value,
        'headless': headless,
    }
    return LaunchedTarget(context=session.context, info=info, stop=stop, is_chromium=True)


async def launch_relay(
    profile_name: str,
    browser: str | None,
    headless: bool,
    data_path: Path | None,
    is_raw: bool,
) -> LaunchedTarget:
    """Start a profile with a CDP port and drive it with plain Playwright through the relay of the local API."""
    import uvicorn
    from fastapi import FastAPI
    from playwright.async_api import async_playwright

    from antidetect.ai.service import AiService
    from antidetect.gui.api import LocalApi
    from antidetect.manager import ProfileManager
    from antidetect.structures import BrowserKind, Profile
    from antidetect.warm_up.service import WarmUpService

    manager = ProfileManager(data_path)
    store = manager.store
    profile = store.find_profile(profile_name) or store.save_profile(Profile(name=profile_name))
    if browser:
        profile = store.update_profile(profile_id=profile.profile_id, changes={'browser': BrowserKind(browser)})
    await manager.start(profile_id=profile.profile_id, headless=headless, cdp=True)
    app = FastAPI()
    LocalApi(manager=manager, ai=AiService(manager), warm_up=WarmUpService(manager)).register(app=app, token=None)
    # Playwright sends a page of route.fulfill in one message, uvicorn takes 16 MiB by default.
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=0, log_level='error', ws_max_size=2 ** 28))
    serving = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)
    port: int = server.servers[0].sockets[0].getsockname()[1]
    query: str = '?raw=true' if is_raw else ''
    playwright = await async_playwright().start()
    connected = await playwright.chromium.connect_over_cdp(f'ws://127.0.0.1:{port}/cdp/{profile.profile_id}{query}')

    async def stop():
        await playwright.stop()
        await manager.stop(profile.profile_id)
        server.should_exit = True
        await serving

    info: dict = {
        'target': 'playwright-relay-raw' if is_raw else 'playwright-relay',
        'package': f'playwright {version("playwright")}',
        'browser': f'{profile.browser.value} {connected.version}',
        'headless': headless,
    }
    return LaunchedTarget(context=connected.contexts[0], info=info, stop=stop, is_chromium=True)


async def launch_playwright() -> LaunchedTarget:
    """Start Google Chrome through plain Playwright, as a script without any protection does."""
    from playwright.async_api import async_playwright

    playwright = await async_playwright().start()
    browser = await playwright.chromium.launch(channel='chrome', headless=False)
    context = await browser.new_context()

    async def stop():
        await browser.close()
        await playwright.stop()

    info: dict = {
        'target': 'playwright',
        'package': f'playwright {version("playwright")}',
        'browser': f'chrome {browser.version}',
    }
    return LaunchedTarget(context=context, info=info, stop=stop, is_chromium=True)


async def launch_seleniumbase() -> LaunchedTarget:
    """Start Chrome in the CDP mode of SeleniumBase and attach Playwright, as its Stealthy Playwright Mode does."""
    from playwright.async_api import async_playwright
    from seleniumbase import cdp_driver

    driver = await cdp_driver.start_async()
    playwright = await async_playwright().start()
    browser = await playwright.chromium.connect_over_cdp(driver.get_endpoint_url())

    async def stop():
        await playwright.stop()
        driver.stop()

    info: dict = {
        'target': 'seleniumbase',
        'package': f'seleniumbase {version("seleniumbase")}',
        'browser': f'chrome {browser.version}',
    }
    return LaunchedTarget(context=browser.contexts[0], info=info, stop=stop, is_chromium=True)


async def launch_camoufox() -> LaunchedTarget:
    """Start Camoufox with the fingerprint it generates by default."""
    from camoufox.async_api import AsyncCamoufox

    manager = AsyncCamoufox(headless=False)
    browser = await manager.__aenter__()
    context = await browser.new_context()

    async def stop():
        await manager.__aexit__(None, None, None)

    info: dict = {
        'target': 'camoufox',
        'package': f'camoufox {version("camoufox")}',
        'browser': f'camoufox {browser.version}',
    }
    return LaunchedTarget(context=context, info=info, stop=stop, is_chromium=False)
