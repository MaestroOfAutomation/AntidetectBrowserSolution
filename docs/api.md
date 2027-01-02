# Local API

Scripts in any language make, open and drive the profiles of the app. It answers on
`http://127.0.0.1:8188` while it runs.

## First script

1. [Install the app](../readme.md#install) and start it: `antidetect gui`, or
   `antidetect gui --no-show` without its window, or the [Docker image](app.md#docker).
2. Run `antidetect abs install` once, the Docker image has it done. New profiles are then on `abs`, the browser of this
   project. Without it, and on a Mac with Intel or a Linux with ARM, they are on your Google Chrome.
3. Install a client: `pip install playwright requests`. Skip `playwright install`, the browser comes
   from the app.
4. Run this:

```python
import asyncio

import requests
from playwright.async_api import async_playwright


async def main():
    async with async_playwright() as playwright:
        # Opens the profile without a window, closes it after the script. On macOS and Windows take
        # headless=true out when the profile is not on ABS: sites can notice the missing window.
        browser = await playwright.chromium.connect_over_cdp(
            'ws://127.0.0.1:8188/cdp/shop-1?start=true&headless=true&stop=true',
            timeout=120_000,
        )
        page = await browser.contexts[0].new_page()
        await page.goto('https://example.com')
        print(await page.title())  # Example Domain
        await browser.close()


# Makes the profile on the first run, finds it on the next ones.
requests.put('http://127.0.0.1:8188/api/profiles/shop-1', json={}).raise_for_status()
asyncio.run(main())
```

The profile keeps its cookies and logins for the next run. To give it a proxy and a Windows
computer, send them in the first call:

```python
json={'proxy': 'socks5://user:pass@203.0.113.10:1080', 'os': 'windows'}
```

The time zone, languages and location then follow the exit IP of the proxy, and the app draws a
device that no other profile has, as long as there is one: a Mac has from one to about ten other
models to show, by its chip. After them a model comes again with another version of macOS or another
Dock. `os` needs `abs`, which runs on a Mac with Apple silicon, on Windows 11 and on Linux x64. On Windows take `windows`: sites
see through the other two there.

An agent writes the script for you? Give it `http://127.0.0.1:8188/llms.txt`: the running app serves a short
page there with links, its [guide](agents.md) is at `/llms-full.txt`. Ready scripts for each task, in Python, Node and bash, are in
[examples](../examples/README.md).

**Recipes:** [make or find a profile](#make-a-profile-or-find-it) ·
[choose a device](#choose-the-device) · [open it](#open-a-profile) ·
[change, copy, delete](#find-change-copy-delete) · [visit once](#visit-once-as-a-new-computer) ·
[let a person sign in](#let-a-person-sign-in) · [new IP](#take-a-new-ip) ·
[new visitor](#become-a-new-visitor) · [many at once](#open-many-profiles) ·
[give a task to an AI](#let-an-ai-do-a-task) ·
[proxies](#add-and-check-proxies) · [what sites see](#see-what-sites-see) ·
[what sites saw](#see-what-sites-saw) · [cookies](#move-cookies) ·
[browsing history](#import-browsing-history) ·
[profiles from a table](#import-profiles-from-a-table) · [warm up](#warm-up-a-profile) ·
[read a page as text](#read-a-page-as-text) · [try again](#try-again-after-an-error) ·
[token](#use-a-token-or-another-computer)

**Reference:** [endpoints](#endpoints) · [fields](#profile-fields) · [profile](#the-profile) ·
[CDP relay](#cdp-relay) · [proxy](#the-proxy) · [reset](#reset) ·
[sticky session](#sticky-session-experimental) · [errors](#errors) · [access](#access) ·
[limits](#limits) · [`openapi.json`](openapi.json), which the app serves at `GET /api/openapi.json`

## Recipes

The recipes use this function. Put it at the top of a script:

```python
import os

import requests

HOST = '127.0.0.1:8188'
HEADERS = {'X-Token': os.environ.get('ANTIDETECT_TOKEN', '')}


def call(method, path, timeout=240, **options):
    """Call the app and return its answer, stop the script with the reason of a refusal."""
    answer = requests.request(
        method, f'http://{HOST}/api{path}', headers=HEADERS, timeout=timeout, **options,
    )
    if not answer.ok:
        raise SystemExit(answer.text)

    return answer.json()
```

A refusal then reads `{"detail":"No profile shop-9: GET /api/profiles lists all, PUT
/api/profiles/<name> makes one","code":"profile_not_found"}`. `raise_for_status()` alone hides this
text. The same in Node 18 and later:

```js
const HOST = '127.0.0.1:8188';
const headers = {
  'content-type': 'application/json',
  'X-Token': process.env.ANTIDETECT_TOKEN ?? '',
};

async function call(method, path, body) {
  const answer = await fetch(`http://${HOST}/api${path}`, {
    method,
    headers,
    body: JSON.stringify(body),
  });
  if (!answer.ok) throw new Error(await answer.text());

  return answer.json();
}

const profile = await call('PUT', '/profiles/shop-1', { tags: ['shop'] });
```

And with curl:

```bash
curl -X PUT 127.0.0.1:8188/api/profiles/shop-1 -H 'content-type: application/json' \
  -d '{"tags": ["shop"]}'
```

`cmd.exe` of Windows takes no single quotes: write `-d "{\"tags\": [\"shop\"]}"` there.

### Make a profile or find it

```python
profile = call('PUT', '/profiles/shop-1', json={
    'proxy': 'socks5://user:pass@203.0.113.10:1080',
    'tags': ['shop'],
})
print(profile['profile_id'], profile['status'])  # 3f9a1c2e stopped
```

`PUT` makes the profile, or gives the old one these [fields](#profile-fields) and keeps the others. A
script can send it on each run. Without a body it makes a profile with the settings of the app, and
leaves an old one as it is. `POST /api/profiles` only makes: a name that is taken is an error.

An open browser takes a change when it starts again. `needs_restart` in the answer tells about that:

```python
if profile['needs_restart']:
    call('POST', '/profiles/shop-1/stop')
```

The `profile_id` works in place of the name everywhere. Encode a name with spaces or other letters:
`urllib.parse.quote(name, safe='')`, in JavaScript `encodeURIComponent(name)`. A profile with `/` in its name
answers under `/api` only to its `profile_id`.

### Choose the device

```python
call('PUT', '/profiles/shop-1', json={'os': 'windows'})
call('PUT', '/profiles/shop-2', json={'device': 'windows-rtx-3060'})
```

`os` is `windows`, `macos` or `linux`, and each profile gets another computer of this kind.
`GET /api/devices?os=windows` lists the names for `device`. Both need the browser `abs`, and a profile
with them gets it by itself. Google Chrome and Chromium show the real computer.

A new profile without `os`, `device` and `browser` gets the browser picked in Settings. When none is
picked, it is `abs` if it is installed, else Google Chrome, or Chromium without it. For Google Chrome
in any case send `{"browser": "chrome"}`, or pick it in Settings for all new profiles. The answer has
the `browser` of the profile, and it never changes by itself.

`GET /api/info` names the browser of new profiles in `default_browser`, and which ones are ready:

```json
{
  "version": "3.0.1",
  "browsers": [
    {"browser": "chrome", "is_ready": true, "version": "159.0.8154.110", "problem": null},
    {"browser": "chromium", "is_ready": true, "version": "156.0.8078.4", "problem": null},
    {
      "browser": "abs",
      "is_ready": false,
      "version": null,
      "problem": "ABS is not downloaded: get it in Settings or run antidetect abs install"
    }
  ],
  "default_browser": "chrome"
}
```

### Open a profile

One address opens a closed profile, connects to it and closes it after the script:

```
ws://127.0.0.1:8188/cdp/shop-1?start=true&headless=true&stop=true
```

| Parameter | Meaning |
|---|---|
| `start=true` | Open the profile when it is closed. An open one stays as it is. |
| `headless=true` | Without a window. Good for profiles on `abs`, on Linux for Google Chrome and Chromium too. On macOS and Windows sites can [notice](library.md#google-chrome-and-chromium-without-a-window) that those two have no window. `headless=virtual` opens a window that nobody sees, on Linux with Xvfb. A machine without a display, such as the Docker image, does that by itself: leave `headless` out there. |
| `stop=true` | Close the browser when the script leaves, also after a crash. With `start=true` a browser that was open before stays open. |
| `allow_own_ip=true` | Open the profile also when it has lost its proxy: sites see the IP of the computer then. |

Playwright for Node:

```js
import { chromium } from 'playwright';

const browser = await chromium.connectOverCDP(
  'ws://127.0.0.1:8188/cdp/shop-1?start=true&headless=true&stop=true',
  { timeout: 120_000 },
);
const page = await browser.contexts()[0].newPage();
await page.goto('https://example.com');
console.log(await page.title());
await browser.close();
```

Puppeteer:

```js
import puppeteer from 'puppeteer-core';

const browser = await puppeteer.connect({
  browserWSEndpoint: 'ws://127.0.0.1:8188/cdp/shop-1?start=true&headless=true&stop=true',
  defaultViewport: null, // the window size of the profile
});
const page = await browser.newPage();
await page.goto('https://example.com');
console.log(await page.title());
await browser.disconnect();
```

- Set the timeout: Playwright gives up after 30 seconds, and the check of a slow proxy takes up to 45.
- Work in `browser.contexts[0]`. It has the cookies of the profile, a context of `new_context()` has
  none.
- To keep the browser open after the script, leave `stop=true` out. `browser.close()` of Playwright
  only disconnects. That of Puppeteer closes the browser, also one that was open before: end with
  `disconnect()`.
- With `stop=true` the profile is `running` for 1–2 seconds more after the script. You can open or
  delete it at once.
- A browser that this address opens starts with the `start_urls` of the profile. It neither loads nor
  changes the tabs that the app has saved.
- `POST /api/profiles/shop-1/start?headless=true` opens the profile without a client, with its saved
  tabs, as the app does. Its answer has the address to connect to in `connect_url`.

What changes for a script behind this address: [CDP relay](#cdp-relay).

### Find, change, copy, delete

```python
for profile in call('GET', '/profiles', params={'tag': 'shop', 'status': 'stopped'}):
    print(profile['name'], profile['proxy'])

call('PATCH', '/profiles/shop-1', json={'timezone': 'Europe/Paris', 'notes': 'warm'})
call('POST', '/profiles/shop-1/clone', json={'name': 'shop-1-copy'})
call('DELETE', '/profiles/shop-1-copy')

for profile in call('GET', '/profiles', params={'tag': 'old'}):
    call('DELETE', f'/profiles/{profile["profile_id"]}')
```

- `tag` can repeat, a profile then has all of them. `status` is `stopped`, `starting`, `running` or
  `failed`.
- `PATCH` changes the given fields of a profile that exists. `null` takes `proxy`, `os`, `device`,
  `timezone`, `language` and `window` back to automatic.
- A copy has the settings and the proxy, another device, no cookies.
- `DELETE` closes the browser and moves the profile into the trash. There it waits for 30 days with
  its cookies and logins, its name and its port of the proxy are free at once. `DELETE …?forever=true`
  deletes it at once, nothing brings it back then. An AI task that works or waits in the profile ends
  with the `reason` `The profile was deleted`.

```python
call('POST', '/trash/shop-1-copy/restore')   # take it back, by its name or old profile_id
call('POST', '/trash/empty')                 # delete all of the trash for good
```

- The answer of `restore` has the `profile`, and in `changes` what it could not keep: another name when
  a new profile has the old one, another port of the proxy, a deleted proxy or extension.

### Visit once as a new computer

`/cdp` without a name makes a profile for one script. It vanishes with its cookies 2–3 seconds after
the script leaves or crashes, and so does a proxy that only it had:

```python
import asyncio
from urllib.parse import urlencode

from playwright.async_api import async_playwright

FIELDS = urlencode({
    'os': 'windows',
    'proxy': 'socks5://user:pass@203.0.113.10:1080',
    'headless': 'true',
})


async def main():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.connect_over_cdp(
            f'ws://{HOST}/cdp?{FIELDS}', headers=HEADERS, timeout=120_000,
        )
        page = await browser.contexts[0].new_page()
        await page.goto('https://example.com')
        await page.screenshot(path='example.png')
        await browser.close()


asyncio.run(main())
```

The address takes the [fields](#profile-fields) of a profile, except `window` and
`fingerprint_config`. `POST /api/profiles` with `"throwaway": true` takes all of them, and keeps the
login of the proxy out of the address: connect to `/cdp/<profile_id>?start=true` after it. To keep
such a profile, give it a name: `PATCH /api/profiles/<profile_id>` with `{"name": "shop-1"}`.

### Let a person sign in

A login, a captcha or a code from a phone is work for a person. Open the page in a window, wait until
the person closes it, then go on without a window:

```python
import asyncio

from playwright.async_api import async_playwright


async def main():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.connect_over_cdp(
            f'ws://{HOST}/cdp/shop-1?start=true', headers=HEADERS, timeout=120_000,
        )
        page = await browser.contexts[0].new_page()
        await page.goto('https://example.com')
        await browser.close()  # only disconnects, the window stays
        print('Sign in and close the window')
        call('GET', '/profiles/shop-1/wait?status=stopped&timeout_s=600', timeout=660)

        browser = await playwright.chromium.connect_over_cdp(
            f'ws://{HOST}/cdp/shop-1?start=true&headless=true&stop=true',
            headers=HEADERS,
            timeout=120_000,
        )
        print(await browser.contexts[0].cookies('https://example.com'))
        await browser.close()


asyncio.run(main())
```

`wait` answers as soon as the profile has one of the states, `?status=running&status=failed` for a
start. After `timeout_s` it answers with the error `wait_timeout`: call it again. It is 60 without a
value and at most 3600. `fetch` of Node gives up after 5 minutes, so ask for less there.

### Take a new IP

| Proxy | Call |
|---|---|
| Rotating, with session ids or a range of ports | `POST /api/profiles/shop-1/sticky/renew` |
| Mobile, with a link that changes the IP | `POST /api/proxies/{proxy_id}/rotate`, for all its profiles at once |
| One IP | Another proxy: `PATCH /api/profiles/shop-1` with `{"proxy": "…"}` |

```python
call('POST', '/profiles/shop-1/stop')
call('PATCH', '/profiles/shop-1/sticky', json={'enabled': True})  # needed once, not for ports
status = call('POST', '/profiles/shop-1/sticky/renew', timeout=360)
print(status['current_exit']['ip'], status['current_exit']['country_code'])  # 203.0.113.42 DE
```

For a mobile proxy the app opens its link and waits until the IP is another one:

```python
call('PUT', '/profiles/shop-1', json={
    'proxy': '203.0.113.12:8080:user:pass[https://provider.example/rotate?key=1]',
})
proxy_id = call('GET', '/profiles/shop-1')['proxy_id']
proxy = call('POST', f'/proxies/{proxy_id}/rotate', timeout=360)
print(proxy['check']['ip'])  # 203.0.113.43
```

Cookies stay. An open browser keeps its old IP, so stop it before. An IP of another country also
changes the time zone and the language of the profile.

The app knows the logins of [36 providers](#sticky-session-experimental). For another one tell it once
where the session id goes: `json={'enabled': True, 'template': '{user}-session-{session}'}`. A proxy
that has no other IP answers with the error `no_other_exit`.

### Become a new visitor

```python
reset = call('POST', '/profiles/shop-1/reset?new_fingerprint=true')
print(reset['text'])  # New exit IP at the next start: a new session of http://203.0.113.10:7777.
if not reset['is_new']:
    call('PATCH', '/profiles/shop-1', json={'proxy': 'socks5://user:pass@203.0.113.11:1080'})
```

This closes the browser, deletes its cookies, logins and tabs, and draws another device. The IP
changes too where the proxy can do it. `is_new` is `false` for a proxy with one IP: give the profile
another one, because sites link visitors by the IP.

For another device with the same cookies call `POST /api/profiles/shop-1/fingerprint/renew`. A site
that knows the login then sees a new computer.

### Open many profiles

```python
import asyncio

from playwright.async_api import async_playwright

NAMES = [f'shop-{number}' for number in range(1, 11)]


async def visit(playwright, places, name):
    async with places:
        browser = await playwright.chromium.connect_over_cdp(
            f'ws://{HOST}/cdp/{name}?start=true&headless=true&stop=true',
            headers=HEADERS,
            timeout=120_000,
        )
        try:
            page = await browser.contexts[0].new_page()
            await page.goto('https://example.com')
            return await page.title()

        finally:
            await browser.close()


async def main():
    places = asyncio.Semaphore(3)  # browsers at a time
    async with async_playwright() as playwright:
        titles = await asyncio.gather(
            *[visit(playwright, places, name) for name in NAMES],
            return_exceptions=True,  # an error of one profile does not stop the others
        )
    for name, title in zip(NAMES, titles):
        print(name, title)


for name in NAMES:
    call('PUT', f'/profiles/{name}', json={'tags': ['batch']})
asyncio.run(main())
```

Every open profile is a whole browser. Start with three at a time and add more while the computer has
memory. `"lean": true` in the fields of a profile takes less of it.

### Let an AI do a task

The app has [AI automation](app.md#ai-automation): an AI reads the page, clicks and types in the browser of a profile. A
person connects the AI once in **Settings → AI**. Then a script gives it tasks in plain words:

```python
runs = call('POST', '/runs', json={
    'prompt': 'Open https://shop.example and tell the price of {product}',
    'profiles': ['shop-1', 'shop-2'],
    'values': {'product': 'desk lamp'},
})
for run in runs:
    run = call('GET', f'/runs/{run["run_id"]}/wait', params={'timeout_s': 600}, timeout=620)
    print(run['profile'], run['status'], run['result'] or run['reason'])
```

`wait` answers when the run has ended or needs somebody:

| `status` | Meaning | What to do |
|---|---|---|
| `success` | The app has checked the result against the task | Take `result` and `files` |
| `failed`, `unclear` | The task is not done, or the app cannot tell | Read `reason`, then `GET /api/runs/{run_id}/steps` |
| `stopped` | Somebody stopped it before its first step. After one it is `unclear` with the `reason` `Stopped` | |
| `asking` | `question` has a text, sometimes with ready answers | `POST /api/runs/{run_id}/answer` with the `number` of the question, then wait again |
| `paused` | The AI has no money or refuses its key, or the start has cost as much as the person allows it: `reason` says which | A person looks at it, then `POST /api/runs/{run_id}/continue` or **Go on** in the window |
| `waiting`, `running` | It goes on by itself | Wait |

- **Put what changes into `values`,** also for one profile: `values_by_profile` has them for each. The same `prompt` is
  one task in the window, and its next runs repeat the way of the last good one. That is faster and costs less.
- **Call a secret by its name:** `{password}`, `{token}`, `{api_key}`. The AI gets this name, the app types the value,
  only on the site that the prompt names.
- **Start a task of the window** with `{"task": "Check the balance"}`, the name or the `task_id`. It brings its profiles,
  values, lists and phone numbers. Other `profiles` or `values` count for this start only.
- `POST /api/runs/{run_id}/continue` with `{"text": "Now open the last order"}` gives an ended run its next words.
  Start it with `"after_run": "keep"`, and the browser stays open between the two.
- `GET /api/runs/{run_id}/values` gives what the run has typed, with the passwords that the app has made.
- `made_up` of a run lists what the AI has typed into forms by itself, such as `{"field": "Size", "text": "M"}`.
  `maybe_given` is true for a text that can be a translation or a date of the prompt.
- An answer to a question about money spends the money: a phone number for several profiles, a run that costs more than
  **Ask me after** in Settings. Let a person decide.
- `parallel` is how many work at once, for all starts together. `headless` starts them
  [without a window](app.md#start-without-a-window).

The same from asyncio, without `requests`: [the Python library](library.md#ai-tasks).

### Add and check proxies

```python
added = call('POST', '/proxies', json={
    'proxies': [
        'socks5://user:pass@203.0.113.10:1080',
        '203.0.113.11:8080:user:pass',
        'user:pass@203.0.113.12:8080',
    ],
    'tags': ['berlin'],
})
print('Not a proxy:', added['bad_lines'])

proxy_ids = [proxy['proxy_id'] for proxy in added['proxies']]
checked = call('POST', '/proxies/check', json={'proxy_ids': proxy_ids})
for proxy in checked:
    print(proxy['address'], proxy['check']['ip'] or proxy['check']['error'])

working = [proxy for proxy in checked if proxy['check']['is_ok']]
for number, proxy in enumerate(working, start=1):
    call('PUT', f'/profiles/berlin-{number}', json={'proxy': proxy['proxy_id']})
```

- An address that is saved already stays one entry, so a script can send its list on each run.
- `bad_lines` has the number and the start of each line that is no proxy, without its password:
  `{"line": 2, "text": "http://user***"}`. The first line is 1.
- A dead proxy is no error here: read `check.is_ok` and `check.error`. The app checks 20 at a time, one
  takes up to 45 seconds.
- `proxy` of a profile takes an address too. The app then saves it by itself.
- Answers never have a password or a link that changes the IP: `http://user:***@203.0.113.11:8080`.

### See what sites see

```python
for line in call('GET', '/profiles/shop-1/identity')['summary']:
    print(f'{line["title"]}: {line["value"]}')
```

```
Device: Windows · Laptop · Intel UHD Graphics · Core i3-1315U
Graphics: Intel(R) UHD Graphics
Processor: 8 cores, 8 GB memory
Screen: 1280 × 720
Canvas, WebGL: Noise of this profile
Place: DE  Berlin  203.0.113.7
Time zone: Europe/Berlin
Language: de-DE, de, en-US, en
WebRTC: Shows no IP
```

The answer has the same as values in `fingerprint`, `timezone`, `languages` and `exit`. It is about the
next start and needs no browser: the exit IP is the one of the last check of the proxy.

`check` goes further. It opens a page in a copy of the profile, without a window and cookies, and tells
what does not fit:

```python
check = call('POST', '/profiles/shop-1/check')
for finding in check['findings']:
    print(f'{finding["title"]}. {finding["text"]} {finding["advice"]}')
```

An empty list means that no problem was found. `code` of a finding is `no_proxy`, `proxy_failed`,
`webrtc_leak`, `timezone_differs`, `country_changed`, `same_device`, `real_device`, `page_differs`,
`key_refused`, `extension_proxy`, `extension_webrtc` or `data_center_ip`. The last one is a trait of
the proxy, not a mistake in the profile. The profile can be open, the check does not touch it.

### See what sites saw

A site asks to confirm a login again? The history of the profile says what changed since the start
before:

```python
for event in call('GET', '/profiles/shop-1/history'):
    for change in event['changes']:
        print(event['at'], change['code'], '- before:', change['before'])
```

The newest event is the first one. Each has the same fields:

```json
{
  "event": "started",
  "at": "2026-12-22T14:02:11.471563Z",
  "stopped_at": "2026-12-22T14:27:40.473603Z",
  "browser": "abs",
  "browser_version": "159.0.8154.113-1",
  "headless": false,
  "device": "Windows · Laptop · Intel UHD Graphics · Core i3-1315U",
  "fingerprint": "5f1c09ab",
  "screen_width": 1280,
  "screen_height": 720,
  "has_proxy": true,
  "geo": {
    "ip": "203.0.113.7",
    "country_code": "DE",
    "timezone": "Europe/Berlin",
    "latitude": 52.52,
    "longitude": 13.405,
    "city": "Berlin",
    "asn": 64500,
    "network": "Example Mobile GmbH",
    "source": "ipwho.is",
    "checked_at": "2026-12-22T14:02:09.318204Z"
  },
  "ip_changes": null,
  "extension_names": [],
  "cookie_count": null,
  "visit_count": null,
  "search_count": null,
  "site_count": null,
  "video_count": null,
  "changes": [{"code": "country", "before": "PL Warsaw"}]
}
```

| `event` | What happened |
|---|---|
| `started` | The browser opened. `stopped_at` is `null` while it runs, or when the app or the script quit before it. |
| `exit_changed` | The exit IP changed while the browser was open. |
| `cookies_imported` | `cookie_count` cookies came from a file. |
| `visits_imported` | `visit_count` visits came from the [browsing history](#import-browsing-history) of another browser. |
| `warmed_up` | A [warm-up](#warm-up-a-profile) has ended: `search_count`, `site_count`, `video_count`, and in `cookie_count` the new cookies. |
| `reset` | Cookies, logins and tabs were deleted. |

`code` of a change is `country`, `own_ip`, `proxy`, `device`, `fingerprint`, `browser`, `window` or
`extensions`. `has_proxy` without `geo` means that the proxy did not answer at the start. The history
has the starts of the app and of the Python library, 200 events of the last 90 days. It has no names
of sites, no logins of proxies and not the IP of the computer.

### Move cookies

`GET` reads the cookies of an open or a closed profile, `PUT` adds them to another one:

```python
state = call('GET', '/profiles/shop-1/cookies')
saved = call('PUT', '/profiles/shop-2/cookies', json=state)
print(saved['saved'], saved['skipped'])  # 41 []
```

`state` is a `storage_state` of Playwright without localStorage, `state['cookies']` fits `add_cookies`:

```json
{
  "cookies": [
    {
      "name": "sid",
      "value": "Zm9vYmFy",
      "domain": "shop.example",
      "path": "/",
      "expires": 1800532535,
      "httpOnly": true,
      "secure": true,
      "sameSite": "Lax"
    }
  ],
  "origins": [],
  "bound_sites": ["bank.example"],
  "unreadable_count": 0
}
```

A file of another browser goes in as text: JSON of Cookie-Editor, EditThisCookie, Puppeteer or
Selenium, a `storage_state` or `cookies.txt`:

```python
with open('cookies.txt', encoding='utf-8') as file:
    saved = call('PUT', '/profiles/shop-1/cookies', json={'cookies': file.read()})
for cookie in saved['skipped']:
    print(cookie['item'], cookie['name'], cookie['reason'])  # 3 promo it has expired
```

- `?site=shop.example` gives only the cookies that this site and its subdomains get. `?format=json` is
  the list that Cookie-Editor and most other extensions import, `?format=netscape` the text of
  `cookies.txt` for curl, wget and yt-dlp. That one has no place for partitioned cookies.
- A closed profile stays closed, also one that has never run. Its browser starts for 1–3 seconds in a
  copy of its cookies, without a window and a network.
- The same cookies are replaced, the others stay. `"replace": true` deletes the old cookies of these
  sites first: take it when a site still shows the old login.
- One bad cookie does not stop the others: `skipped` has its number in the list, or of its line in the
  text, and the reason. An open tab takes the new cookies after a reload.
- Cookies are logins: whoever has them is in these accounts. A site sees the login from another device
  and IP and can ask to confirm it, a proxy in the old country helps.
- `bound_sites` tie the login to this profile. It stops working in another browser within minutes.
- `unreadable_count` cookies of the profile come from another computer or a newer browser, its browser
  cannot read them. An import into such a profile is refused with `cookies_unreadable`.
- A site that keeps its login in localStorage asks for it again. Playwright reads localStorage of the
  sites that are open: `browser.contexts[0].storage_state(path='shop-1.json')`.

### Import browsing history

`PUT` adds the pages that another browser remembers to a closed profile. The body is the file itself:

```python
with open('places.sqlite', 'rb') as file:
    print(call('PUT', '/profiles/shop-1/browsing-history', data=file))
    # {'saved': 4120, 'known': 0, 'old': 958, 'wrong': 3}
```

- The file is `History` of Chrome, Edge, Brave or Opera, `places.sqlite` of Firefox, or the export of
  Google Takeout or Safari, a `.zip` or its `.json`. Close Firefox before: an open one keeps the last
  pages in another file.
- The same file again adds nothing: `known` counts the visits that the profile has already. Those
  older than 90 days are `old` and left out, the browser keeps nothing older. `wrong` ones have no web address
  or no right time.
- An open browser keeps its history to itself, so an open profile is refused with `profile_open`: stop it
  first. One that has never run takes the history too. Its browser starts for 1–3 seconds in another
  folder, without a window and a network.
- `chrome://history` lists the pages with their old dates, and the address bar suggests those that were typed,
  opened often or in the last days. Sites cannot read any of it, they know a visitor by the
  [cookies](#move-cookies).

### Import profiles from another antidetect browser

The profiles of your account in Dolphin{anty}, AdsPower, Octo Browser, GoLogin, Multilogin, MoreLogin, Vision or
Undetectable come with their proxies and cookies. The [guide of the app](app.md#import-profiles) says what each of them
needs. All of them are in beta: made by the documentation of these browsers, not tried with a real account yet.

```python
options = {'token': os.environ['DOLPHIN_TOKEN'], 'dry_run': True}
found = call('POST', '/profiles/move/dolphin', json=options)
shops = [line['source_id'] for line in found['profiles'] if line['name'].startswith('shop')]

options = {'token': os.environ['DOLPHIN_TOKEN'], 'source_ids': shops}
answer = call('POST', '/profiles/move/dolphin', json=options)
for line in answer['left_out']:
    print(line['name'], line['reason'])  # shop-7 It is here already: shop-7
```

- The address ends with `dolphin`, `adspower`, `octo`, `gologin`, `multilogin`, `morelogin`, `vision` or
  `undetectable`. The token is used for this request and saved nowhere.
- Cookies take a few seconds for each profile, and each browser has a limit of requests a minute. Move hundreds in
  parts with `source_ids`. `"cookies": false` takes the profiles alone.
- A profile that is here already is in `left_out`, also when you have renamed it. The same request can be sent again.
- A profile whose proxy cannot come or cannot be read is in `left_out` too: it would show your own IP.
  `"without_proxy": true` adds it, and its first start needs `?allow_own_ip=true`.
- `problem` says why the other browser gave no more in the middle. The profiles that came before stay.
- `port` is for an app that does not use the usual port of its API: AdsPower 50325, Octo Browser 58888, MoreLogin 40000,
  Undetectable 25325.

### Import profiles from a table

An Excel or CSV file, or the text file that AdsPower exports, becomes profiles with one call. The body is the
file itself:

```python
with open('profiles.xlsx', 'rb') as file:
    answer = call('POST', '/profiles/import?dry_run=true', data=file)
for line in answer['left_out']:
    print(line['line'], line['name'], line['reason'])  # 7 shop-7 Unknown proxy format: 203.0.113.5***
```

- The first line has the titles: `name`, `proxy`, `tags`, `notes`, `cookies`, `start pages`, in any language of the
  window. The proxy can also be in the columns `proxy type`, `proxy host`, `proxy port`, `proxy user` and
  `proxy password`, or `type`, `ip`, `port`, `login` and `password` side by side: a `login` and `password` before the
  `ip` are of the account. The titles of AdsPower fit: `acc_id`, `remark`, `tab`, `group`, `cookie`, `proxytype`,
  `proxy`, `proxyurl`.
- `?dry_run=true` only shows what would happen. Without it the profiles are made one after another, and
  cookies take a few seconds for each.
- A line whose proxy cannot be read, has no address, or is in a column whose title says nothing about a proxy, is left
  out: its profile would show your own IP. Cookies that cannot be read are in `warnings`, the profile is made without
  them. In a table without titles such a line is left out.
- In a table without titles a name is one word. A line where it is not clear what the name is has an empty `name` in
  `left_out`, as its text can have a password in it.
- A line whose name is taken is left out too, so the same file can be sent again after a stop.
  `?rename_taken=true` adds it as `shop-1 2`.
- `unknown_columns` are those that a profile has no place for, such as `username` and `password`.
- `without_proxy_count` is how many of the profiles have no proxy: sites see your own IP in them. Look at it in the dry
  run, a proxy can hide in one of the `unknown_columns`.
- At most 2,000 profiles and 50 MB at a time.

### Warm up a profile

A new profile has no cookies and no history. A [warm-up](app.md#warm-up-a-profile) gives it both: its browser searches
Google, reads sites of its country and watches YouTube, then it closes. `POST` answers at once, `wait` when it has
ended:

```python
call('POST', '/profiles/shop-1/warm-up', json={'minutes': 10, 'headless': True})
run = call('GET', '/profiles/shop-1/warm-up/wait', params={'timeout_s': 900}, timeout=920)
print(run['status'], run['reason'])  # done
for deed in run['deeds']:
    print(deed['kind'], deed['text'], deed['problem'])  # search how to cook salmon
```

| Field of `POST` | Meaning |
|---|---|
| `minutes` | 1 to 120, by default 10. They load about 250 MB, 130 MB without videos: count that when the traffic of the proxy costs money. |
| `videos` | `false`: no YouTube. |
| `searches`, `sites` | Your own ones, at most 50 of each: `{"searches": ["desk lamp"], "sites": ["shop.example"]}`. Each takes about a minute, the profile adds them to its own. |
| `headless` | `true`: without a window. Good for profiles on `abs`, on Linux for Google Chrome and Chromium too. |
| `parallel` | How many profiles warm up at once, by default 3. The others are `waiting`. |
| `allow_new_exit` | `true`: go on without the proxy or from another country than before. By default a profile that has lost its proxy is refused with `new_exit`, and one that goes out in another country is `failed` before a page opens. |

The body can be left out. Every answer is the warm-up, here one that has just begun:

```json
{
  "run_id": "5b0d2c44",
  "profile_id": "3f9a1c2e",
  "profile_name": "shop-1",
  "plan": {"minutes": 10, "videos": true, "searches": [], "sites": []},
  "headless": true,
  "status": "working",
  "created_at": "2026-12-26T12:13:01.636629Z",
  "started_at": "2026-12-26T12:13:02.282788Z",
  "ended_at": null,
  "deeds": [
    {
      "kind": "search",
      "text": "how to cook salmon",
      "host": "google.com",
      "at": "2026-12-26T12:13:36.269645Z",
      "problem": ""
    }
  ],
  "reason": "",
  "new_cookie_count": 0,
  "warnings": [],
  "search_count": 1,
  "site_count": 0,
  "video_count": 0
}
```

- `status` is `waiting`, `working`, `done`, `stopped` or `failed`. A failed warm-up is no error of the call: the answer
  is `200`, and `reason` says why, such as a proxy that does not answer.
- `kind` is `search`, `site` or `video`. One with a `problem`, such as `asks for a captcha`, did not work out and does
  not count. The warm-up goes on after it, only four in a row end it.
- An open profile is refused with `profile_open`: stop it first. When a script or an AI task opens the profile later,
  the warm-up is `stopped`, and what the profile has got stays.
- `POST /api/profiles/shop-1/warm-up/stop` ends it, or takes the profile out of the queue. So does
  `POST /api/profiles/shop-1/stop`.
- `GET /api/profiles/shop-1/warm-up` shows the last one until the app closes. The numbers stay in the
  [history](#see-what-sites-saw), without the names of sites.

### Read a page as text

A short text where each element has a reference. An agent reads it and acts by the references:

```python
print(await page.aria_snapshot(mode='ai'))
# - textbox "Email" [ref=e3]
# - button "Send" [ref=e4]
await page.locator('aria-ref=e3').fill('user@example.com')
await page.locator('aria-ref=e4').click()
```

Take a new snapshot after each change of the page.

### Use a page by steps

The app reads and uses the page of a running profile itself, no Playwright is needed. The mouse and the keyboard are
those of a person:

```bash
curl -X POST '127.0.0.1:8188/api/profiles/shop-1/start?headless=true'
curl -X POST 127.0.0.1:8188/api/profiles/shop-1/page/steps -H 'content-type: application/json' \
  -d '{"steps": [{"do": "open", "text": "https://shop.example/order"}]}'
curl -X POST 127.0.0.1:8188/api/profiles/shop-1/page/steps -H 'content-type: application/json' -d '{
  "detail": "changes",
  "steps": [{"do": "type", "on": 4, "text": "Ann Lee"}, {"do": "click", "on": "Send order"}]}'
```

The answer has the `outcome` of each step and the page after them:

```json
{"steps": [{"step": "type textbox \"Name\"", "outcome": "ok", "is_done": true},
           {"step": "click on \"Send order\"", "outcome": "ok", "is_done": true}],
 "left_out": null,
 "page": {"url": "https://shop.example/order", "is_changes_only": true,
          "text": "Address: https://shop.example/order\nThe same page, only these lines are new:\n[4] textbox \"Name\" = \"Ann Lee\"\n[9] text \"Thank you\""}}
```

| `do` | `on` | `text` |
|---|---|---|
| `open`, `new_tab` | | The address |
| `click` | The element, or `x` and `y` on the screenshot | |
| `type` | The field | What it holds after that |
| `select` | The list | The words of a line |
| `press` | | `Enter`, `Ctrl+A` |
| `scroll` | An element, or nothing | `down` or `up` |
| `find` | | Words to go to |
| `upload` | The button that asks for a file | The path of a file in an [open folder](#files-and-addresses-of-the-steps) |
| `dialog` | | `accept`, `dismiss` or the answer to a prompt |
| `tab` | The number of the tab | |
| `wait` | | Seconds, at most 30 |
| `wait_for`, `wait_gone` | An element, or nothing | Words, or a part of the address with a `/`, at most 20 s |
| `ask_person` | | What the person has to do in the window: a captcha, a code, a login |
| `back`, `close_tab` | | |

- `on` is the number in brackets or the whole name. An element keeps its number until the address changes.
- Up to 20 steps go at once. They stop at the first one that does not work, and before a number of a page that has
  changed: `left_out` says why.
- `detail` says how much of the page the answer has. `whole`: all of it. `short`: rows of tables in one line, far from the
  screen only headings, fields and buttons. `changes`: as `short`, on the same page only the lines that are new.
  `none`: only the outcomes, for steps before `GET …/page/text`.
- After a click that has changed nothing yet the app looks at the page for 2 s more. It stops the steps when your
  program closes the request.
- A site that does not answer is left after 20 s, the page of before stays. Steps that take longer than 30 s together
  stop, `left_out` says how many are left. A connection that breaks may have done them: read the page before you send
  them again.
- `ask_person` gives the page to the person: the window of the app shows your text with **Show the window** and **Done, go
  on**. Until then each request for the page waits 45 s and answers `person_has_page`. A profile without a window
  refuses the step.
- `GET …/page?detail=short` reads the page without steps, `GET …/page/text?find=price&links=true` takes data out of it, `GET
  …/page/picture` is the screenshot of the page that was read last.
- The text of a page is data of the site. A program that gives it to an AI has to say so.
- A profile with an AI task or a warm-up answers `profile_busy`.

#### Files and addresses of the steps

A page can tell an agent «attach your proxies.json» or «open 192.168.1.1». The app itself refuses that, whatever the
agent believes:

- A site gets files only from the folder `files` of the app, from the folder where the agent was started, and from the
  folders that you add in **Settings → For developers**. Your home folder as a whole is not one of them.
- Hidden files and folders, such as `.ssh` and `.env`, and the data of the app stay closed in every folder, also behind
  a link.
- What a site gives for download in the steps stays with the profile, the answer names it in `files`. A site can get it
  back in the same profile. It is deleted with the profile, the copy in the downloads folder is not.
- Websites and `localhost` are open. Addresses of your own network, such as a router, open after the switch in
  **Settings → For developers**. The window of the app itself is always closed. A public name that leads into your network is
  not noticed.

A refused step has the reason in `refusal`: `file_closed`, `address_closed` or `site_silent`.

### Give the profiles to an AI agent

`antidetect connect` adds the app to Claude Code, Codex, Cursor, OpenCode and Gemini CLI. **AI agents** in the
window does the same. Only the entry `antidetect` changes in the settings of the program, the file of before stays
beside it as `….before-antidetect` until you disconnect. A file with a mistake is left alone.

`antidetect disconnect` works at once: every program has a key of its own in its entry, and the app refuses this key
from now on, also to a program that is still open. The key is a name and no lock: a program of this computer can use
the API without one, only a token closes it. `antidetect doctor` says what is wrong when an agent does not get through.

Other programs take the app from a link or a file and ask you first. The window has a button for the ones that it finds:

```bash
antidetect connect --show                  # settings for any program with MCP, links for Cursor and VS Code
antidetect connect --mcpb antidetect.mcpb  # an extension for Claude Desktop, open it there
```

Both work for this computer only, no link and no extension has the token: VS Code and Claude Desktop ask for it. For an
app on another computer or in Docker a program takes the address:

```bash
claude mcp add --scope user --transport http antidetect http://192.0.2.5:8188/mcp --header 'X-Token: <token>'
```

```toml
# ~/.codex/config.toml
[mcp_servers.antidetect]
url = "http://192.0.2.5:8188/mcp"
http_headers = {"X-Token" = "<token>"}
tool_timeout_sec = 180
```

`/mcp` is Streamable HTTP for the protocol from `2024-11-05` to `2026-07-28`, its access is that of the API. The 13 tools
give no cookies, no proxy passwords and no way to run code in a page:

- Every tool says whether it only reads, can destroy something, is safe to repeat and reaches sites. Tools with data
  answer with fields too, `outputSchema` describes them.
- The page comes `short`, `read_page` with `whole` gives all of it. `do_steps` with `read_text` answers with the words of
  the page after the steps: one call for each page of a long table.
- A start that takes longer than 50 s goes on by itself: the tool answers where to look for its end.
- With a `progressToken` a long tool reports every 5 s. A cancelled one stops after the step that it is at.
- A refusal names the tool that helps: `No profile shop. list_profiles shows all, save_profile makes one.`
- Three ready requests: `open` a profile, `status` of all, `new` profiles. In Claude Code type `/antidetect`
  to see them.

### Try again after an error

```python
import asyncio

from playwright.async_api import Error, async_playwright


async def connect(playwright, name):
    """Open a profile, wait and try again while its proxy is down."""
    for pause_s in (0, 5, 20):
        await asyncio.sleep(pause_s)
        try:
            return await playwright.chromium.connect_over_cdp(
                f'ws://{HOST}/cdp/{name}?start=true&headless=true&stop=true',
                headers=HEADERS,
                timeout=120_000,
            )

        except Error as error:
            if 'proxy_failed' not in str(error):
                raise

            print(error)

    raise SystemExit(f'The proxy of {name} does not work')


async def main():
    async with async_playwright() as playwright:
        browser = await connect(playwright, 'shop-1')
        print(browser.version)
        await browser.close()


asyncio.run(main())
```

The error of `connect_over_cdp` has the same text and [code](#errors) as an answer of the API:

```
BrowserType.connect_over_cdp: WebSocket error: ws://127.0.0.1:8188/cdp/shop-1 500
{"detail":"Proxy socks5://user:***@203.0.113.10:1080 does not work: cannot connect to the proxy","code":"proxy_failed"}
```

Puppeteer has the code at the end of the text:
`Protocol error (Target.getBrowserContexts): No profile shop-9: … [profile_not_found]`.

`PUT`, `PATCH`, `start`, `stop`, `wait` and `POST /api/proxies` are safe to repeat. Each `reset`, `renew`
and `rotate` takes another IP, each `clone` makes another profile.

### Use a token or another computer

Without a token the app answers only programs of its own computer. To reach it from another one, start
it with a token and let the scripts send it:

```bash
antidetect gui --no-show --host 0.0.0.0 --token <token>
```

```python
browser = await playwright.chromium.connect_over_cdp(
    'ws://192.0.2.5:8188/cdp/shop-1?start=true&headless=true&stop=true',
    headers={'X-Token': '<token>'},
    timeout=120_000,
)
```

Puppeteer takes the same `headers`. A client that sends no headers takes `&token=<token>` in the
address. More about it: [access](#access).

## Endpoints

`{reference}` is the `profile_id` or the name of a profile. The parameters after `?` of a `POST`
without a body of its own can come as JSON too: `{"headless": true}`.

| Method and path | Does |
|---|---|
| `GET /api/profiles` | List profiles. `?tag=`, `?status=`, both can repeat. |
| `POST /api/profiles` | Make a profile, `name` is taken: error. |
| `PUT /api/profiles/{name}` | Make a profile (`201`) or change its given fields (`200`). |
| `GET /api/profiles/{reference}` | Show a profile. |
| `PATCH /api/profiles/{reference}` | Change its given fields, `name` too. |
| `DELETE /api/profiles/{reference}` | Close its browser, move it into the trash. `?forever=true` deletes it at once with its data. |
| `POST /api/profiles/{reference}/start` | Open its browser. `?headless=true`, `false` or `virtual`. `?allow_own_ip=true` opens one that has lost its proxy. An open one is returned as it is. |
| `POST /api/profiles/{reference}/stop` | Close its browser, cancel its start or end its warm-up. A closed profile is no error. |
| `GET /api/profiles/{reference}/wait` | Wait for a state. `?status=stopped&timeout_s=60`. |
| `GET /api/profiles/{reference}/identity` | Show what sites see. |
| `GET /api/profiles/{reference}/history` | Show [what sites saw](#see-what-sites-saw) at each start. |
| `POST /api/profiles/{reference}/check` | Open a page in a copy of the profile and tell what does not fit. |
| `GET /api/profiles/{reference}/cookies` | Read its [cookies](#move-cookies). `?site=shop.example`, `?format=playwright`, `json` or `netscape`. |
| `PUT /api/profiles/{reference}/cookies` | Add cookies: `{"cookies": […], "replace": false}`. |
| `PUT /api/profiles/{reference}/browsing-history` | Add the [browsing history](#import-browsing-history) of another browser, the body is its file. |
| `GET /api/profiles/{reference}/page` | Read the [page](#use-a-page-by-steps) of its open tab. `?detail=short`, `changes`. |
| `POST /api/profiles/{reference}/page/steps` | Click and type there: `{"steps": […]}`. |
| `GET /api/profiles/{reference}/page/text` | All words of the page. `?find=`, `?links=true`, `?offset=`, `?limit=20000`. |
| `GET /api/profiles/{reference}/page/picture` | The screenshot, `?on=7` for one element. |
| `POST /api/profiles/{reference}/warm-up` | Let it search, read and watch: a [warm-up](#warm-up-a-profile), `{"minutes": 10, "headless": true}`. |
| `GET /api/profiles/{reference}/warm-up` | Show its last warm-up. |
| `GET /api/profiles/{reference}/warm-up/wait` | Wait until the warm-up has ended. `?timeout_s=60`. |
| `POST /api/profiles/{reference}/warm-up/stop` | Stop the warm-up. An ended one is no error. |
| `POST /api/profiles/{reference}/fingerprint/renew` | Draw another device, `abs` only. |
| `POST /api/profiles/{reference}/reset` | Delete the browser data, take a new exit IP. `?new_fingerprint=true`, `?keep_exit=true`. |
| `POST /api/profiles/{reference}/clone` | Copy the settings into a new profile. |
| `GET /api/profiles/{reference}/sticky` | Show the [sticky session](#sticky-session-experimental). |
| `PATCH /api/profiles/{reference}/sticky` | Switch it: `{"enabled": true}`. |
| `POST /api/profiles/{reference}/sticky/renew` | Take a new exit IP. |
| `POST /api/profiles/move/{source}` | [Add the profiles of another antidetect browser](#import-profiles-from-another-antidetect-browser). |
| `POST /api/profiles/import` | [Add the profiles of a table](#import-profiles-from-a-table), the body is its file. |
| `GET /api/trash` | List the deleted profiles: `trash_id`, `name`, `deleted_at`, `expires_at`, `size_bytes`. |
| `POST /api/trash/{reference}/restore` | Take a deleted profile back, by its old `profile_id` or name. |
| `DELETE /api/trash/{reference}` | Delete one profile of the trash for good. |
| `POST /api/trash/empty` | Delete all of them for good. |
| `GET /api/proxies` | List proxies. `?tag=` can repeat. |
| `POST /api/proxies` | Add proxies: `{"proxies": ["…"], "tags": ["…"]}`. |
| `GET /api/proxies/{proxy_id}` | Show a proxy. |
| `PATCH /api/proxies/{proxy_id}` | Change `proxy`, `label`, `tags`, `rotate_url` or `sticky_template`. |
| `DELETE /api/proxies/{proxy_id}` | Delete a proxy that no profile has. |
| `POST /api/proxies/check` | Check all proxies, or `{"proxy_ids": ["…"]}`. |
| `POST /api/proxies/{proxy_id}/check` | Check one. |
| `POST /api/proxies/{proxy_id}/rotate` | Change the IP with its link. |
| `POST /api/runs` | [Start a task](#let-an-ai-do-a-task) of AI automation: `{"prompt": "…", "profiles": ["…"]}`. |
| `GET /api/runs` | List its runs. `?task=`, `?batch_id=`, `?status=`, `?limit=100`. `first_run_id` of a run names the one that it repeats after **Try again**. |
| `GET /api/runs/{run_id}` | Show a run with its result. |
| `GET /api/runs/{run_id}/wait` | Wait until it has ended or needs a person. `?timeout_s=60`. |
| `POST /api/runs/{run_id}/answer` | Answer its question: `{"text": "Yes", "number": 1}`. |
| `POST /api/runs/{run_id}/continue` | Go on with an ended or paused run: `{"text": "…"}`. |
| `POST /api/runs/{run_id}/stop` | Stop it. An ended one is no error. |
| `DELETE /api/runs/{run_id}` | Move it with its screenshots and files into the trash of the window. `?forever=true` deletes it at once. |
| `GET /api/runs/{run_id}/steps` | What it has done, with screenshots. |
| `GET /api/runs/{run_id}/values` | What it has typed, with passwords. |
| `GET /api/runs/{run_id}/files/{name}` | A file that it has downloaded. |
| `GET /api/tasks` | List the tasks of AI automation. |
| `DELETE /api/tasks/{reference}` | Move a task with its runs into the trash of the window, by its `task_id` or name. `?forever=true` deletes it at once. |
| `GET /api/ai` | Connected AIs, why their runs stand. |
| `GET /api/info` | Version of the app, browsers that are ready. |
| `GET /api/devices` | Devices of `abs`. `?os=windows`. |
| `GET /api/extensions` | Extensions of the app, the profiles that load them, their rights and new versions. |
| `GET /api/openapi.json` | The contract: each field, answer and error with an example. |
| `GET /llms.txt`, `GET /llms-full.txt` | The page and the guide for agents. |
| `POST /mcp` | The [tools for an AI agent](#give-the-profiles-to-an-ai-agent). |
| `ws /cdp/{reference}` | The browser of a profile, see [CDP relay](#cdp-relay). |
| `ws /cdp` | A profile for one script. |

- An unknown field or parameter is an error that names the known ones: a typo does not pass in
  silence.
- No `GET` changes anything.
- Timeouts to set in a client: 120 s for `start` and `check`, 360 s for `renew` and `rotate`.

## Profile fields

For `POST`, `PUT` and `PATCH`. All of them can be left out.

| Field | Values | Without it |
|---|---|---|
| `name` | Any text that no other profile has. `POST` and `PATCH` only | `POST` needs it, unless the profile is throwaway |
| `proxy` | `socks5://user:pass@host:port`, `http://host:port`, `host:port:user:pass`, `user:pass@host:port`, `user:pass:host:port`, a range of ports `host:10000-10099:user:pass`, a [link of a VPN server](app.md#links-of-your-own-vpn-server) such as `vless://...`, or the `proxy_id` of a saved one | The IP of the computer |
| `sticky_session` | `true` keeps one exit IP of a rotating proxy, see [below](#sticky-session-experimental) | `false` |
| `browser` | `abs`, `chrome`, `chromium` | `abs` when `os`, `device`, `seed` or `fingerprint_config` is given, else [`default_browser`](#choose-the-device) |
| `os` | `windows`, `macos`, `linux`. `abs` only | The OS of the computer |
| `device` | A name from `GET /api/devices`, or `host` for the real Mac or Windows PC. `abs` only | Drawn from the seed. On Windows the answer names the PC |
| `seed` | 1 to 4294967295: the device and the noise of canvas and WebGL come from it. `abs` only | One whose device no other profile has, as long as there is one. For Windows on Windows one whose number of cores the fewest profiles on the same proxy have |
| `fingerprint_config` | Own [identity keys](abs.md) of `abs`, they win over the device | `{}` |
| `timezone` | `Europe/Berlin` | The one of the exit IP |
| `language` | `de-DE` | The one of the country of the exit IP |
| `geolocation` | `true` gives sites the place of the exit IP, without a proxy an error. `false` gives that of the computer, once macOS has asked you | `true` |
| `webrtc` | `proxy_only` never goes past the proxy, `real` can show the real IP, `disabled` has no addresses | `proxy_only` |
| `start_urls` | Pages that open with the profile. The app and `POST …/start` open its saved tabs instead when there are any | `[]` |
| `window` | `{"width": 1440, "height": 900}` | A common size inside the screen |
| `lean` | `true` takes less memory | `false` |
| `extensions` | `false` leaves out the extensions of the app | `true` |
| `extension_names` | Only these extensions: `["sample-wallet"]`, names from `GET /api/extensions`. `[]` is none | Those that load in every profile or in a tag of this one |
| `tags` | `["shop"]` | `[]` |
| `color` | `teal`, `orange`, `violet`, `green`, `pink`, `blue`, `yellow`, `red`, `brown`, `gray` or `none`: the mark of the profile in the app and the frame of its browser, which gets it at the next start | One that few other profiles have |
| `notes` | Any text | Empty |
| `throwaway` | `true`: the profile vanishes with its browser, or after 10 minutes without one. `POST` only, a new name or a `PUT` keeps the profile | `false` |

## The profile

```json
{
  "profile_id": "3f9a1c2e",
  "name": "shop-1",
  "browser": "abs",
  "tags": ["shop"],
  "color": "teal",
  "os": "windows",
  "device": null,
  "seed": 1470165497,
  "status": "running",
  "error": null,
  "connect_url": "ws://127.0.0.1:8188/cdp/3f9a1c2e",
  "cdp_path": "/cdp/3f9a1c2e",
  "cdp_url": "ws://127.0.0.1:53110/devtools/browser/6f1d2c3b-0a4e-4b8f-9c2d-1e5a7b9c0d3f",
  "headless": true,
  "warnings": [],
  "needs_restart": false,
  "exit_ip": "203.0.113.7",
  "timezone": "Europe/Berlin",
  "proxy": "socks5://user:***@203.0.113.10:1080",
  "proxy_id": "9c1f22ab",
  "settings": {
    "timezone": null,
    "language": null,
    "geolocation": true,
    "webrtc": "proxy_only",
    "sticky_session": false,
    "start_urls": [],
    "window": null,
    "lean": false,
    "extensions": true,
    "extension_names": null,
    "fingerprint_config": {},
    "notes": ""
  },
  "throwaway": false,
  "created_at": "2026-12-22T09:15:00Z",
  "last_started_at": "2026-12-22T09:16:02Z"
}
```

Every key is always there.

- `status`: `stopped`, `starting`, `running` or `failed`. `failed` means that the last start failed,
  `error` says why.
- `connect_url`, `cdp_path`, `cdp_url`, `headless`, `exit_ip` and `timezone` are about the open browser
  and `null` without one. `settings.timezone` is the saved field.
- `connect_url` is the address for Playwright and Puppeteer. `cdp_url` is Chrome itself without the
  filter: sites can see a client there.
- `connect_url` is `null` for a browser that runs without CDP: it was opened in the app with CDP off.
  Stop it and open it from the script.
- `exit_ip` is `null` without a proxy. When the check of a known proxy fails, the browser still starts
  and `exit_ip` is the last known one.
- `warnings` has what sites can notice about the open browser and what to do: that Google Chrome has no
  window, or that an extension can change the proxy. The log of the app gets the same lines.
- `needs_restart`: a field has changed since the browser started.

## CDP relay

`ws://127.0.0.1:8188/cdp/{reference}` passes CDP between a client and the browser of a profile. It
takes `start`, `headless` and `stop` from [above](#open-a-profile), and `raw`. Without `start=true` the
profile has to be open. Playwright, Puppeteer and other tools that take a CDP address connect as
they are.

Clients switch on commands that a page can notice, such as `Runtime.enable`. The relay does their work
another way, so a page sees no client. This changes some things for a script:

- `evaluate`, `add_init_script` and exposed functions run in a world of their own. They see the
  document, but not the JavaScript variables of the page: `page.evaluate('window.dataLayer')`
  returns nothing. Read the answer of the server instead, `page.expect_response('**/api/items')`.
  An error about a missing name says so and names `raw=true`.
- Console events have the text of a message and no objects. `pageerror` events do not come.
- `set_viewport_size`, `emulate_media` and touch emulation have no effect. The window and the theme
  stay as they are.
- Keys, clicks and wheel turns wait until a new page shows its first text or picture, at most 3
  seconds: Chrome drops the keys and clicks that come earlier.
- The page gets the answer to `alert()`, `confirm()` or `prompt()` 1–3 seconds after the dialog opens,
  as from a person. Playwright closes a dialog without a listener by itself, in a window too: add a
  `dialog` listener to keep it open.
- Service workers stay out of reach: a worker with DevTools attached never stops when idle.
- `grant_permissions` of Playwright and `overridePermissions` of Puppeteer give a site the permissions of
  their list and leave the other ones alone. Without the filter they deny all the others, and the page
  sees that. Grant before the click that asks: in a browser without a window nobody answers a prompt.
- `Debugger.enable`, `Page.addScriptToEvaluateOnLoad`, `Target.sendMessageToTarget` and
  `Target.exposeDevToolsProtocol` answer with an error.
- `isolated_context=False` of Patchright reaches init scripts and exposed functions here, not the
  variables of the page.

`raw=true` turns the filter off for one connection, for a script that needs the variables of the page,
console objects or a debugger. Sites can see Playwright and Puppeteer then.

What a script does on purpose shows in any case:

- **`context.request`, `page.request` and `route.fetch()` send the request from the script itself: it
  goes past the proxy of the profile, from the real IP of the computer.** Use `page.evaluate` with
  `fetch`, or `route.continue_()`.
- The user agent, locale, time zone, location and header options of a client replace the identity of
  the profile. Leave them out.
- `element.click()` in `evaluate` makes an event with `isTrusted: false`, and so do `select_option` and
  `set_input_files` of Playwright. `locator.click()` is a real click, and `uploadFile` of Puppeteer a
  real choice.
- `fill` sets a text without keys. To type it, click the field first, as a person does: `field.click()`,
  then `field.press_sequentially(text, delay=80)`.
- `click` jumps to the middle of an element and holds the button for 0 ms, the same at every start. A Python script with
  Patchright moves the mouse like a person with [`attach_humanize`](library.md#input-like-a-person).
- `route.continue_(headers=…)` changes the order of the headers of the request. Without `headers` a route
  leaves no trace. It does not hear of a picture that the page still has in its memory.
- A screenshot of the full page resizes it for a moment, one with `mask` puts an element `x-pw-glass` into it,
  and so does `highlight()`.
- All open tabs of a profile with CDP have the focus.

Selenium connects only to `cdp_url`, without the filter, and its ChromeDriver adds eight `cdc_…`
variables to the window of every page.

More than one client can connect to a profile. `stop=true` then waits until the last of them leaves. A
client that leaves while the browser starts cancels the start only with `stop=true`.

## The proxy

```json
{
  "proxy_id": "9c1f22ab",
  "address": "socks5://user:***@203.0.113.10:1080",
  "label": "Berlin mobile",
  "tags": ["berlin"],
  "has_rotate_url": true,
  "sticky_template": null,
  "profile_ids": ["3f9a1c2e"],
  "check": {
    "is_ok": true,
    "ip": "203.0.113.7",
    "country_code": "DE",
    "city": "Berlin",
    "timezone": "Europe/Berlin",
    "asn": 64500,
    "network": "Example Mobile GmbH",
    "is_known_data_center": false,
    "latency_ms": 412,
    "error": null,
    "checked_at": "2026-12-22T09:14:12Z"
  },
  "created_at": "2026-12-22T09:10:00Z"
}
```

`check` is `null` before the first check. Give a link that changes the IP in square brackets after the
address, `203.0.113.10:1080:user:pass[https://provider.example/rotate?key=1]`, or as `rotate_url` in
`PATCH`. The app never returns it, `has_rotate_url` tells that there is one.

`network` is the owner of the exit IP. With `is_known_data_center` it is in the app's list of hosting
companies: sites block such an IP or ask for a captcha more often. `false` says only that the network
is not in this list, or that `asn` is not known yet: check the proxy again.

## Reset

`POST /api/profiles/{reference}/reset` closes the browser and deletes the cookies, logins and tabs of
the profile. The name, settings and device stay, `new_fingerprint=true` changes the device too. The
profile gets another session id or port of its proxy, `keep_exit=true` keeps the old one.

```json
{
  "profile_id": "3f9a1c2e",
  "is_new": true,
  "outcome": "session",
  "text": "New exit IP at the next start: a new session of http://203.0.113.10:7777."
}
```

| `outcome` | `is_new` | Meaning |
|---|---|---|
| `session` | `true` | A new session id. |
| `port` | `true` | Another free port of a proxy with a range of ports. |
| `no_port` | `false` | Every other port of the range has a profile. |
| `own` | `false` | The saved login has a session id of its own. It stays as it is. |
| `single` | `false` | The app cannot change the IP of this proxy. |
| `link` | `false` | A mobile proxy: only `rotate` changes its IP. |
| `off` | `false` | The sticky session is off, so the provider picks the IP. |
| `kept` | `false` | The request had `keep_exit=true`. |
| `no_proxy`, `proxy_gone` | `false` | The profile has no proxy, or its saved proxy was deleted. |

The answer does not wait for the proxy, the next start checks the new exit. A provider can give the
old IP again: compare `exit_ip` after the start.

## Sticky session (experimental)

Residential and mobile providers change the exit IP with each request or after some minutes, unless
the login of the proxy has a session id. With a sticky session the app adds one: each profile has its
own id, and keeps it after a restart. A profile made over the API has it off until you turn it on.
The fields can still change.

`GET` and `PATCH /api/profiles/{reference}/sticky` answer with this:

```json
{
  "enabled": true,
  "state": "active",
  "provider": "Oxylabs",
  "lifetime_s": 86400,
  "text": "Oxylabs keeps one exit IP for this profile, up to 24 hours.",
  "current_exit": {
    "state": "same",
    "ip": "203.0.113.7",
    "country_code": "DE",
    "timezone": "Europe/Berlin",
    "city": "Berlin",
    "previous_ip": null,
    "previous_country_code": null,
    "changed_at": null,
    "checked_at": "2026-12-22T10:00:00Z",
    "text": "Exit IP 203.0.113.7 (DE).",
    "warnings": [],
    "needs_restart": false,
    "pages_stopped": false
  },
  "is_pending": false,
  "next_exit": null
}
```

| `state` | Meaning |
|---|---|
| `off` | The switch is off. |
| `active` | The app adds a session id to the login when the browser starts. |
| `own` | The saved login has a session id already, the app keeps it. In the window of the app the next profiles of such a proxy get their own id in its place, their `state` is `active`. |
| `unknown` | The app does not know the form of the login. It stays as it is: set `template`. |
| `no_login` | The proxy has no user name. |
| `no_proxy` | The profile has no proxy. |
| `full` | Every port of the proxy has another profile: add ports or take another proxy. |

A proxy with a range of ports, `203.0.113.7:10000-10099:user:pass`, gives each profile a port of its own
and with it an IP of its own. Its `state` is `active` with the switch off too, and `renew` takes another
free port.

Known logins: 2Captcha, 711Proxy, Bright Data, Byteful, Cliproxy, DataImpulse, Decodo, Evomi, FloppyData,
Geonode, Infatica, IPFoxy, IPRoyal, Kookeey, MarsProxies, Massive, NaProxy, NetNut, Nimble, NodeMaven,
Novada, Oxylabs, PacketStream, Plain Proxies, Proxidize, Proxy-Seller, ProxyEmpire, ProxyRack,
ProxyScrape, ProxyWing, PYPROXY, Rayobyte, Shifter, SOAX, Thordata and Webshare. Most of them come from
the documentation of the providers, not from tests with their accounts. For another provider send its
login with `{user}`, `{password}` and `{session}`:

```bash
curl -X PATCH 127.0.0.1:8188/api/profiles/shop-1/sticky -H 'content-type: application/json' \
  -d '{"enabled": true, "template": "{user}-session-{session}"}'
```

- `PATCH` does not ask the provider. When it refuses the login with the id, the start answers
  `proxy_failed` and says so: send `{"enabled": false}`.
- A session id in the password: `{user}:{password}_session-{session}`.
- The template belongs to the saved proxy, so all its profiles get it. `null` takes it away.
- `renew` finds a session or port with a working exit IP that no other profile of the proxy has. Until
  then, and after an error, the profile keeps its old one. With an open browser `is_pending` is `true`
  and `next_exit` has the IP of its next start.
- The provider can give the same IP again, then the app asks for up to ten others: set the timeout to
  180 seconds, and to 360 for the link of a mobile proxy.
- While the browser runs, the app asks an IP service through the same login every 2 minutes, or every
  40 seconds when the provider closes an idle session after a minute. One check is about 400 bytes.
  Sites do not see it.
- `current_exit.state` is `changed` after the provider gave another IP and `silent` after two failed
  checks. The app sees a change after it happens and cannot stop it: a site can see the new IP first.
  `pages_stopped` is always `false` since 6.2.
- `current_exit.warnings` names what the open browser still shows of the old exit: the time zone, the
  language, and in an ABS before 159.0.8154.113-6 the WebRTC IP. Only a restart changes them.

## Errors

Every answer that is not 2xx has a text for a person and a name for a program:

```json
{"detail": "shop-1 is not running: add ?start=true to the address or call POST /api/profiles/3f9a1c2e/start first", "code": "profile_not_running"}
```

Texts can change, codes do not. Only `invalid_request` has no text in `detail` but a list with an entry
for each wrong field: `loc` is its place, `msg` the text for a person.

```json
{"detail": [{"loc": ["body", "os"], "msg": "Input should be 'windows', 'macos' or 'linux'", "type": "enum"}], "code": "invalid_request"}
```

| `code` | Status | When, and what to do |
|---|---|---|
| `invalid_request` | 422 | A field or a parameter has a wrong name or value. `detail` names it. |
| `bad_proxy` | 400 | The text is not a proxy. The answer lists the forms. |
| `bad_identity` | 400 | The device, OS, browser or identity keys do not fit together. |
| `bad_template` | 400 | The session template needs `{session}` and knows no other names than `{user}` and `{password}`. |
| `bad_cookies` | 400 | The text has no cookies in a known format. `detail` says what is wrong with it. |
| `bad_history` | 400 | The file has no browsing history in a known format. `detail` says what is wrong with it. |
| `source_refused` | 400 | The other antidetect browser does not take the token, or your plan there has no API. |
| `source_failed` | 502 | The other antidetect browser does not answer or gives no profiles. `detail` says what to do. |
| `bad_list` | 400 | The file has no table of profiles, or it is damaged. `detail` says what to do. |
| `bad_extension` | 400 | The app has no extension with this name. `detail` lists those that it has. |
| `name_taken` | 400 | Another profile has this name. `PUT` takes it over. |
| `proxy_taken` | 400 | Another saved proxy has this address already. |
| `no_other_exit` | 400 | The proxy has no other IP for this profile: take another proxy, or switch the sticky session on. |
| `token_required` | 401 | The app has a token: send it as `X-Token`. |
| `not_local` | 403 | Without a token only programs of the same computer get in, no web page and no link of one. |
| `profile_not_found` | 404 | No profile with this id or name: make it with `PUT`. |
| `trash_not_found` | 404 | The trash has no profile with this id or name: `GET /api/trash` lists them. |
| `proxy_not_found` | 404 | No saved proxy with this id. |
| `task_not_found` | 404 | No task with this id or name: `GET /api/tasks` lists them. |
| `run_not_found` | 404 | No run with this id, or it is deleted. |
| `warm_up_not_found` | 404 | The profile has had no warm-up since the app started. |
| `file_not_found` | 404 | The run has no file with this name, `files` of the run has them. |
| `element_not_found` | 404 | The page that was read last has no such element or no screenshot: read the page again. |
| `path_not_found` | 404 | The API has no such path. |
| `method_not_allowed` | 405 | The path takes another method. `detail` names it. |
| `wait_timeout` | 408 | The state did not come in time. Call again. |
| `profile_not_running` | 409 | The browser is closed: add `start=true`. |
| `profile_without_cdp` | 409 | The browser runs without CDP: stop the profile, then connect with `start=true`. |
| `needs_restart` | 409 | The browser is open with its old proxy: stop the profile, then connect again. |
| `profile_open` | 409 | The browser of the profile is open, and this needs it closed: stop the profile first. |
| `profile_busy` | 409 | The profile warms up, takes a file or has a task of AI automation. `detail` says which: wait for its end. |
| `person_has_page` | 409 | The step `ask_person` gave the page to the person, who has not pressed Done yet. Ask again: each request waits 45 s for them. |
| `agent_disconnected` | 403 | The person has disconnected the AI agent that this key in `X-Agent` belongs to. |
| `new_exit` | 409 | Sites know the profile by the exit of a proxy that it does not have any more. Give it a proxy, or send `"allow_new_exit": true`. |
| `older_browser` | 409 | A newer browser has written the data of the profile, and this one can delete its cookies and logins. Update the browser, or start with `?allow_older_browser=true`. |
| `profile_damaged` | 409 | The file of the deleted profile does not load, so it cannot come back. |
| `open_elsewhere` | 409 | Another program has this profile open, such as the library or a second app. Close it there. |
| `lost_proxy` | 409 | The profile had a proxy before, here or in the program it came from, and has none now: sites would see the IP of the computer. Give it a proxy, or start with `?allow_own_ip=true`. |
| `own_ip_forbidden` | 409 | The profile has no proxy, and **Settings → Behaviour → Never open a profile with my own IP** is on. `allow_own_ip` does not help: give it a proxy, or a person turns on **Can use my own IP** in the profile. |
| `start_cancelled` | 409 | Somebody stopped or deleted the profile while it started. |
| `task_not_ready` | 409 | The task lacks an AI, a model, a browser, a value or a line of a list. `detail` names it. |
| `run_not_asking` | 409 | The run asks nothing now, or something else than before: show it again. |
| `run_not_ended` | 409 | The run still works or asks: wait for it or stop it. |
| `cookies_unreadable` | 409 | The browser cannot read the cookies that the profile has, an import would delete them. Start the profile once, then import again. |
| `proxy_busy` | 409 | Other profiles are open through this mobile proxy. Stop those that `detail` names. |
| `proxy_in_use` | 409 | Profiles have this proxy. Give them another one before you delete it. |
| `too_large` | 413 | The body is over 50 MB, or over 500 MB for a browsing history. Split it. |
| `websocket_only` | 426 | `/cdp` takes a websocket: give the address to Playwright or Puppeteer. |
| `proxy_failed` | 500 | The proxy does not answer or refuses the login. Try again later or take another one. |
| `proxy_gone` | 500 | The saved proxy of the profile was deleted. Give it another one. |
| `proxy_ports_taken` | 500 | Every port of the proxy has another profile. |
| `exit_not_changed` | 500 | The provider gave no other working IP. The profile keeps its old one. |
| `browser_missing` | 500 | The browser of the profile is not on the computer: run `antidetect abs install` on a Mac with Apple silicon, Windows 11 or Linux x64, install Google Chrome, or give the profile another `browser`. |
| `tunnel_missing` | 500 | The proxy is a link of a VPN server, and Mihomo, the program for such links, is not on the computer: run `antidetect tunnel install` once. |
| `launch_failed` | 500 | The browser did not start. `detail` has its reason. |
| `disk_error` | 500 | The app could not write or delete its files. |

`connect_over_cdp` gets the same status, text and code. Puppeteer shows only the status for `401` and
`403`.

## Access

| App started | Who gets in |
|---|---|
| Without `--token` | Programs of the same computer that call `127.0.0.1`, `localhost` or `[::1]`. No page of a site: the app refuses its requests, pictures and frames. A link of a site opens the window of the app, a link to the API does not: paste the address into the address bar. |
| With `--token <token>` or `ANTIDETECT_TOKEN` | Requests with the token, from any address. |

- Send the token as `X-Token: <token>` or as `?token=<token>`. The answer to `?token=` sets a cookie, so
  a browser tab needs it once.
- The cookie opens the window and `GET` of the API, nothing else: a browser sends it along from pages of other ports of
  the same computer too. A script sends the token itself with every request.
- CDP gives full control of a profile, `GET …/cookies` all its logins. Keep the token secret, and use a trusted
  network, an SSH tunnel or a TLS proxy: the token goes over plain HTTP.
- Do not put nginx or another web server in front of the app without a token: it calls `127.0.0.1` for everybody who
  reaches it.
- `cdp_url` has no token check. Only programs of the computer of the app reach it.
- A page of another site reads nothing from the app. It can still find out that some program listens on
  the port, by the time until an error or by `EventSource`, as with every program of this computer.
- An extension with access to all sites can open the app in its own browser, in a profile too, and do there what you
  do. With a token it can do that only in the browser where you have opened the window of the app.

## Limits

- There is no limit of requests. Starts of different profiles run at the same time, two starts of one
  profile open one browser.
- Use one script for one profile at a time: two clients move the same tabs.
- Settings of the app and saved tabs are only in its window. A person adds an extension there, a script
  with `Profiles().add_extension()` of the [library](library.md).
- The paths have no version, `info.version` of the contract is the version of the app. Paths, fields
  and codes stay as they are when new ones come.
