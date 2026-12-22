"""
Create a profile on the first run and use it again on the next ones: cookies and logins stay.

pip install playwright requests
"""
import asyncio
import os

import requests
from playwright.async_api import async_playwright

HOST = '127.0.0.1:8188'
HEADERS = {'X-Token': os.environ.get('ANTIDETECT_TOKEN', '')}
PROFILE = 'shop-1'
# Also proxy, os, device, timezone, language, start_urls. A field left out keeps its value.
SETTINGS = {'tags': ['shop'], 'notes': 'Made by a script'}
COUNT_VISITS = '() => localStorage.visits = Number(localStorage.visits ?? 0) + 1'


async def main():
    """
    Count the visits in the storage of the profile.
    """
    async with async_playwright() as playwright:
        browser = await playwright.chromium.connect_over_cdp(
            f'ws://{HOST}/cdp/{PROFILE}?start=true&headless=true&stop=true',
            headers=HEADERS,
            timeout=120_000,
        )
        page = await browser.contexts[0].new_page()
        await page.goto('https://example.com')
        print('Visits:', await page.evaluate(COUNT_VISITS))
        await browser.close()


answer = requests.put(
    f'http://{HOST}/api/profiles/{PROFILE}',
    json=SETTINGS,
    headers=HEADERS,
    timeout=30,
)
if not answer.ok:
    raise SystemExit(answer.text)

print('New profile' if answer.status_code == 201 else 'Same profile as before')
asyncio.run(main())
