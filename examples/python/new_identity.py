"""
Make a profile a new visitor: no cookies, another exit IP and another computer.

pip install playwright requests
"""
import asyncio
import os

import requests
from playwright.async_api import async_playwright

HOST = '127.0.0.1:8188'
HEADERS = {'X-Token': os.environ.get('ANTIDETECT_TOKEN', '')}
PROFILE = 'shop-1'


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


async def main():
    """
    Show what sites see now, then open a page.
    """
    async with async_playwright() as playwright:
        browser = await playwright.chromium.connect_over_cdp(
            f'ws://{HOST}/cdp/{PROFILE}?start=true&headless=true&stop=true',
            headers=HEADERS,
            timeout=120_000,
        )
        # A provider can give the old IP again: compare it when it matters.
        print('Exit IP:', call('GET', f'/api/profiles/{PROFILE}')['exit_ip'])
        for line in call('GET', f'/api/profiles/{PROFILE}/identity')['summary']:
            print(f'{line["title"]}: {line["value"]}')
        page = await browser.contexts[0].new_page()
        await page.goto('https://example.com')
        print(await page.title())
        await browser.close()


call('PUT', f'/api/profiles/{PROFILE}', json={'browser': 'abs'})  # only ABS has other devices
# With the cookies kept: POST .../fingerprint/renew for the computer, .../sticky/renew for the IP.
exit_change = call('POST', f'/api/profiles/{PROFILE}/reset?new_fingerprint=true')
print(exit_change['text'])
asyncio.run(main())
