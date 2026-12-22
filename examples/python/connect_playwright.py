# pip install playwright
import os

from playwright.sync_api import sync_playwright

ADDRESS = 'ws://127.0.0.1:8188/cdp/shop-1?start=true&headless=true&stop=true'
HEADERS = {'X-Token': os.environ.get('ANTIDETECT_TOKEN', '')}

with sync_playwright() as playwright:
    browser = playwright.chromium.connect_over_cdp(ADDRESS, headers=HEADERS, timeout=120_000)
    page = browser.contexts[0].new_page()  # this context has the cookies of the profile
    page.goto('https://example.com')
    print(page.title())
    browser.close()
