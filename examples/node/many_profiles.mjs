// Do one job in many profiles, three browsers at a time.
// npm install playwright
import { chromium } from 'playwright';

const host = '127.0.0.1:8188';
const headers = { 'X-Token': process.env.ANTIDETECT_TOKEN ?? '' };
const profiles = ['shop-1', 'shop-2', 'shop-3', 'shop-4', 'shop-5'];
const maxBrowsers = 3;

// Create the profile, or keep it as it is with its cookies and logins.
async function saveProfile(profile) {
  const answer = await fetch(`http://${host}/api/profiles/${profile}`, {
    method: 'PUT',
    headers: { ...headers, 'content-type': 'application/json' },
    body: JSON.stringify({ tags: ['shop'] }),
  });
  if (!answer.ok) throw new Error(await answer.text());
}

async function readTitle(profile) {
  await saveProfile(profile);
  const browser = await chromium.connectOverCDP(
    `ws://${host}/cdp/${profile}?start=true&headless=true&stop=true`,
    { headers, timeout: 120_000 },
  );
  try {
    const page = await browser.contexts()[0].newPage();
    await page.goto('https://example.com');
    return await page.title();
  } finally {
    await browser.close();
  }
}

const waiting = [...profiles];

async function work() {
  while (waiting.length) {
    const profile = waiting.shift();
    // An error of one profile does not stop the others.
    console.log(profile, await readTitle(profile).catch((error) => error.message));
  }
}

await Promise.all(Array.from({ length: maxBrowsers }, work));
