"""
Do one job in many profiles, three browsers at a time.

pip install playwright requests
"""
import asyncio
import os

import requests
from playwright.async_api import Playwright, async_playwright

HOST = '127.0.0.1:8188'
HEADERS = {'X-Token': os.environ.get('ANTIDETECT_TOKEN', '')}
PROFILES = ['shop-1', 'shop-2', 'shop-3', 'shop-4', 'shop-5']
MAX_BROWSERS = 3


async def read_title(playwright: Playwright, limit: asyncio.Semaphore, profile: str) -> str:
    """
    Open a profile when a place is free and read a page there.
    """
    async with limit:
        browser = await playwright.chromium.connect_over_cdp(
            f'ws://{HOST}/cdp/{profile}?start=true&headless=true&stop=true',
            headers=HEADERS,
            timeout=120_000,
        )
        try:
            page = await browser.contexts[0].new_page()
            await page.goto('https://example.com')
            return await page.title()

        finally:
            await browser.close()


async def main():
    """
    Run the job in every profile, an error of one does not stop the others.
    """
    limit = asyncio.Semaphore(MAX_BROWSERS)
    async with async_playwright() as playwright:
        jobs = [read_title(playwright, limit, profile) for profile in PROFILES]
        titles = await asyncio.gather(*jobs, return_exceptions=True)
    for profile, title in zip(PROFILES, titles, strict=True):
        print(f'{profile}: {title}')


for name in PROFILES:
    answer = requests.put(
        f'http://{HOST}/api/profiles/{name}',
        json={'tags': ['shop']},
        headers=HEADERS,
        timeout=30,
    )
    if not answer.ok:
        raise SystemExit(answer.text)

asyncio.run(main())
