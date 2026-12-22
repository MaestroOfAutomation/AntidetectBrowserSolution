importScripts('collect.js');
const cdpLeaks = countCdpLeaks();
collectCommon().then((report) => self.postMessage({ ...report, cdpLeaks }), (e) => self.postMessage({ error: String(e) }));
