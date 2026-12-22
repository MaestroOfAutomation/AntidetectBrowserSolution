"""
Log in by hand in a window once, then work without a window with the same login.

pip install playwright requests
"""
import asyncio
import os

import requests
from playwright.async_api import async_playwright

HOST = '127.0.0.1:8188'
HEADERS = {'X-Token': os.environ.get('ANTIDETECT_TOKEN', '')}
PROFILE = 'shop-1'
LOGIN_URL = 'https://example.com'


def call(method: str, path: str, **options) -> dict:
    """
    Call the app, stop with its reason when it refuses.
    """
    answer = requests.request(
        method,
        f'http://{HOST}{path}',
        headers=HEADERS,
        timeout=660,
        **options,
    )
    if not answer.ok:
        raise SystemExit(answer.text)

    return answer.json()


async def main():
    """
    Open the page of the login without a window.
    """
    async with async_playwright() as playwright:
        # A macOS profile shows another screen without a window: for a strict site keep the window
        # here.
        browser = await playwright.chromium.connect_over_cdp(
            f'ws://{HOST}/cdp/{PROFILE}?start=true&headless=true&stop=true',
            headers=HEADERS,
            timeout=120_000,
        )
        context = browser.contexts[0]
        page = await context.new_page()
        await page.goto(LOGIN_URL)
        cookies = await context.cookies(LOGIN_URL)
        print(await page.title(), '- cookies of the login:', len(cookies))
        await browser.close()


call('PUT', f'/api/profiles/{PROFILE}', json={'start_urls': [LOGIN_URL]})
call('POST', f'/api/profiles/{PROFILE}/start')
print('Log in in the window and close it, there are 10 minutes for this')
call('GET', f'/api/profiles/{PROFILE}/wait?status=stopped&timeout_s=600')
asyncio.run(main())
