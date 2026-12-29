// npm install playwright
// pip install antidetect && antidetect serve
import { chromium } from 'playwright';

const headers = { 'X-Token': process.env.ANTIDETECT_TOKEN ?? '' };

// Was: const browser = await chromium.launch();
const browser = await chromium.connectOverCDP('http://127.0.0.1:9222?os=windows', { headers });
const page = await browser.newPage();
await page.goto('https://example.com');
console.log(await page.title(), await page.evaluate(() => navigator.platform));
await browser.close();
