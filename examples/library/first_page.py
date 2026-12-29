"""
Open a page as a new Windows computer: the first start downloads ABS, the browser of the project.

pip install antidetect
"""
import asyncio

from antidetect import AsyncAntidetect


async def main():
    """
    Print the title of a page and the system that it sees.
    """
    # Also proxy='socks5://user:pass@203.0.113.10:1080', and profile='shop-1' keeps the cookies.
    async with AsyncAntidetect(os='windows', headless=True) as context:
        page = await context.new_page()
        await page.goto('https://example.com')
        print(await page.title(), await page.evaluate('navigator.platform'))


asyncio.run(main())
