# pip install playwright
import asyncio
import os

from playwright.async_api import async_playwright

ADDRESS = 'ws://127.0.0.1:8188/cdp/shop-1?start=true&headless=true&stop=true'
HEADERS = {'X-Token': os.environ.get('ANTIDETECT_TOKEN', '')}


async def main():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.connect_over_cdp(
            ADDRESS, headers=HEADERS, timeout=120_000,
        )
        page = await browser.contexts[0].new_page()  # this context has the cookies of the profile
        await page.goto('https://example.com')
        print(await page.title())
        await browser.close()


asyncio.run(main())
