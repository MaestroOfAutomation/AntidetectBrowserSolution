"""
Do one job in many profiles without the app, three browsers at a time.

pip install antidetect
"""
import asyncio

from antidetect import AsyncAntidetect

PROFILES = ['shop-1', 'shop-2', 'shop-3', 'shop-4', 'shop-5']
MAX_BROWSERS = 3


async def read_title(limit: asyncio.Semaphore, profile: str) -> str:
    """
    Open a profile when a place is free and read a page there.
    """
    async with limit, AsyncAntidetect(profile=profile) as context:
        page = await context.new_page()
        await page.goto('https://example.com')

        return await page.title()


async def main():
    """
    Run the job in every profile, an error of one does not stop the others.
    """
    limit = asyncio.Semaphore(MAX_BROWSERS)
    jobs = [read_title(limit, profile) for profile in PROFILES]
    titles = await asyncio.gather(*jobs, return_exceptions=True)
    for profile, title in zip(PROFILES, titles, strict=True):
        print(f'{profile}: {title}')


asyncio.run(main())
