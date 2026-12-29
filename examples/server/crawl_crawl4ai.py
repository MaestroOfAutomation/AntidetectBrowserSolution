"""
Give Crawl4AI a browser of ABS: one line changes.

pip install crawl4ai antidetect
antidetect serve
"""
import asyncio

from crawl4ai import AsyncWebCrawler, BrowserConfig

# A server with a token: add &token=<token>. A proxy: &proxy=<proxy, URL-encoded>.
SERVER = 'http://127.0.0.1:9222?os=windows'


async def main():
    """
    Print a page as Markdown.
    """
    # Was: config = BrowserConfig()
    config = BrowserConfig(cdp_url=SERVER)
    async with AsyncWebCrawler(config=config) as crawler:
        result = await crawler.arun('https://example.com')
        print(result.markdown)


asyncio.run(main())
