// What a context of the page says about the browser: the page, its frame, a popup and three kinds of workers.
// eslint-disable-next-line no-unused-vars
async function describeContext() {
  const nav = self.navigator;
  const { timeZone, locale } = Intl.DateTimeFormat().resolvedOptions();
  const date = new Date(1750000000000);
  const hints = await nav.userAgentData?.getHighEntropyValues([
    'architecture', 'bitness', 'fullVersionList', 'model', 'platformVersion', 'wow64',
  ]);
  return {
    userAgent: nav.userAgent,
    platform: nav.platform,
    hints: hints ?? null,
    languages: [...nav.languages],
    cores: nav.hardwareConcurrency,
    memory: nav.deviceMemory,
    webdriver: nav.webdriver ?? null,
    timezone: timeZone,
    offset: date.getTimezoneOffset(),
    dateText: date.toString(),
    locale,
    dateLocal: date.toLocaleString(),
  };
}

if (self.DedicatedWorkerGlobalScope) {
  describeContext().then((value) => postMessage(value));
} else if (self.SharedWorkerGlobalScope) {
  self.onconnect = async (event) => event.ports[0].postMessage(await describeContext());
} else if (self.ServiceWorkerGlobalScope) {
  self.addEventListener('install', () => self.skipWaiting());
  self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()));
  self.addEventListener('message', async (event) => event.source.postMessage(await describeContext()));
}
