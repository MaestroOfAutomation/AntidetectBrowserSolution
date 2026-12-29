# AntidetectBrowserSolution

> An app with browser profiles. Every profile has its own cookies, proxy, location and device, and sites see it as a separate person. This copy of the app runs at http://127.0.0.1:8188.

- An AI agent uses the tools of the MCP server at `http://127.0.0.1:8188/mcp`. The person connects it with the command `antidetect connect` or the button «Use with Claude Code…» in the app.
- A script connects Playwright or Puppeteer to `ws://127.0.0.1:8188/cdp/<profile>?start=true&stop=true`, and does everything else with `http://127.0.0.1:8188/api`.
- With a token of the app every request needs the header `X-Token`.
- Never write a proxy password, a cookie or a token of the person into a file or a log.

## Guides

- [Guide for scripts and agents](http://127.0.0.1:8188/llms-full.txt): everything for a script that works on its first run, with code for Python, Node and curl, 5,000 tokens
- [Local API](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/api.md): every request with examples
- [OpenAPI document](http://127.0.0.1:8188/api/openapi.json): the contract of the local API

## Optional

- [Python library](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/library.md): profiles from Python without the app
- [Examples](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/tree/main/examples): scripts to copy
- [Changes](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/CHANGELOG.md): what is new in each version
