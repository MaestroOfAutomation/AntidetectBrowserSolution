// Read a page as text with a reference for each element, then act by these references.
// npm install playwright
import { chromium } from 'playwright';

// Without a name in the address the app makes a new profile and deletes it at the end.
const address = 'ws://127.0.0.1:8188/cdp?headless=true';
const headers = { 'X-Token': process.env.ANTIDETECT_TOKEN ?? '' };
const form = `
<h1>Sign up</h1>
<label>Email <input></label>
<button onclick="this.after('Sent to ' + document.querySelector('input').value)">Send</button>`;

const browser = await chromium.connectOverCDP(address, { headers, timeout: 120_000 });
const page = await browser.contexts()[0].newPage();

// '- textbox "Email" [ref=e4]' -> locator('aria-ref=e4')
async function find(element) {
  const line = (await page.ariaSnapshot({ mode: 'ai' })).split('\n').find((text) => text.includes(element));
  return page.locator(`aria-ref=${line.match(/\[ref=(\w+)\]/)[1]}`);
}

await page.setContent(form); // page.goto(...) on a real site
console.log(await page.ariaSnapshot({ mode: 'ai' }));
await (await find('textbox "Email"')).fill('user@example.com');
await (await find('button "Send"')).click();
// References change with the page: take a new snapshot after every action.
console.log(await page.ariaSnapshot({ mode: 'ai' }));
await browser.close();
