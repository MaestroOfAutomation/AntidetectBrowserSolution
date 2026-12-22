"""
Create a profile on the first run and use it again on the next ones: cookies and logins stay.

pip install playwright requests
"""
import os

import requests
from playwright.sync_api import sync_playwright

HOST = '127.0.0.1:8188'
HEADERS = {'X-Token': os.environ.get('ANTIDETECT_TOKEN', '')}
PROFILE = 'shop-1'
# Also proxy, os, device, timezone, language, start_urls. A field left out keeps its value.
SETTINGS = {'tags': ['shop'], 'notes': 'Made by a script'}
COUNT_VISITS = '() => localStorage.visits = Number(localStorage.visits ?? 0) + 1'

answer = requests.put(
    f'http://{HOST}/api/profiles/{PROFILE}',
    json=SETTINGS,
    headers=HEADERS,
    timeout=30,
)
if not answer.ok:
    raise SystemExit(answer.text)

print('New profile' if answer.status_code == 201 else 'Same profile as before')
with sync_playwright() as playwright:
    browser = playwright.chromium.connect_over_cdp(
        f'ws://{HOST}/cdp/{PROFILE}?start=true&headless=true&stop=true',
        headers=HEADERS,
        timeout=120_000,
    )
    page = browser.contexts[0].new_page()
    page.goto('https://example.com')
    print('Visits:', page.evaluate(COUNT_VISITS))
    browser.close()
