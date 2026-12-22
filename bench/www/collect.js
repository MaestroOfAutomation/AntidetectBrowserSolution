// Signals a page script can read about the browser. Runs in a window and in workers.
// eslint-disable-next-line no-unused-vars
async function collectCommon() {
  const nav = self.navigator;
  const proto = Object.getPrototypeOf(nav);
  const out = {
    scope: typeof window === 'undefined' ? 'worker' : 'window',
    ua: nav.userAgent,
    appVersion: nav.appVersion,
    platform: nav.platform,
    language: nav.language,
    languages: Array.from(nav.languages || []),
    hardwareConcurrency: nav.hardwareConcurrency,
    deviceMemory: nav.deviceMemory,
    webdriver: nav.webdriver,
    uaData: nav.userAgentData
      ? { brands: nav.userAgentData.brands, mobile: nav.userAgentData.mobile, platform: nav.userAgentData.platform }
      : null,
    uaHigh: null,
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    locale: Intl.DateTimeFormat().resolvedOptions().locale,
    tzOffset: new Date().getTimezoneOffset(),
    ownNavigatorProps: Object.getOwnPropertyNames(nav),
    nonNativeGetters: [],
    features: {
      promiseTry: typeof Promise.try === 'function',
      float16Array: typeof self.Float16Array === 'function',
      regexpEscape: typeof RegExp.escape === 'function',
    },
    webgl: null,
  };
  for (const key of ['userAgent', 'platform', 'hardwareConcurrency', 'deviceMemory', 'languages', 'webdriver', 'userAgentData']) {
    const d = Object.getOwnPropertyDescriptor(proto, key);
    if (d && d.get && !/\{\s*\[native code\]\s*\}\s*$/.test(Function.prototype.toString.call(d.get))) out.nonNativeGetters.push(key);
  }
  try {
    out.uaHigh = nav.userAgentData
      ? await nav.userAgentData.getHighEntropyValues([
          'architecture', 'bitness', 'model', 'platformVersion', 'fullVersionList', 'uaFullVersion', 'wow64', 'formFactors',
        ])
      : null;
  } catch (e) {
    out.uaHigh = { error: String(e) };
  }
  try {
    const canvas = typeof OffscreenCanvas === 'function' ? new OffscreenCanvas(16, 16) : document.createElement('canvas');
    const gl = canvas.getContext('webgl');
    if (gl) {
      const ext = gl.getExtension('WEBGL_debug_renderer_info');
      out.webgl = {
        vendor: gl.getParameter(gl.VENDOR),
        renderer: gl.getParameter(gl.RENDERER),
        unmaskedVendor: ext ? gl.getParameter(ext.UNMASKED_VENDOR_WEBGL) : null,
        unmaskedRenderer: ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : null,
      };
    }
  } catch (e) {
    out.webgl = { error: String(e) };
  }
  return out;
}

// Traps in objects that the page logs: Chrome reads them only for a client that sent Runtime.enable.
// eslint-disable-next-line no-unused-vars
function countCdpLeaks() {
  const leaks = { ownStack: 0, inheritedStack: 0, prepareStackTrace: 0, builtinGetter: 0, tableMs: 0 };
  const count = (name) => ({ configurable: true, get() { leaks[name]++; return ''; } });

  const own = new Error('probe');
  Object.defineProperty(own, 'stack', count('ownStack'));
  console.debug(own);

  const inherited = new Error('probe');
  delete inherited.stack;
  Object.setPrototypeOf(inherited, Object.create(Error.prototype, { stack: count('inheritedStack') }));
  console.debug(inherited);

  const prepareStackTrace = Error.prepareStackTrace;
  Error.prepareStackTrace = () => { leaks.prepareStackTrace++; return ''; };
  console.debug(new Error('probe'));
  if (prepareStackTrace) Error.prepareStackTrace = prepareStackTrace;
  else delete Error.prepareStackTrace;

  // Chrome runs the getters of the engine for a preview, and RegExp.prototype.flags reads `global`.
  const flags = {};
  Object.defineProperty(flags, 'flags', { ...Object.getOwnPropertyDescriptor(RegExp.prototype, 'flags'), enumerable: true });
  Object.defineProperty(flags, 'global', count('builtinGetter'));
  console.debug(flags);

  const rows = Array.from({ length: 200 }, () => Object.fromEntries(Array.from({ length: 60 }, (_, i) => ['k' + i, 'v'.repeat(80)])));
  const times = Array.from({ length: 5 }, () => { const start = performance.now(); console.table(rows); return performance.now() - start; });
  leaks.tableMs = Math.min(...times);
  return leaks;
}
