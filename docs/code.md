# Use ABS in your code

No key, no account, no counter: `pip install antidetect` is all it takes, and nothing about your runs is sent to us.
The library asks GitHub for ABS and, through your proxy, a public service for the location of its IP.

ABS is the browser of this project, Chromium with [the traits of a real Windows, macOS or Linux PC](abs.md#devices).

| You have | Take |
|---|---|
| A new Python script | [The library](#python): it downloads ABS and opens a page |
| A script on Playwright or Puppeteer, in any language | [`antidetect serve`](#your-own-playwright-or-puppeteer): one line of the script changes |
| A server, a CI job, scripts on several computers | [The Docker image](#docker) |
| browser-use, Crawl4AI, Stagehand, Playwright MCP | [The one line to change](#ai-agents-and-crawlers) |
| A script on Camoufox | [Which argument is which](#move-from-camoufox) |
| Profiles in the window of the app | [The local API](api.md) |

- [Python](#python): [get ABS ahead of time](#get-abs-ahead-of-time), [check it](#check-it)
- [Your own Playwright or Puppeteer](#your-own-playwright-or-puppeteer): [the address](#the-address),
  [sessions with JSON](#sessions-with-json), [limits and access](#limits-and-access)
- [Docker](#docker): [a browser server](#a-browser-server), [an image for your script](#an-image-for-your-script)
- [AI agents and crawlers](#ai-agents-and-crawlers)
- [Move from Camoufox](#move-from-camoufox), [move from Playwright](#move-from-playwright)
- [Other projects](#other-projects)
- [Limits](#limits)

## Python

```bash
pip install antidetect
```

It needs Python 3.11 or newer, with an older one pip says `No matching distribution found`.

```python
import asyncio

from antidetect import AsyncAntidetect


async def main():
    async with AsyncAntidetect(os='windows', headless=True) as context:
        page = await context.new_page()
        await page.goto('https://example.com')
        print(await page.title())


asyncio.run(main())
```

The first start downloads ABS, 115 to 150 MB, checks its SHA-256 and keeps it for the next ones. Programs that start at
once share one download, and a broken one goes on where it stopped.

`context` is a context of Playwright, all its calls work. Every start is another PC. More with an argument:

```python
AsyncAntidetect(proxy='socks5://user:pass@203.0.113.10:1080')   # time zone, language and location of its exit IP
AsyncAntidetect(profile='shop-1')                               # keeps cookies, logins and the PC between runs
AsyncAntidetect(os='windows', seed=1234)                        # the same PC again, without a profile
AsyncAntidetect(humanize=True)                                  # moves the mouse and types like a person
```

All of them are in [the table of arguments](library.md#arguments), and `Antidetect` is the same without `async`.

### Get ABS ahead of time

```bash
antidetect fetch                       # prints the path of the browser, downloads it when it is not here yet
antidetect fetch 159.0.8154.113-5      # another build
```

Only the path goes to stdout, the progress goes to stderr: `CHROME=$(antidetect fetch)` works in a script. A version of
the package belongs to one build of ABS, and `fetch` takes that one. To pin both, pin the package:
`antidetect==<version>`. To pin ABS alone: `AsyncAntidetect(abs_version='159.0.8154.113-5')`.

| Variable | Does |
|---|---|
| `ANTIDETECT_ABS_HOME` | Folder of the builds. Default: `~/.antidetect-browser-solution/abs` |
| `ANTIDETECT_ABS_DOWNLOADS` | Mirror of the releases for a network without GitHub: `https://files.example/abs` has `abs-<version>/abs-<version>-linux-x64.tar.xz` and `abs-<version>/SHA256SUMS` |
| `HTTPS_PROXY`, `ALL_PROXY`, `NO_PROXY` | Proxy of a company network for the download, `http://` or `socks5://` |
| `SSL_CERT_FILE` | Certificates of a company network that opens TLS |
| `ANTIDETECT_HOME` | Folder of the saved profiles |

ABS runs on macOS with Apple silicon, on Windows 11 and on Linux x64. On another system the library says so and names
what works there: `browser='chrome'` takes Google Chrome.

### Check it

```bash
antidetect doctor --os windows --proxy 'socks5://user:pass@203.0.113.10:1080'
```

`doctor` looks for ABS, starts it, opens a page of its own and compares what the page sees with the PC that it should
show: system, graphics card, screen, time zone, languages, WebRTC. It says what to do about each problem and ends with
code 1 when something is broken. `--json` prints the same for a program. Where the app has been open it also checks the way
of [AI agents](api.md) to the profiles.

## Your own Playwright or Puppeteer

```bash
pip install antidetect
antidetect serve
```

The server is a program in Python, and npm has no package of it. For a script in Node, Java or .NET take Python 3.11 or
newer for these two commands, or [the Docker image](#docker).

The server gives a browser to every connection and closes it with the connection. One line of the script changes, the
rest stays, and so does the version of Playwright that you have:

```python
# Was: browser = await playwright.chromium.launch()
browser = await playwright.chromium.connect_over_cdp('http://127.0.0.1:9222?os=windows')
```

```js
// Was: const browser = await chromium.launch();
const browser = await chromium.connectOverCDP('http://127.0.0.1:9222?os=windows');
```

```js
// Was: const browser = await puppeteer.launch();
const browser = await puppeteer.connect({
  browserWSEndpoint: 'ws://127.0.0.1:9222/cdp?os=windows',
  defaultViewport: null,
});
```

```java
// Was: Browser browser = playwright.chromium().launch();
Browser browser = playwright.chromium().connectOverCDP("http://127.0.0.1:9222?os=windows");
```

```csharp
// Was: var browser = await playwright.Chromium.LaunchAsync();
var browser = await playwright.Chromium.ConnectOverCDPAsync("http://127.0.0.1:9222?os=windows");
```

Whole scripts: [Python](../examples/server/connect_playwright.py), [Node](../examples/server/connect_playwright.mjs),
[Puppeteer](../examples/server/connect_puppeteer.mjs). Checked on 29.12.2026 with Playwright 1.66.1 for Python and Node
and Puppeteer 26.3.0. The lines for Java and .NET are the same call of Playwright, not run yet.

There are no launch options to copy into `launch()`: the PC of a profile is a file that ABS reads at the start, a proxy
with a password needs a relay beside the browser, and the commands of a plain Playwright leave traces in the page. The
server does all three. [What its filter changes for a script](api.md#cdp-relay).

### The address

`http://127.0.0.1:9222?…` for Playwright, `ws://127.0.0.1:9222/cdp?…` for everything else. After the `?`:

| Parameter | Does |
|---|---|
| `os` | `windows`, `macos` or `linux`. Default: the system of the server |
| `proxy` | [Any format](app.md#proxy-formats), URL-encoded: `socks5%3A%2F%2Fuser%3Apass%40203.0.113.10%3A1080`. Sets the time zone, the languages and the location too |
| `profile` | Name of a profile that stays, made on its first use, or one of the app. Its cookies are in `browser.contexts[0]`, not in a page of `browser.new_page()` |
| `headless` | `true` (default), `virtual`: a window on a screen that nobody sees, on Linux, `false`: a window |
| `timezone`, `language`, `device`, `seed` and others | [The fields of a profile](api.md#profile-fields) |
| `token` | The token of the server. The `X-Token` header does the same and stays out of logs |
| `raw` | `true`: [no filter](api.md#cdp-relay), sites can see Playwright |

A wrong parameter, a proxy that does not work and a full server refuse the connection, and the error of Playwright has
the reason.

### Sessions with JSON

`POST /api/sessions` opens a browser before anyone connects. The password of a proxy stays out of the address, the
answer names the exit IP, and a script can leave and come back:

```bash
curl -X POST http://127.0.0.1:9222/api/sessions -H 'Content-Type: application/json' \
  -d '{"os": "windows", "proxy": "socks5://user:pass@203.0.113.10:1080"}'
```

```json
{"session_id": "3f9a1c2e", "cdp_url": "ws://127.0.0.1:9222/cdp/3f9a1c2e", "exit": {"ip": "203.0.113.10", "...": "..."}}
```

Connect to `cdp_url` as often as you like. `DELETE /api/sessions/3f9a1c2e` closes the browser, `GET /api/sessions` lists
the open ones, `GET /api/openapi.json` describes the requests for a generator of clients.
[Example](../examples/server/open_session.py).

### Limits and access

| Option of `antidetect serve` | Does |
|---|---|
| `--max-sessions 10` | Browsers at once. One more waits for a free place for 20 seconds, then gets error 429 |
| `--idle-timeout 300` | Seconds until a browser closes that a script has opened with JSON and left |
| `--max-minutes 30` | Closes any browser after this time. Default: never |
| `--host 0.0.0.0`, `--port 9222` | Default: only this computer, in a container every one |
| `--token` or `ANTIDETECT_TOKEN` | Password of the server |

- Only this computer reaches the server at first, and no web page: a site that you open could try. With `--host` for
  others the server has a token in any case, without one of yours it makes one up and prints the address with it.
- The connection is not encrypted. Between computers put it behind nginx or Caddy with TLS, or use a tunnel:
  `ssh -L 9222:127.0.0.1:9222 server`.
- A client that dies without a word loses its browser after a minute.
- Without the token the server answers 401 to everything but `/health`: 200, or 503 when ABS is missing. Playwright
  shows a wrong token as `Unexpected status 401`.
- **Who has the token has the browsers.** They open the saved profiles with all logins, and sites inside your network.
  Give it only to people who may do that.
- A server for others keeps its own files to itself. `file://`, the `chrome://` pages and `localhost` do not open, a
  command that names a file of the server gets an error, and downloads go into the folder of the profile. Uploads of
  Playwright work, it sends the contents of your file, up to 50 MB. `uploadFile()` of Puppeteer sends a path and does not.
- It is a closed door, not a sandbox: run such a server in Docker or as a user that sees nothing else.
- A server for this computer alone has no such door, with a token and behind a tunnel or nginx too: who has its token
  reads and writes the files that its user can.
- The log has a line for every start and end with the client, the profile, the seconds and the reason. Tokens and
  passwords of proxies never get into it.

A browser starts in 1 to 2 seconds and takes up to 430 MB of memory. Ten at once started in 2 to 5 seconds and took
4.3 GB together, on a Mac with an M chip that had other work to do.

## Docker

**On a Mac skip Docker** and run [the server itself](#your-own-playwright-or-puppeteer): the image is for amd64 alone.

### A browser server

```bash
docker run -d --name browsers -p 127.0.0.1:9222:9222 -e ANTIDETECT_TOKEN=change-me \
  ghcr.io/maestroofautomation/antidetect-browser-solution:server
```

Scripts connect to `http://127.0.0.1:9222?os=windows&token=change-me`. Without `ANTIDETECT_TOKEN` the server makes one up:
`docker logs browsers` has the address. [compose.yaml](../examples/docker/compose.yaml) adds a health check, a volume for
saved profiles and a restart.

`:server` is the image of the last version, and `:server-<version>` always stays on one. You can also build the image
from the sources. It gets the same name here, so all commands and examples of this page take it:

```bash
git clone https://github.com/MaestroOfAutomation/AntidetectBrowserSolution
cd AntidetectBrowserSolution
docker build --platform linux/amd64 -f server.Dockerfile \
  -t ghcr.io/maestroofautomation/antidetect-browser-solution:server .
```

- The image has ABS, the fonts of Ubuntu and the library, no Google Chrome and no window of the app: a download of 620
  MB. The [image of the app](app.md#docker) has all of them, 1.06 GB.
- It runs as a user without rights, needs no `--shm-size` and no `--privileged`. The browser has no sandbox of its own
  there, as Docker does not let it make one: the container is the wall, so mount only what the browsers may see.
- Take `os=windows`: a Linux PC with real Chrome plays protected video, and this image cannot, as Google does not let
  others share its module. A Windows PC brings its own fonts.
- The clock of a container is UTC. A browser with a proxy has the time zone of its exit IP. For browsers without one set
  the time zone of the server's IP: `-e TZ=Europe/Berlin`.
- A [link of a VPN server](app.md#links-of-your-own-vpn-server) in `proxy` needs Mihomo:
  `docker exec browsers antidetect tunnel install`. It goes to `/data` and stays there with a volume.
- The licenses are in `/usr/share/doc/antidetect`: of the library, of ABS, of Chromium and everything inside it.
- Saved profiles are in `/data`: `-v profiles:/data`. Stop with `docker stop -t 60 browsers`, Docker kills the browsers
  after 10 seconds otherwise.

ABS has no build for Linux on ARM. With `--platform linux/amd64` the image works in emulation on a Mac and on an ARM
server, where a start took 10 to 25 seconds.

### An image for your script

```dockerfile
FROM ghcr.io/maestroofautomation/antidetect-browser-solution:server
COPY visit.py ./
CMD ["python", "visit.py"]
```

The [script](../examples/docker/visit.py) is the one from [above](#python): the library finds ABS in the image and
downloads nothing. Without a Dockerfile of your own:

```bash
docker run --rm -v ./visit.py:/app/visit.py ghcr.io/maestroofautomation/antidetect-browser-solution:server python visit.py
docker run --rm ghcr.io/maestroofautomation/antidetect-browser-solution:server antidetect doctor --os windows
```

Keep an image with ABS in a private registry: ABS is free for any use, but only this project
[gives out copies of it](../readme.md#license).

In an image of your own: install the libraries and fonts [of Chrome](abs.md#install-on-linux), then
`RUN pip install antidetect && antidetect fetch`, and set `ANTIDETECT_NO_SANDBOX=1`, as Docker lets no browser make its
sandbox.

## AI agents and crawlers

Start `antidetect serve`, then change one line. The browser goes through the filter of the server, so sites see less of
the tool than on its own port of Chrome.

| Tool | Was | Is | Checked |
|---|---|---|---|
| [browser-use](../examples/server/agent_browser_use.py) | `Browser('chromium')` | `Browser(cdp_url='http://127.0.0.1:9222?os=windows')` | 29.12.2026, version 1.0.12, a whole run with a fake model |
| [Crawl4AI](../examples/server/crawl_crawl4ai.py) | `BrowserConfig()` | `BrowserConfig(cdp_url='http://127.0.0.1:9222?os=windows')` | 29.12.2026, version 0.9.7 |
| [Playwright MCP](../examples/server/playwright_mcp.json) | `npx @playwright/mcp` | `npx @playwright/mcp --cdp-endpoint 'http://127.0.0.1:9222?os=windows'` | 29.12.2026, version 0.0.88 |
| [Stagehand](../examples/server/agent_stagehand.mjs) | `localBrowser.launch()` | `localBrowser.connect({ cdpUrl: session.cdp_url })` | 29.12.2026, version 4.5.0, without `act` and `extract`: they need a paid model |
| [Puppeteer](../examples/server/connect_puppeteer.mjs) | `puppeteer.launch()` | `puppeteer.connect({ browserWSEndpoint: 'ws://127.0.0.1:9222/cdp?os=windows' })` | 29.12.2026, version 26.3.0 |

- Stagehand puts an extension into the browser, and the extension connects to the server too. So it needs a token and a
  [session](#sessions-with-json), and the server on the same computer.
- Add `&profile=assistant` for an agent that should stay logged in.
- The app has an [AI of its own](app.md) that works in the tabs of your profiles, and scripts can
  [give it tasks](library.md#ai-tasks).

## Move from Camoufox

Camoufox has the name Camoucat now. It is Firefox and ABS is Chromium, so selectors and calls of Playwright stay, and
what a script does with Firefox alone goes away. Change the import and start: the error names each argument that ABS does
not take, and what to write instead.

```python
# Was: from camoufox.async_api import AsyncCamoufox
from antidetect import AsyncAntidetect

# Was: async with AsyncCamoufox(headless=True, geoip=True, proxy=proxy, humanize=True) as browser:
async with AsyncAntidetect(headless=True, proxy=proxy, humanize=True) as context:
    page = await context.new_page()  # was: browser.new_page()
```

| Camoufox | ABS |
|---|---|
| `headless`, `proxy`, `os`, `humanize`, `window` | The same names. `proxy=` takes the dict of Playwright and a plain string. `os=` shows Windows, macOS and Linux [with a few limits](abs.md#limits) and needs no other plan |
| `geoip=True` | Always on with a proxy, without an extra package. `timezone=` and `language=` win over it |
| `locale='de-DE'` | `language='de-DE'` |
| `persistent_context=True, user_data_dir='…'` | `profile='shop-1'`: also keeps the PC. `user_data_dir=` works too |
| `block_webrtc=True` | `webrtc='disabled'`. The default already sends no address past the proxy |
| `addons=['…']` | `extension_names=['…']`, extensions of Chrome |
| `fingerprint`, `webgl_config`, `screen` | `device='windows-rtx-3060'` or `seed=1234`: one PC with everything that belongs to it |
| `config={…}` | `fingerprint_config={…}` with [other keys](library.md#arguments) |
| `executable_path`, `browser` | `abs_version='159.0.8154.113-5'` |
| `args`, `firefox_user_prefs`, `block_images`, `fonts`, `custom_fonts_only` | None: each one makes a PC that nobody has |
| `page.evaluate('mw:…')` | `page.evaluate(…, isolated_context=False)` |
| `AsyncNewBrowser`, `AsyncNewContext` | One `AsyncAntidetect` per person: each has its own proxy, PC and cookies |
| `python -m camoufox fetch`, `path` | `antidetect fetch` does both |
| `python -m camoufox server` | `antidetect serve`: every client gets a browser of its own, with any version of Playwright |

## Move from Playwright

Two ways, and both keep the calls of Playwright:

- **One line, any language**: [`antidetect serve`](#your-own-playwright-or-puppeteer).
- **Without a server, Python**: `async with AsyncAntidetect(os='windows', headless=True) as context`. Take
  `context.new_page()` instead of `browser.new_page()`.

Leave out `user_agent`, `viewport`, `locale`, `timezone_id`, `extra_http_headers` and stealth plugins: the PC has all of
that, and a second opinion gives it away. Take `page.evaluate` with `fetch` instead of `page.request`: that one sends the
request from the script, past the proxy.

## Other projects

What their own pages say, read on 29.12.2026:

- [Camoucat](https://github.com/daijro/camoucat), before that Camoufox: an open Firefox. Another system than the one of the
  computer needs its Pro plan or the switch `i_know_what_im_doing`, and the launcher sends
  [counts of passed and blocked checks](https://github.com/CamouBrowser/camoucore/blob/main/python/camoucat/docs/README.md#telemetry),
  `telemetry=False` turns that off.
- [CloakBrowser](https://github.com/CloakHQ/CloakBrowser): Chromium. Every launch needs a license key, the free one takes
  an email and gives one browser at a time.
- [Patchright](https://github.com/Kaliiiiiiiiii-Vinyzu/patchright-python): Playwright with fewer traces, on the Chrome of
  your computer and with its traits. This library is built on it.
- [nodriver](https://github.com/ultrafunkamsterdam/nodriver) drives the Chrome of your computer without Playwright.
- [fingerprint-chromium](https://github.com/adryfish/fingerprint-chromium) and
  [BotBrowser](https://github.com/botswin/BotBrowser): Chromium that you download and start with switches of your own.
  Profiles for BotBrowser 150 and newer come with a subscription or on request.

ABS is not open source as a whole: the library, the server and the images are, [the patches of ABS are not](abs.md).

## Limits

- No browser passes everywhere. The IP decides more than the browser: [what we measured](benchmarks.md).
- A Linux server has no graphics card. ABS draws WebGL on the processor, and a site that measures the speed can tell.
- On Linux take Windows or Linux PCs, sites see through a Mac there. [More limits of ABS](abs.md#limits).
- Without the filter of the server or the library, on a plain CDP port, sites see Playwright.
- [`humanize`](library.md#input-like-a-person) is a part of the Python library. A script that drives the server clicks and
  types as Playwright does.
- Downloads of a script that drives the server stay on the computer of the server: read a file in the page with
  `fetch()` instead.
- Selenium does not work with the server: its ChromeDriver adds variables of its own to every page.
