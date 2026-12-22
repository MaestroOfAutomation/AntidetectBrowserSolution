// npm install puppeteer-core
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
