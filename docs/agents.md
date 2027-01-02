# Guide for scripts and agents

This app keeps browser profiles. Every profile has its own cookies, proxy, location and device, and
sites see it as a separate person. This page is enough to write a script that works on its first run.
The app serves it at `http://127.0.0.1:8188/llms-full.txt`, a short page with links at
`http://127.0.0.1:8188/llms.txt`.

## Choose the way in

| Situation | Use |
|---|---|
| You are an agent such as Claude Code, Codex, Cursor or OpenCode | The tools of the app: [Tools for agents](#tools-for-agents) |
| The app runs. Any language | Playwright or Puppeteer over the app: [Connect](#connect) |
| A task in plain words, done by the AI of the app | `POST /api/runs`: [AI tasks](#ai-tasks) |
| Python, and the app does not run | The library `antidetect`: [Python library](#python-library) |

`GET http://127.0.0.1:8188/api/info` answers when the app runs. It names the browsers that are ready
and the one that new profiles get. `antidetect gui --no-show` starts the app without its window.

## Tools for agents

The app is an MCP server with 13 tools. If you have `list_profiles` and `do_steps`, use them and skip the rest of this
page. If not, ask the person to press **AI agents** in the app, or to run the command, and to start you again:

```bash
antidetect connect          # Claude Code, Codex, Cursor, OpenCode and Gemini CLI of this computer
antidetect connect codex    # only one of them: claude, codex, cursor, opencode or gemini
antidetect connect --show   # settings for any other program with MCP, links for Cursor and VS Code
antidetect disconnect       # take it back, it works at once
antidetect doctor           # what is wrong when the tools do not come
```

The app has to run: `antidetect gui --no-show`. From another computer take the address `http://192.0.2.5:8188/mcp` with the
header `X-Token`.

| Task | Tools |
|---|---|
| Profiles | `list_profiles`, `save_profile`, `start_profile`, `stop_profile`, `delete_profile` |
| The open page | `do_steps`, `read_page`, `read_text`, `take_screenshot` |
| The AI of the app does it, in many profiles too | `start_task`, `check_task`, `answer_task` |
| Cookies and history for a new profile | `warm_up` |

`start_profile` with a `url` shows the page, each element has a number: `[4] textbox "Name"`. `do_steps` takes all steps
for it at once and answers with what is new on the page:

```json
{"profile": "shop-1", "steps": [
  {"do": "type", "on": 4, "text": "Ann Lee"},
  {"do": "select", "on": 5, "text": "Madrid"},
  {"do": "click", "on": "Send order"}
]}
```

A captcha, a code or a login is for the person: `{"do": "ask_person", "text": "Solve the captcha"}` gives them the page,
`read_page` then waits until they are done. A site gets only files from the folder where you were started, from the folder
`files` of the app and from the ones that the person has opened in **Settings → For developers**.

For data page by page add `"read_text": true`: the answer then has the words of the page after the steps.

The mouse and the keyboard are those of a person, so ten letters take about 2 s. A script gets the same without MCP:
`GET /api/profiles/shop-1/page` and `POST /api/profiles/shop-1/page/steps` with the `steps` above.

## Connect

Make the profile, a second call changes nothing. Its settings, such as a proxy: [Profiles](#profiles).

```bash
curl -X PUT 127.0.0.1:8188/api/profiles/shop-1
```

One address then starts it, connects to it and closes it after the script. The answer of `PUT` names the
`browser`. On macOS and Windows take `headless=true` out of the address when that is not `abs`: sites can
notice Google Chrome and Chromium without a window there.

Python, `pip install playwright`:

```python
import asyncio
import os

from playwright.async_api import async_playwright

ADDRESS = 'ws://127.0.0.1:8188/cdp/shop-1?start=true&headless=true&stop=true'
HEADERS = {'X-Token': os.environ.get('ANTIDETECT_TOKEN', '')}


async def main():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.connect_over_cdp(
            ADDRESS, headers=HEADERS, timeout=120_000,
        )
        page = await browser.contexts[0].new_page()  # this context has the cookies of the profile
        await page.goto('https://example.com')
        print(await page.title())
        await browser.close()


asyncio.run(main())
```

Node, `npm install playwright`:

```js
import { chromium } from 'playwright';

const address = 'ws://127.0.0.1:8188/cdp/shop-1?start=true&headless=true&stop=true';
const headers = { 'X-Token': process.env.ANTIDETECT_TOKEN ?? '' };

const browser = await chromium.connectOverCDP(address, { headers, timeout: 120_000 });
const page = await browser.contexts()[0].newPage(); // this context has the cookies of the profile
await page.goto('https://example.com');
console.log(await page.title());
await browser.close();
```

Node, `npm install puppeteer-core`:

```js
import puppeteer from 'puppeteer-core';

const browser = await puppeteer.connect({
  browserWSEndpoint: 'ws://127.0.0.1:8188/cdp/shop-1?start=true&headless=true&stop=true',
  headers: { 'X-Token': process.env.ANTIDETECT_TOKEN ?? '' },
  defaultViewport: null, // the window size of the profile
});
const page = await browser.newPage();
await page.goto('https://example.com');
console.log(await page.title());
await browser.disconnect();
```

| Parameter | Meaning |
|---|---|
| `start=true` | Start the profile when it is closed. An open one stays as it is |
| `headless=true` | No window, for profiles on `abs`, on Linux for the other browsers too. `headless=virtual` opens a window on a Linux server that nobody sees |
| `stop=true` | Close the browser when the script ends or crashes. With `start=true` it leaves alone a browser that was open before |
| `raw=true` | No filter: `evaluate` sees the variables of the page, and the page can see the client |

- The browser is in the app: `playwright install` is not needed.
- End a script of Puppeteer with `disconnect()`. Its `close()` closes the browser of the profile, also a
  window that was open before. `close()` of Playwright only disconnects.
- The check of a slow proxy takes up to 45 s, so the timeout is 120 s.
- Encode a name that has spaces or other letters: `urllib.parse.quote(name, safe='')`,
  `encodeURIComponent(name)`.
- `/cdp` without a name makes a new profile and deletes it some seconds after the script. Its settings
  are in the address: `ws://127.0.0.1:8188/cdp?os=windows&headless=true`.
- Selenium does not fit, it has no way through the filter.

## Profiles

`PUT` makes a profile or changes the given fields of an old one. Call it first in every script, the
second call does no harm:

```bash
curl -X PUT 127.0.0.1:8188/api/profiles/shop-1 -H 'content-type: application/json' \
  -d '{"proxy": "socks5://user:pass@203.0.113.10:1080", "tags": ["shop"]}'
```

- The proxy is enough. The timezone, languages and location come from its exit IP, and the app draws a
  device that no other profile has. A Mac can show from one to about ten other models, by its chip:
  further profiles repeat a model with another version of macOS.
- `proxy` also takes a link of a VPN server, such as `vless://` or `trojan://`. The computer needs
  `antidetect tunnel install` once for it.
- `"os": "windows"`, `"macos"` or `"linux"` shows a computer of this kind, only on `abs`.
- `browser` is `abs`, `chrome` or `chromium`. Without it a new profile gets the one from the settings of
  the app, else `abs` when it is installed, else Google Chrome.
- More fields, such as `sticky_session`, `timezone` and `start_urls`:
  [profile fields](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/api.md#profile-fields).
- The answer is the profile: `profile_id`, `name`, `browser`, `tags`, `status`, `error`, `exit_ip` and
  others. `status` is `stopped`, `starting`, `running` or `failed`.
- An open browser keeps its old settings. The answer then has `"needs_restart": true`: call
  `POST /api/profiles/shop-1/stop` before you connect.

| Task | Call |
|---|---|
| Find profiles, the answer is a list | `GET /api/profiles?tag=shop&status=running` |
| See one profile | `GET /api/profiles/shop-1` |
| See what sites see | `GET /api/profiles/shop-1/identity` |
| See why a site asks to log in again | `GET /api/profiles/shop-1/history`, `changes` of the first event |
| Copy it with its tags, without cookies | `POST /api/profiles/shop-1/clone` with `{"name": "shop-2"}` |
| Give its logins to another profile | `GET /api/profiles/shop-1/cookies`, the answer is the body of `PUT /api/profiles/shop-2/cookies` |
| Give it the browsing history of another browser, sites cannot read it | `PUT /api/profiles/shop-1/browsing-history`, the body is the file `History` of Chrome or `places.sqlite` of Firefox. Stop the profile first |
| Give it cookies and history like a cookie robot: it searches Google, reads sites and watches YouTube | `POST /api/profiles/shop-1/warm-up` with `{"minutes": 10, "headless": true}`, then `GET /api/profiles/shop-1/warm-up/wait?timeout_s=900`. Stop the profile first. 10 minutes load about 250 MB through the proxy of the person, `"videos": false` makes it 130 MB |
| Load an extension in it | `PATCH /api/profiles/shop-1` with `{"extension_names": ["sample-wallet"]}`, names from `GET /api/extensions` |
| New visitor: no cookies, other IP and device | `POST /api/profiles/shop-1/reset?new_fingerprint=true` |
| Other device, same cookies | `POST /api/profiles/shop-1/fingerprint/renew` |
| Other IP, same cookies | `POST /api/profiles/shop-1/sticky/renew`. A rotating proxy needs `"sticky_session": true` first |
| Delete it, an open one too | `DELETE /api/profiles/shop-1`. It waits in the trash for 30 days, `POST /api/trash/shop-1/restore` takes it back |

`identity` has `summary`, lines such as `{"title": "Screen", "value": "1920 × 1080"}`, and `fingerprint`
with the `seed` and other values.

A login, a captcha or a code from a phone is work for a person. Open a window and wait until the
person closes it. Then connect as above, the login stays in the profile:

```bash
curl -X POST 127.0.0.1:8188/api/profiles/shop-1/start
curl '127.0.0.1:8188/api/profiles/shop-1/wait?status=stopped&timeout_s=600'
```

In a window a macOS profile on `abs` shows the screen of the computer, without one the screen of its own
device. For a strict site keep the window in the script too: leave `headless=true` out.

## AI tasks

The app has an AI that reads a page, clicks and types in a profile by itself. Give it a step that a script does badly: a
site that you have not seen, a form that changes. It costs money of the person, so take plain Playwright where a selector
is enough. `GET /api/ai` lists the connected AIs. An empty list: ask the person to connect one in **Settings → AI**.

```bash
curl -X POST 127.0.0.1:8188/api/runs -H 'content-type: application/json' -d '{
  "prompt": "Open https://shop.example and tell the price of {product}",
  "profiles": ["shop-1"], "values": {"product": "desk lamp"}}'
RUN_ID=1f3c9a7e  # the run_id of the first answer
curl "127.0.0.1:8188/api/runs/${RUN_ID}/wait?timeout_s=600"
```

The first answer is a list with a `run_id` for each profile, the second one the run: `status`, `result` such as
`{"price": "24.90 €"}`, `reason`, `question`, `files`, `cost_usd`. `made_up` lists what the AI has typed into forms by
itself, as the prompt did not say it: show it to the person.

| `status` | What to do |
|---|---|
| `success` | Take `result`. The app has checked it against the prompt |
| `failed`, `unclear` | Read `reason` and `GET /api/runs/{run_id}/steps`, then make the prompt more exact |
| `asking` | `POST /api/runs/{run_id}/answer` with `{"text": "Yes", "number": 1}`, the `number` of the `question`, then wait again |
| `paused` | The AI needs money or another key, or the start has cost as much as the person allows: tell them. After that `POST /api/runs/{run_id}/continue` |
| `stopped` | Somebody stopped it before its first step. After one it is `unclear` with the `reason` `Stopped` |

- Name the site with its address and say what to write down: *write down the price and the delivery date*.
- Put what changes into `values`, `values_by_profile` has them for each profile. The same prompt is one task, its next
  runs are faster and cheaper.
- Call secrets `{password}`, `{token}` or `{api_key}`. The AI gets only the name, and the app types the value on the site
  of the prompt. Never write a secret into the prompt itself.
- A question about money or a payment is for the person: show it and wait for their answer.
- No payment cards: a number can be typed wrong or reach the AI.
- `POST /api/runs/{run_id}/continue` with `{"text": "Now open the last order"}` goes on after the end.

In Python `AiTasks` waits and answers for you, `pip install antidetect`:

```python
import asyncio

from antidetect import AiTasks

PROFILE = 'shop-1'
PROMPT = 'Open https://example.com and tell the {part} of the page'


async def ask_me(run):
    print(run.question.text, *run.question.answers, sep='\n- ')

    return await asyncio.to_thread(input, 'Your answer: ')


async def main():
    async with AiTasks() as ai:  # the app on this computer, its token comes from ANTIDETECT_TOKEN
        run = await ai.run(
            profile=PROFILE,
            prompt=PROMPT,
            values={'part': 'title'},
            on_question=ask_me,
        )
        print(run.status, run.result, run.reason, f'${run.cost_usd:.4f}')


asyncio.run(main())
```

## Rules

Do:

- Work in `browser.contexts[0]`. A context of `new_context()` has no cookies of the profile.
- Wait for elements, not for time: `page.get_by_role('button', name='Buy').click()` waits by itself.
- Read a page with `page.aria_snapshot(mode='ai')`: a short text where every element has a reference,
  `- button "Buy" [ref=e4]`. Act by it: `page.locator('aria-ref=e4').click()`. Take a new snapshot
  after each change of the page.
- Click a field, then type key by key: `locator.click()`, `locator.press_sequentially(text, delay=80)`,
  in Puppeteer `page.click(selector)`, `page.type(selector, text, { delay: 80 })`. `fill` sets the
  whole text without keys.
- Answer dialogs in a `dialog` listener. The page gets the answer 1–3 s later, as from a person. A
  dialog without a listener closes by itself.
- Answer permission prompts before the page asks:
  `context.grant_permissions(['geolocation'], origin='https://example.com')`. Without a window `abs`
  leaves a prompt open, as a window in which nobody clicks does, and the page waits on. After four
  prompts without an answer Chrome refuses the site for a week. The location comes with the proxy: in a
  profile without one the page gets the error `POSITION_UNAVAILABLE`.
- A page that loads something from `127.0.0.1` or a home network waits for such a prompt too, and `goto`
  times out. Pass `wait_until='domcontentloaded'`, in Node `waitUntil`.
- Open few profiles at a time, three for a start: each one is a whole browser.

Do not:

- Do not call `context.request`, `page.request` or `route.fetch()`. They send the request from the
  script, past the proxy, **with the real IP of the computer**. Send it from the page:
  `page.evaluate('url => fetch(url).then(answer => answer.text())', url)`.
- Do not set a viewport, user agent, locale, timezone, geolocation or headers. The profile has them
  and they fit together. The app ignores a viewport.
- Do not add stealth plugins or scripts that change `navigator`, canvas or WebGL. Sites find such
  changes, and the profile needs none.
- Do not read variables of the page in `evaluate`. It runs in a world of its own that has the document
  and no `window.dataLayer`. Read the answer of the server, `page.expect_response('**/api/items')`, or
  connect with `raw=true` where the site may notice the script.
- Do not click with `element.click()` in `evaluate` or send events by hand: they have
  `isTrusted: false`. `locator.click()` is a real click. `select_option` and `set_input_files` of
  Playwright have this mark too.
- Do not connect to `cdp_url` of a profile, take `connect_url`. Without the filter pages see the client,
  and `page.go_back()` of Playwright waits until its timeout.
- Do not drive one profile with two scripts at the same time.

Good to know: console events have only their text and page errors do not come, a screenshot of the
full page resizes it for a moment. A route does not hear of a picture that the page still has in its
memory, and `headers` in `route.continue_()` change the order of the headers: leave them out.

## Errors

An answer that is not 2xx has `{"detail": "<what happened and what to do>", "code": "<name>"}`. Print
all of it, `detail` of `invalid_request` is a list. The errors of `connect_over_cdp` and of
`puppeteer.connect` have the same text and code, not always in the first line: look for the code in the
whole message.

| `code` | What to do |
|---|---|
| `proxy_failed` | Try again after a pause, then take another proxy |
| `profile_not_found` | Make the profile with `PUT` |
| `profile_not_running` | Add `start=true`, for `/page` call `POST /api/profiles/shop-1/start` first |
| `element_not_found` | The page has changed: read it again with `GET /api/profiles/shop-1/page` |
| `person_has_page` | The person works in the window now: ask again until they are done |
| `agent_disconnected` | The person has taken your access back: stop |
| `task_not_ready` | `detail` says what the AI task lacks: an AI, a value, a browser |
| `needs_restart` | The browser is open with its old proxy: stop the profile, connect again |
| `invalid_request` | `detail` names the wrong field or parameter |
| `bad_proxy`, `bad_identity` | Change the field that `detail` names |
| `no_other_exit` | The proxy has one IP or no `sticky_session`: turn it on or take another proxy |
| `profile_open`, `profile_busy` | Stop the profile, or wait until its AI task, import or warm-up has ended |
| `new_exit` | The profile has lost the proxy that sites know it by: give it one. `"allow_new_exit": true` goes on without it, ask the person first |
| `lost_proxy` | The profile had a proxy before and has none now: give it one. `allow_own_ip=true` in the address shows sites the IP of this computer, ask the person first |
| `own_ip_forbidden` | The settings of the app open no profile without a proxy, no parameter helps: give it a proxy |
| `open_elsewhere` | Another program has the profile open: close it there |
| `browser_missing` | Run `antidetect abs install` or install Google Chrome |
| `tunnel_missing` | Run `antidetect tunnel install`: links like `vless://` need this program |
| `token_required` | Set `ANTIDETECT_TOKEN` to the token of the app. Puppeteer shows only `401` |
| `start_cancelled`, `wait_timeout` | Call again |

```python
import asyncio

from playwright.async_api import Error


async def connect(playwright):
    for pause_s in (0, 5, 20):
        await asyncio.sleep(pause_s)
        try:
            return await playwright.chromium.connect_over_cdp(
                ADDRESS, headers=HEADERS, timeout=120_000,
            )

        except Error as error:
            if 'proxy_failed' not in str(error):
                raise

    raise SystemExit('The proxy does not work')
```

Give the client of the API time: 120 s for `start` and `check`, 360 s for `sticky/renew`.

## Check your script

```python
await page.goto('https://api.ipify.org')
print(await page.inner_text('body'))  # exit_ip of the profile, not the IP of the computer
print(await page.evaluate('[navigator.webdriver, Intl.DateTimeFormat().resolvedOptions().timeZone]'))
```

The last line prints `false` and the timezone of the exit IP. `POST /api/profiles/shop-1/check` opens
a test page in a copy of the profile: its `findings` say what a site would notice, an empty list is
good. `data_center_ip` is a trait of the proxy, not a mistake of the script. Run the script twice: the
second run finds the same profile with its cookies. Some seconds after it
`GET /api/profiles?status=running` is empty.

## Python library

`pip install antidetect` opens the same profiles without the app. The browser is Google Chrome, or
`abs` after `antidetect abs install` on a Mac with Apple silicon, Windows 11 or Linux x64:

```python
import asyncio

from antidetect import AsyncAntidetect


async def main():
    async with AsyncAntidetect(
        profile='shop-1',
        proxy='socks5://user:pass@203.0.113.10:1080',
        humanize=True,  # clicks and types like a person
    ) as context:
        page = await context.new_page()
        await page.goto('https://shop.example/login')
        await page.fill('#email', 'user@example.com')
        await page.click('#next')


asyncio.run(main())
```

Keep `humanize=True` where the script clicks or types: a site sees the path of a mouse, holds and pauses, other ones at
every start. A click takes about 0.8 s and ten letters 2 s, so leave it out of a script that only reads pages. `fill`
types by keys then.

Without asyncio: `with Antidetect(profile='shop-1') as context`. A profile that does not exist is
made, and without `profile` everything is gone at the end. `new_ip=True` takes another exit IP.
`os='windows'` and `device='...'` are only for `abs`. `headless=True` starts without a window. On macOS and
Windows sites can notice that in Google Chrome and Chromium.

`context` is a Patchright context. The rules above hold with two differences: `context.request` goes
through the proxy, and a `dialog` listener answers at once, so wait in it for a second or two. One
profile opens in one place at a time: in the app or in the library.

## More

- [Examples](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/tree/main/examples): a ready
  script for every task and client.
- [Local API](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/api.md). Its
  contract: `http://127.0.0.1:8188/api/openapi.json`.
- [Python library](https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/library.md):
  arguments, profiles in code, content scripts, input like a person.
