// npm install playwright
import { chromium } from 'playwright';

const address = 'ws://127.0.0.1:8188/cdp/shop-1?start=true&headless=true&stop=true';
const headers = { 'X-Token': process.env.ANTIDETECT_TOKEN ?? '' };

const browser = await chromium.connectOverCDP(address, { headers, timeout: 120_000 });
const page = await browser.contexts()[0].newPage(); // this context has the cookies of the profile
await page.goto('https://example.com');
console.log(await page.title());
await browser.close();
