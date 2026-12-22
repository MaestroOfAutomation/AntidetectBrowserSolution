"""
Read a page as text with a reference for each element, then act by these references.

pip install playwright
"""
import asyncio
import os
import re

from playwright.async_api import async_playwright

# Without a name in the address the app makes a new profile and deletes it at the end.
ADDRESS = 'ws://127.0.0.1:8188/cdp?headless=true'
HEADERS = {'X-Token': os.environ.get('ANTIDETECT_TOKEN', '')}
FORM = """
<h1>Sign up</h1>
<label>Email <input></label>
<button onclick="this.after(`Sent to ${document.querySelector('input').value}`)">Send</button>
"""


def find_reference(snapshot: str, element: str) -> str:
    """
    Return the reference of an element: '- textbox "Email" [ref=e4]' -> 'aria-ref=e4'.
    """
    reference = re.search(rf'{re.escape(element)}.*?\[ref=(\w+)\]', snapshot)

    return f'aria-ref={reference[1]}'


async def main():
    """
    Fill the form and send it.
    """
    async with async_playwright() as playwright:
        browser = await playwright.chromium.connect_over_cdp(
            ADDRESS, headers=HEADERS, timeout=120_000,
        )
        page = await browser.contexts[0].new_page()
        await page.set_content(FORM)  # page.goto(...) on a real site
        snapshot = await page.aria_snapshot(mode='ai')
        print(snapshot)
        await page.locator(find_reference(snapshot, 'textbox "Email"')).fill('user@example.com')
        # References change with the page: take a new snapshot after every action.
        snapshot = await page.aria_snapshot(mode='ai')
        await page.locator(find_reference(snapshot, 'button "Send"')).click()
        print(await page.aria_snapshot(mode='ai'))
        await browser.close()


asyncio.run(main())
