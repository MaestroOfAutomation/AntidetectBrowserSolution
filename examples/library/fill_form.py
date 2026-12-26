"""
Fill a form like a person: the path of a mouse, keys with pauses, another way at every start.

pip install antidetect
"""
import asyncio

from antidetect import AsyncAntidetect

FORM = """
<h1>Sign up</h1>
<label>Email <input id="email"></label>
<label>City <input id="city"></label>
<button onclick="this.after(`Sent to ${document.querySelector('#email').value}`)">Send</button>
"""


async def main():
    """
    Fill the form and send it.
    """
    # humanize=True takes about a second for a click and two for ten letters.
    async with AsyncAntidetect(profile='shop-1', humanize=True) as context:
        page = await context.new_page()
        await page.set_content(FORM)  # page.goto(...) on a real site
        await page.fill('#email', 'user@example.com')
        await page.fill('#city', 'Porto')
        await page.get_by_role('button', name='Send').click()
        print(await page.inner_text('body'))


asyncio.run(main())
