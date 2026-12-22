"""
Open a profile whose proxy can be down: try again with pauses, then take the next proxy.

pip install playwright requests
"""
import asyncio
import os

import requests
from playwright.async_api import Browser, Error, Playwright, async_playwright

HOST = '127.0.0.1:8188'
HEADERS = {'X-Token': os.environ.get('ANTIDETECT_TOKEN', '')}
PROFILE = 'shop-1'
PROXIES = ['socks5://user:pass@203.0.113.10:1080', 'http://user:pass@203.0.113.11:8080']
PAUSES_S = [0, 5, 20]


def call(method: str, path: str, **options) -> dict:
    """
    Call the app, stop with its reason when it refuses.
    """
    answer = requests.request(
        method,
        f'http://{HOST}{path}',
        headers=HEADERS,
        timeout=60,
        **options,
    )
    if not answer.ok:
        raise SystemExit(answer.text)

    return answer.json()


async def open_profile(playwright: Playwright) -> Browser:
    """
    Return the browser behind the first proxy that works.
    """
    for proxy in PROXIES:
        profile = call('PUT', f'/api/profiles/{PROFILE}', json={'proxy': proxy})
        if profile['needs_restart']:  # an open browser keeps its old proxy
            call('POST', f'/api/profiles/{PROFILE}/stop')
        for pause_s in PAUSES_S:
            await asyncio.sleep(pause_s)
            try:
                return await playwright.chromium.connect_over_cdp(
                    f'ws://{HOST}/cdp/{PROFILE}?start=true&headless=true&stop=true',
                    headers=HEADERS,
                    timeout=120_000,
                )

            except Error as error:
                # Other errors, such as browser_missing, do not go away by themselves.
                if 'proxy_failed' not in str(error):
                    raise

                print(error)

    raise SystemExit('No proxy of the list works')


async def main():
    """
    Open a page behind a proxy that works.
    """
    async with async_playwright() as playwright:
        browser = await open_profile(playwright)
        page = await browser.contexts[0].new_page()
        await page.goto('https://example.com')
        print(await page.title())
        await browser.close()


asyncio.run(main())
