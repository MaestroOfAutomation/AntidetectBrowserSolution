"""
Give browser-use a browser of ABS: one line changes.

pip install browser-use antidetect
antidetect serve
"""
import asyncio

from browser_use import Agent, Browser, ChatOpenAI

# A server with a token: add &token=<token>. One proxy per agent: &proxy=<proxy, URL-encoded>.
SERVER = 'http://127.0.0.1:9222?os=windows'


async def main():
    """
    Run one task, the key of the model is in OPENAI_API_KEY.
    """
    # Was: browser = Browser('chromium')
    browser = Browser(cdp_url=SERVER)
    agent = Agent(
        'Open https://example.com and say what the page is for',
        llm=ChatOpenAI('gpt-6-luna'),
        browser=browser,
    )
    result = await agent.run()
    print(result.final_result())


asyncio.run(main())
