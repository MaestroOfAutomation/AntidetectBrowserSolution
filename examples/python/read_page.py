"""
Read a page as text with a reference for each element, then act by these references.

pip install patchright
"""
import os
import re

from patchright.sync_api import Page, sync_playwright

# Without a name in the address the app makes a new profile and deletes it at the end.
ADDRESS = 'ws://127.0.0.1:8188/cdp?headless=true'
HEADERS = {'X-Token': os.environ.get('ANTIDETECT_TOKEN', '')}
FORM = """
<h1>Sign up</h1>
<label>Email <input></label>
<button onclick="this.after(`Sent to ${document.querySelector('input').value}`)">Send</button>
"""


def find_reference(page: Page, element: str) -> str:
    """
    Return the reference of an element: '- textbox "Email" [ref=e4]' -> 'aria-ref=e4'.
    """
    reference = re.search(rf'{re.escape(element)}.*?\[ref=(\w+)\]', page.aria_snapshot(mode='ai'))

    return f'aria-ref={reference[1]}'


with sync_playwright() as playwright:
    browser = playwright.chromium.connect_over_cdp(ADDRESS, headers=HEADERS, timeout=120_000)
    page = browser.contexts[0].new_page()
    page.set_content(FORM)  # page.goto(...) on a real site
    print(page.aria_snapshot(mode='ai'))
    page.locator(find_reference(page, 'textbox "Email"')).fill('user@example.com')
    page.locator(find_reference(page, 'button "Send"')).click()
    # References change with the page: take a new snapshot after every action.
    print(page.aria_snapshot(mode='ai'))
    browser.close()
