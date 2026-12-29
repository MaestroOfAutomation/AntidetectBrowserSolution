"""
Move a script from the Chromium of Playwright to ABS: one line changes.

pip install playwright antidetect
antidetect serve
"""
import asyncio
import os

from playwright.async_api import async_playwright

SERVER = 'http://127.0.0.1:9222?os=windows'
HEADERS = {'X-Token': os.environ.get('ANTIDETECT_TOKEN', '')}


async def main():
    """
    Open a page in a new browser of the server.
    """
    async with async_playwright() as playwright:
        # Was: browser = await playwright.chromium.launch()
        browser = await playwright.chromium.connect_over_cdp(SERVER, headers=HEADERS)
        page = await browser.new_page()
        await page.goto('https://example.com')
        print(await page.title(), await page.evaluate('navigator.platform'))
        await browser.close()


asyncio.run(main())
