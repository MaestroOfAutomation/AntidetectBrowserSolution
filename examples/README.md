# Examples

Short scripts, one task each. Every script stands alone: copy it into your project and change the
names at its top. Pages are `example.com`, proxies are from a range that no one uses.

The scripts drive the profiles of the running app, so start it first, `antidetect gui` or
`antidetect gui --no-show`. Then install the client that a script needs:

```bash
pip install playwright requests
npm install playwright puppeteer-core
```

The browser comes from the app: skip `playwright install`. The `ai_*` scripts also need `pip install antidetect` and an
AI that you have connected in the app.

These need no app, [docs/code.md](../docs/code.md) tells more about them:

- `library/`: `pip install antidetect`, the first start downloads ABS.
- `server/`: `pip install antidetect` and `antidetect serve`, then any client.
- `docker/`: Docker.

| Task | File | Command |
|---|---|---|
| Create a profile once, use it again on every run | [keep_profile.py](python/keep_profile.py) | `python examples/python/keep_profile.py` |
| Connect with Playwright, Python | [connect_playwright.py](python/connect_playwright.py) | `python examples/python/connect_playwright.py` |
| Connect with Playwright, Node | [connect_playwright.mjs](node/connect_playwright.mjs) | `node examples/node/connect_playwright.mjs` |
| Connect with Puppeteer | [connect_puppeteer.mjs](node/connect_puppeteer.mjs) | `node examples/node/connect_puppeteer.mjs` |
| Start and stop a profile with curl | [start_stop.sh](bash/start_stop.sh) | `bash examples/bash/start_stop.sh` |
| Create, list, copy and delete profiles with curl | [profiles.sh](bash/profiles.sh) | `bash examples/bash/profiles.sh` |
| One job in many profiles, three browsers at a time | [many_profiles.py](python/many_profiles.py) | `python examples/python/many_profiles.py` |
| The same in Node | [many_profiles.mjs](node/many_profiles.mjs) | `node examples/node/many_profiles.mjs` |
| Log in by hand in a window, then work without it | [manual_login.py](python/manual_login.py) | `python examples/python/manual_login.py` |
| New IP and new fingerprint | [new_identity.py](python/new_identity.py) | `python examples/python/new_identity.py` |
| Visit once as a new Windows computer | [throwaway.py](python/throwaway.py) | `python examples/python/throwaway.py` |
| Read a page as text and act by references | [read_page.py](python/read_page.py) | `python examples/python/read_page.py` |
| The same in Node | [read_page.mjs](node/read_page.mjs) | `node examples/node/read_page.mjs` |
| Give a task in plain words to an AI | [ai_task.py](python/ai_task.py) | `python examples/python/ai_task.py` |
| The same with curl | [ai_task.sh](bash/ai_task.sh) | `bash examples/bash/ai_task.sh` |
| One AI task in many profiles, each with its value | [ai_many_profiles.py](python/ai_many_profiles.py) | `python examples/python/ai_many_profiles.py` |
| Try again when a proxy is down | [retry_proxy.py](python/retry_proxy.py) | `python examples/python/retry_proxy.py` |
| The same with Puppeteer | [retry_proxy.mjs](node/retry_proxy.mjs) | `node examples/node/retry_proxy.mjs` |
| Python library: a page as a new Windows computer | [first_page.py](library/first_page.py) | `python examples/library/first_page.py` |
| Python library: a saved profile without the app | [saved_profile.py](library/saved_profile.py) | `python examples/library/saved_profile.py` |
| Python library: click and type like a person | [fill_form.py](library/fill_form.py) | `python examples/library/fill_form.py` |
| Python library: many profiles at once, async | [many_profiles.py](library/many_profiles.py) | `python examples/library/many_profiles.py` |
| Python library: make, find, copy, reset, delete | [manage_profiles.py](library/manage_profiles.py) | `python examples/library/manage_profiles.py` |
| Browser server: your Playwright script, Python | [connect_playwright.py](server/connect_playwright.py) | `python examples/server/connect_playwright.py` |
| Browser server: your Playwright script, Node | [connect_playwright.mjs](server/connect_playwright.mjs) | `node examples/server/connect_playwright.mjs` |
| Browser server: your Puppeteer script | [connect_puppeteer.mjs](server/connect_puppeteer.mjs) | `node examples/server/connect_puppeteer.mjs` |
| Browser server: open with JSON, come back, close | [open_session.py](server/open_session.py) | `python examples/server/open_session.py` |
| Browser server: browser-use | [agent_browser_use.py](server/agent_browser_use.py) | `python examples/server/agent_browser_use.py` |
| Browser server: Crawl4AI | [crawl_crawl4ai.py](server/crawl_crawl4ai.py) | `python examples/server/crawl_crawl4ai.py` |
| Browser server: Stagehand | [agent_stagehand.mjs](server/agent_stagehand.mjs) | `node examples/server/agent_stagehand.mjs` |
| Docker: a script in an image with ABS | [visit.py](docker/visit.py) | `python examples/docker/visit.py` |

[playwright_mcp.json](server/playwright_mcp.json) is the setting of Playwright MCP for the browser server,
[compose.yaml](docker/compose.yaml) runs the server in Docker, and [Dockerfile](docker/Dockerfile) builds `visit.py`.

- Most scripts open the profile `shop-1`. Make it in the app or run `keep_profile.py` first.
- `profiles.sh`, `retry_proxy.*` and `manage_profiles.py` make their own profiles, `demo-1` and others,
  behind a proxy that does not work. Put your proxy there, or delete the profiles after a look.
- `headless=true` is for profiles on `abs`, on Linux for Google Chrome and Chromium too. On macOS and
  Windows sites can notice that those two have no window: take it out of the address there.
  `headless=virtual` opens a window that nobody sees, on a Linux server.
- The app has a token? Set it for the scripts: `export ANTIDETECT_TOKEN=<token>`.
- There is no example for Selenium. It works only past the filter of the app, and its ChromeDriver adds
  variables such as `cdc_adoQpoasnfa76pfcZLmcfl_Array` to the window of every page.

What a script should and should not do: [docs/agents.md](../docs/agents.md).
