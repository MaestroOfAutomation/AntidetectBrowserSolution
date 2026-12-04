importScripts('collect.js');
collectCommon().then((report) => self.postMessage(report), (e) => self.postMessage({ error: String(e) }));
