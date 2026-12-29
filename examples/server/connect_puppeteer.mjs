// npm install puppeteer-core
// pip install antidetect && antidetect serve
import puppeteer from 'puppeteer-core';

// Was: const browser = await puppeteer.launch();
const browser = await puppeteer.connect({
  browserWSEndpoint: 'ws://127.0.0.1:9222/cdp?os=windows',
  headers: { 'X-Token': process.env.ANTIDETECT_TOKEN ?? '' },
  defaultViewport: null, // the window size of the device
});
const page = await browser.newPage();
await page.goto('https://example.com');
console.log(await page.title(), await page.evaluate(() => navigator.platform));
await browser.close();
