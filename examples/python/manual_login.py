"""
Log in by hand in a window once, then work without a window with the same login.

pip install playwright requests
"""
import os

import requests
from playwright.sync_api import sync_playwright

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


call('PUT', f'/api/profiles/{PROFILE}', json={'start_urls': [LOGIN_URL]})
call('POST', f'/api/profiles/{PROFILE}/start')
print('Log in in the window and close it, there are 10 minutes for this')
call('GET', f'/api/profiles/{PROFILE}/wait?status=stopped&timeout_s=600')
with sync_playwright() as playwright:
    # A macOS profile shows another screen without a window: for a strict site keep the window here.
    browser = playwright.chromium.connect_over_cdp(
        f'ws://{HOST}/cdp/{PROFILE}?start=true&headless=true&stop=true',
        headers=HEADERS,
        timeout=120_000,
    )
    context = browser.contexts[0]
    page = context.new_page()
    page.goto(LOGIN_URL)
    print(page.title(), '- cookies of the login:', len(context.cookies(LOGIN_URL)))
    browser.close()
