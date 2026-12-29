"""
Open a browser with JSON, connect to it twice and close it. No password gets into an address.

pip install playwright requests antidetect
antidetect serve
"""
import asyncio
import os

import requests
from playwright.async_api import async_playwright

SERVER = 'http://127.0.0.1:9222'
HEADERS = {'X-Token': os.environ.get('ANTIDETECT_TOKEN', '')}
# 'proxy': 'socks5://user:pass@203.0.113.10:1080' brings its time zone, language and location along.
SESSION = {'os': 'windows', 'timezone': 'Europe/Berlin', 'language': 'de-DE'}


async def visit(cdp_url: str, page_url: str):
    """
    Open one page in the browser of the session.
    """
    async with async_playwright() as playwright:
        browser = await playwright.chromium.connect_over_cdp(cdp_url, headers=HEADERS)
        page = await browser.contexts[0].new_page()
        await page.goto(page_url)
        print(await page.title(), await page.evaluate('navigator.language'))
        await browser.close()


answer = requests.post(f'{SERVER}/api/sessions', json=SESSION, headers=HEADERS, timeout=120)
if not answer.ok:
    raise SystemExit(answer.json()['detail'])  # the proxy does not work, no free place

session = answer.json()
try:
    # The browser and its cookies stay between the two connections.
    asyncio.run(visit(session['cdp_url'], 'https://example.com'))
    asyncio.run(visit(session['cdp_url'], 'https://example.org'))
finally:
    requests.delete(f'{SERVER}/api/sessions/{session["session_id"]}', headers=HEADERS, timeout=60)
