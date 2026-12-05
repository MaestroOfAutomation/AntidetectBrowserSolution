# Local API

The app serves an HTTP API and a CDP relay on the GUI port. Use them to create a profile, start
its browser and drive it with patchright, Playwright or Puppeteer.

- Address: `http://127.0.0.1:8188` (`--port` changes the port).
- Contract: [`openapi.json`](openapi.json), OpenAPI 3.1. The running app serves the same document
  at `GET /api/openapi.json`.
- Errors: `{"detail": "<text>"}`.

## Quick start

Start the app without a window:

```bash
python main.py gui --no-show          # or: antidetect gui --no-show, docker compose up
```

Create a profile, start it and stop it:

```bash
curl -X POST 127.0.0.1:8188/api/profiles -H 'content-type: application/json' \
     -d '{"name": "shop-1", "proxy": "socks5://user:pass@203.0.113.10:1080", "tags": ["shop"]}'
curl -X POST '127.0.0.1:8188/api/profiles/shop-1/start?headless=true'
curl -X POST 127.0.0.1:8188/api/profiles/shop-1/stop
```

Drive the started profile:

```python
import asyncio

import aiohttp
from patchright.async_api import async_playwright

API = 'http://127.0.0.1:8188'


async def main():
    timeout = aiohttp.ClientTimeout(total=90.0)
    async with aiohttp.ClientSession(base_url=API, timeout=timeout) as api:
        async with api.post('/api/profiles/shop-1/start') as answer:
            answer.raise_for_status()
            profile = await answer.json()
        async with async_playwright() as playwright:
            browser = await playwright.chromium.connect_over_cdp(
                f'ws://127.0.0.1:8188{profile["cdp_path"]}',
            )
            page = await browser.contexts[0].new_page()
            await page.goto('https://example.com')
            print(await page.title())
            await browser.close()
        async with api.post('/api/profiles/shop-1/stop') as answer:
            answer.raise_for_status()


asyncio.run(main())
```

`browser.close()` disconnects the client. The profile keeps running until you stop it.

## Access

| App started | Who gets in | Denied request |
|---|---|---|
| Without `--token` (default) | Requests to `127.0.0.1`, `localhost` or `[::1]` without an `Origin` header or with a local one | `403` |
| With `--token <token>` or `ANTIDETECT_TOKEN` | Requests with the token, from any address | `401` |

Send the token in one of three ways:

- the `X-Token: <token>` header (best for scripts);
- the `?token=<token>` parameter: the answer also sets the `antidetect_token` cookie
  (`HttpOnly`, `SameSite=Strict`), so a browser tab needs it only once;
- the `antidetect_token` cookie.

The access check covers every path: the GUI, the API, `/api/openapi.json` and the CDP relay.

Security notes:

- Without a token the app refuses pages of other sites and other `Host` names. This stops DNS
  rebinding and websocket requests from web pages: a websocket has no CORS.
- To serve other machines, start with `--host 0.0.0.0 --token <token>`. The token goes over plain
  HTTP: use a trusted network, an SSH tunnel or a TLS proxy in front of the app.
- CDP gives full control of the profile: its cookies, storage and pages. Keep the token secret.
- `cdp_url` is the DevTools address of Chrome itself. It has no token check and listens only on
  the API host. Clients on other machines use `cdp_path`.

## Profiles

A path takes the profile id (`3f9a1c2e`) or its name (`shop-1`) as `{reference}`. Names are
unique.

| `status` | Meaning |
|---|---|
| `stopped` | No browser. |
| `starting` | The browser starts. |
| `running` | The browser runs. `cdp_path` is set when it runs with CDP. |
| `failed` | The last start failed. The reason is in the GUI log; the start answer had it too. |

The profile object:

```json
{
  "profile_id": "3f9a1c2e",
  "name": "shop-1",
  "browser": "chrome",
  "tags": ["shop"],
  "status": "running",
  "cdp_url": "ws://127.0.0.1:53110/devtools/browser/6f1d2c3b-0a4e-4b8f-9c2d-1e5a7b9c0d3f",
  "cdp_path": "/cdp/3f9a1c2e",
  "exit_ip": "203.0.113.7",
  "timezone": "Europe/Berlin"
}
```

Every key is always present. `cdp_url`, `cdp_path`, `exit_ip` and `timezone` are `null` when the
profile does not run. `exit_ip` is `null` without a proxy. `timezone` is `null` when the browser
uses the timezone of the computer.

`browser` is `chrome` (the installed Google Chrome), `chromium` (Chromium of patchright) or
`abs` (the own Chromium build, found by itself or set in Settings).

## Endpoints

| Method and path | Does | Answers |
|---|---|---|
| `GET /api/profiles` | List all profiles | `200` |
| `POST /api/profiles` | Create a profile | `200`, `400`, `422` |
| `POST /api/profiles/{reference}/start` | Start the browser with CDP | `200`, `404`, `422`, `500` |
| `POST /api/profiles/{reference}/stop` | Stop the browser | `200`, `404` |
| `DELETE /api/profiles/{reference}` | Stop and delete the profile | `200`, `404` |
| `GET /api/openapi.json` | This contract | `200` |
| `GET /cdp/{reference}` (websocket) | CDP relay to the running browser | `101`, `403` |

Every path can also answer `401` or `403` from the access check.

### List profiles

