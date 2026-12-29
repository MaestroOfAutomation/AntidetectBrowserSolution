// npm install @browserbasehq/stagehand
// pip install antidetect && export ANTIDETECT_TOKEN=<any password> && antidetect serve
//
// Stagehand puts an extension into the browser, and that connects to the server too: the server
// refuses pages and extensions without a token, and both need the address of one session.
import { localBrowser, Stagehand } from '@browserbasehq/stagehand';

const answer = await fetch(`http://127.0.0.1:9222/api/sessions?token=${process.env.ANTIDETECT_TOKEN}`, {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({ os: 'windows' }),
});
const session = await answer.json();
if (!answer.ok) throw new Error(session.detail);

// Was: const browser = await localBrowser.launch();
const browser = await localBrowser.connect({ cdpUrl: session.cdp_url });
const stagehand = await Stagehand.create({
  browser,
  model: { modelName: 'openai/gpt-5.4-mini', apiKey: process.env.OPENAI_API_KEY },
});
const [page] = await browser.context.pages();
await page.goto('https://example.com');
await stagehand.act('open the link of the page');
console.log(await page.title());
await stagehand.close();
await browser.close();
