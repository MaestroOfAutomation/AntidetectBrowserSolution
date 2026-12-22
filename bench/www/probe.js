(async () => {
  const KNOWN_LEAKS = [
    'slim', '__pwInitScripts', '__playwright__binding__', '__playwright_evaluation_script__', '__pwWebSocketDispatch',
    'cdc_adoQpoasnfa76pfcZLmcfl_Array', 'cdc_adoQpoasnfa76pfcZLmcfl_Promise', 'cdc_adoQpoasnfa76pfcZLmcfl_Symbol',
    'domAutomation', 'domAutomationController', '__webdriver_evaluate', '__selenium_unwrapped', '__driver_evaluate',
    '__nightmare', '_phantom', 'callPhantom', '__puppeteer_evaluation_script__',
  ];
  const report = { main: null, worker: null, window: {}, errors: [] };
  try {
    report.main = await collectCommon();
  } catch (e) {
    report.errors.push('main: ' + e);
  }

  const cdpLeaks = countCdpLeaks();

  const iframe = document.createElement('iframe');
  document.body.appendChild(iframe);
  const cleanKeys = new Set(Object.keys(iframe.contentWindow));
  const pageGlobals = new Set(['collectCommon', 'countCdpLeaks']);
  const extraGlobals = Object.keys(window).filter((k) => !/^\d+$/.test(k) && !cleanKeys.has(k) && !pageGlobals.has(k));
  iframe.remove();

  let notification = null;
  try {
    const q = await navigator.permissions.query({ name: 'notifications' });
    notification = { permission: typeof Notification === 'function' ? Notification.permission : null, query: q.state };
  } catch (e) {
    notification = { error: String(e) };
  }

  const scrollbox = document.createElement('div');
  scrollbox.style.cssText = 'overflow:scroll;width:100px;height:100px;position:absolute;top:-999px';
  document.body.appendChild(scrollbox);
  const scrollbarWidth = scrollbox.offsetWidth - scrollbox.clientWidth;
  scrollbox.remove();

  report.window = {
    cdpLeaks,
    knownLeaks: KNOWN_LEAKS.filter((k) => k in window),
    extraGlobals,
    plugins: navigator.plugins.length,
    mimeTypes: navigator.mimeTypes.length,
    pdfViewerEnabled: navigator.pdfViewerEnabled,
    chrome: typeof window.chrome === 'object' ? Object.keys(window.chrome) : null,
    notification,
    screen: {
      width: screen.width, height: screen.height, availWidth: screen.availWidth, availHeight: screen.availHeight,
      colorDepth: screen.colorDepth, dpr: devicePixelRatio,
      innerWidth, innerHeight, outerWidth, outerHeight, screenX, screenY,
    },
    scrollbarWidth,
    darkScheme: matchMedia('(prefers-color-scheme: dark)').matches,
    rtt: navigator.connection ? navigator.connection.rtt : null,
    surface: {
      fence: 'fence' in window,
      globalPrivacyControl: 'globalPrivacyControl' in navigator,
      hrefTranslate: 'hrefTranslate' in HTMLAnchorElement.prototype,
    },
  };

  report.worker = await new Promise((resolve) => {
    let w;
    const timer = setTimeout(() => resolve({ error: 'worker timeout' }), 8000);
    try {
      w = new Worker('worker.js');
    } catch (e) {
      clearTimeout(timer);
      resolve({ error: 'worker start: ' + e });
      return;
    }
    w.onmessage = (ev) => { clearTimeout(timer); resolve(ev.data); w.terminate(); };
    w.onerror = (ev) => { clearTimeout(timer); resolve({ error: 'worker error: ' + (ev.message || 'unknown') }); };
  });

  document.getElementById('out').textContent = JSON.stringify(report, null, 1);
  document.documentElement.dataset.probeDone = '1';
})();