`GET /api/profiles` returns an array of profile objects.

### Create a profile

`POST /api/profiles`

| Field | Type | Required | Notes |
|---|---|---|---|
| `name` | string | yes | Unique. |
| `proxy` | string | no | `socks5://user:pass@host:port`, `http://host:port`, `host:port:user:pass`, `user:pass@host:port` or `user:pass:host:port`. The proxy goes to the proxy pool. |
| `browser` | `chrome`, `chromium` or `abs` | no | Default: the default browser of the settings. |
| `tags` | array of strings | no | |

Answers: `200` with the new profile; `400` when the name is taken or the proxy has an unknown
form; `422` when a field has a wrong type or `name` is missing.

```json
{"detail": "Profile shop-1 exists already"}
{"detail": "Unknown proxy format: not a proxy"}
{"detail": [{"type": "missing", "loc": ["body", "name"], "msg": "Field required", "input": {}}]}
```

The API does not change profiles after creation. Edit them in the GUI.

### Start a profile

`POST /api/profiles/{reference}/start?headless=false`

- `headless`: `true` starts Chrome without a window. Default: `false`.
- The answer comes when Chrome runs. With a proxy the app first finds its exit IP: up to 15 s for
  each of three geo services. Set the client timeout to 60 s or more.
- A running profile is returned as it is, with `200`. Two calls at the same time start one
  browser.
- A profile that runs without CDP (started in the GUI with CDP off) returns `cdp_path: null`.
  Stop it and start it again through the API.

Answers: `200` with the running profile; `404`; `500` when Chrome did not start:

```json
{"detail": "Google Chrome is not installed: install it or set its path in Settings"}
{"detail": "Proxy socks5://user:***@203.0.113.10:1080 does not work: cannot connect to the proxy"}
```

A proxy that fails its check but has a known location from an earlier check still starts. Its
`exit_ip` is then the last known IP.

### Stop a profile

`POST /api/profiles/{reference}/stop` closes the browser and waits for the cleanup. It returns the
profile. A profile that does not run is returned as it is: `failed` stays `failed`.

### Delete a profile

`DELETE /api/profiles/{reference}` stops the browser, deletes the profile and its folder, and
returns `{"deleted": "<profile_id>"}`. A second call answers `404`.

### CDP relay

`ws://127.0.0.1:8188/cdp/{reference}` relays the CDP websocket of the running browser through the
API port, with the same access check. Connect with a client that does not call `Runtime.enable`:
plain Playwright and Puppeteer reveal themselves through it.

```python
browser = await playwright.chromium.connect_over_cdp(
    'ws://127.0.0.1:8188/cdp/shop-1',
    headers={'X-Token': token},
)
```

```js
// rebrowser-puppeteer-core; not covered by the tests
const browser = await puppeteer.connect({
  browserWSEndpoint: `ws://127.0.0.1:8188/cdp/shop-1?token=${token}`,
});
```

The handshake fails with HTTP `403` when access is refused, the profile does not exist or it does
not run with CDP. The relay closes when the browser or the client closes.

## Errors

| Status | When | What to do |
|---|---|---|
| `400` | The name is taken or the proxy has an unknown form | Change the request. |
| `401` | The app has a token and the request does not | Send `X-Token`. |
| `403` | No token: the request is not local or comes from a page of another site | Call from the API host or start the app with `--token`. |
| `404` | No profile with this id or name | Read `GET /api/profiles`. |
| `422` | A field has a wrong type or is missing | Read `detail[].loc` and `detail[].msg`. |
| `500` | Chrome did not start | Read `detail`. A dead proxy can come back: retry later. |

`422` is the only answer with a list in `detail`. All other errors have a string.

## Typical session

1. Read the contract: `GET /api/openapi.json`.
2. Find or create a profile: `GET /api/profiles`, `POST /api/profiles`.
3. Start it: `POST /api/profiles/{reference}/start`. Keep `cdp_path`.
4. Connect with patchright `connect_over_cdp`. Use one controlling client for one profile.
5. Read the page as text and act on it by reference. patchright 1.64 gives references in
   `page.aria_snapshot(mode='ai')`; the locator `aria-ref=<ref>` clicks and fills them:

   ```python
   snapshot = await page.aria_snapshot(mode='ai')
   # - textbox "Email" [ref=e3]
   # - button "Send" [ref=e4]
   await page.locator('aria-ref=e3').fill('user@example.com')
   await page.locator('aria-ref=e4').click()
   ```

   Take a new snapshot after the page changes. patchright runs `page.evaluate` in an isolated
   world: page scripts do not see it.
6. Stop the profile when the task ends: `POST /api/profiles/{reference}/stop`.

Retries: `start` and `stop` are safe to repeat. Repeat a `500` of `start` with a pause. Do not
repeat `400`, `401`, `403`, `404` or `422` without a change. A `404` after `DELETE` means the
profile is gone.

## Limits

- No rate limit. Every running profile is one Chrome process with its own memory.
- Starts of different profiles run in parallel.
- `headless` is `true` or `false`. The virtual display mode of the library is not in the API.
- Proxies, settings, profile edits, cloning, start pages and extensions are in the GUI, the CLI
  and the library only.

## Versions

The paths have no version prefix. `info.version` of the contract is the version of the package.
Compare `docs/openapi.json` of two versions to see what changed.
