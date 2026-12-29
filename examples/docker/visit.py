"""
Visit a page from a container: the library finds ABS in the image and downloads nothing.

docker build --platform linux/amd64 -t my-script examples/docker
docker run --rm --platform linux/amd64 my-script
"""
import asyncio

from antidetect import AsyncAntidetect


async def main():
    """
    Print the title of a page and the system that it sees.
    """
    # The clock of a container is UTC. A proxy sets the time zone too, that of its exit IP.
    async with AsyncAntidetect(os='windows', headless=True, timezone='Europe/Berlin') as context:
        page = await context.new_page()
        await page.goto('https://example.com')
        print(await page.title(), await page.evaluate('navigator.platform'))


asyncio.run(main())
