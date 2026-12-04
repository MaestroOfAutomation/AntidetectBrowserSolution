"""Ways to start the browser under test: the original 2025 code path or the current package."""

import asyncio
import sys
from collections.abc import Awaitable, Callable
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
    headless: bool,
    data_path: Path | None,
) -> LaunchedTarget:
    """Start a profile through the current antidetect package."""
    from antidetect.manager import ProfileManager
    from antidetect.structures import BrowserKind, Profile

    manager = ProfileManager(data_path)
    store = manager.store
    profile = store.find_profile(profile_name) or store.save_profile(Profile(name=profile_name))
    changes: dict = {}
    if browser:
        changes['browser'] = BrowserKind(browser)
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
        'proxy': session.plan.proxy.masked if session.plan.proxy else None,
        'exit_country': geo.country_code if geo else None,
        'timezone': session.plan.timezone,
        'languages': session.plan.languages,
        'window': session.plan.window,
        'webrtc': profile.webrtc.value,
        'headless': headless,
    }
    return LaunchedTarget(context=session.context, info=info, stop=stop, is_chromium=True)
