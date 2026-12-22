"""
Visit a site once as a new Windows computer: the profile is gone when the script ends.

pip install patchright
"""
import os
from urllib.parse import urlencode

from patchright.sync_api import sync_playwright

HEADERS = {'X-Token': os.environ.get('ANTIDETECT_TOKEN', '')}
# Another OS than the one of this computer needs abs, the own browser of the app.
FIELDS = {'os': 'windows', 'headless': 'true'}  # 'proxy': 'socks5://user:pass@203.0.113.10:1080'

with sync_playwright() as playwright:
    browser = playwright.chromium.connect_over_cdp(
        f'ws://127.0.0.1:8188/cdp?{urlencode(FIELDS)}',
        headers=HEADERS,
        timeout=120_000,
    )
    page = browser.contexts[0].new_page()
    page.goto('https://example.com')
    print(page.title(), page.evaluate('navigator.userAgent'))
    browser.close()
