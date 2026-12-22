// Open a profile whose proxy can be down: try again with pauses.
// npm install puppeteer-core
import { setTimeout as sleep } from 'node:timers/promises';
import puppeteer from 'puppeteer-core';

const host = '127.0.0.1:8188';
const headers = { 'X-Token': process.env.ANTIDETECT_TOKEN ?? '' };
const proxy = 'socks5://user:pass@203.0.113.10:1080';
const pauses = [0, 5_000, 20_000];

async function call(method, path, body) {
  const answer = await fetch(`http://${host}${path}`, {
    method,
    headers: { ...headers, 'content-type': 'application/json' },
    body: body && JSON.stringify(body),
  });
  if (!answer.ok) throw new Error(await answer.text());
  return answer.json();
}

async function openProfile() {
  for (const pause of pauses) {
    await sleep(pause);
    try {
      return await puppeteer.connect({
        browserWSEndpoint: `ws://${host}/cdp/shop-1?start=true&headless=true&stop=true`,
        headers,
        defaultViewport: null, // the window size of the profile
      });
    } catch (error) {
      // Other errors, such as browser_missing, do not go away by themselves.
      if (!error.message.includes('proxy_failed')) throw error;
      console.log(error.message);
    }
  }
  throw new Error('The proxy does not work');
}

const profile = await call('PUT', '/api/profiles/shop-1', { proxy });
// An open browser keeps its old proxy.
if (profile.needs_restart) await call('POST', '/api/profiles/shop-1/stop');

const browser = await openProfile();
const page = await browser.newPage();
await page.goto('https://example.com');
console.log(await page.title());
await browser.disconnect();
