"""
Visit a site once as a new Windows computer: the profile is gone when the script ends.

pip install playwright
"""
import asyncio
import os
from urllib.parse import urlencode

from playwright.async_api import async_playwright

HEADERS = {'X-Token': os.environ.get('ANTIDETECT_TOKEN', '')}
# Another OS than the one of this computer needs abs, the own browser of the app.
FIELDS = {'os': 'windows', 'headless': 'true'}  # 'proxy': 'socks5://user:pass@203.0.113.10:1080'


async def main():
    """
    Open a page in a new profile.
    """
    async with async_playwright() as playwright:
        browser = await playwright.chromium.connect_over_cdp(
            f'ws://127.0.0.1:8188/cdp?{urlencode(FIELDS)}',
            headers=HEADERS,
            timeout=120_000,
        )
        page = await browser.contexts[0].new_page()
        await page.goto('https://example.com')
        print(await page.title(), await page.evaluate('navigator.userAgent'))
        await browser.close()


asyncio.run(main())
