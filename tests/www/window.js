// Everything a site can read about a window, then the clicks and keys it gets. Each part goes to /report.
const query = new URLSearchParams(location.search);
const FONTS = [
  'Arial', 'Arial Black', 'Bahnschrift', 'Calibri', 'Cambria', 'Candara', 'Comic Sans MS', 'Consolas', 'Constantia', 'Courier New',
  'Ebrima', 'Franklin Gothic Medium', 'Gabriola', 'Georgia', 'Impact', 'Lucida Console', 'Malgun Gothic', 'Marlett', 'Microsoft YaHei',
  'MS Gothic', 'MV Boli', 'Nirmala UI', 'Palatino Linotype', 'Segoe Print', 'Segoe UI', 'Segoe UI Emoji', 'Segoe UI Variable Text',
  'SimSun', 'Sitka Banner', 'Sylfaen', 'Tahoma', 'Times New Roman', 'Trebuchet MS', 'Verdana', 'Webdings',
  'Cantarell', 'DejaVu Sans', 'DejaVu Serif', 'FreeSans', 'Liberation Sans', 'Liberation Serif', 'Noto Color Emoji', 'Noto Sans',
  'Noto Sans CJK JP', 'Ubuntu', 'Avenir Next', 'Geneva', 'Helvetica Neue', 'Hiragino Sans', 'Menlo', 'Monaco', 'PingFang SC',
];
const PERMISSIONS = [
  'accelerometer', 'background-fetch', 'background-sync', 'camera', 'clipboard-read', 'clipboard-write', 'geolocation',
  'idle-detection', 'keyboard-lock', 'local-fonts', 'local-network-access', 'microphone', 'midi', 'notifications', 'payment-handler',
  'persistent-storage', 'pointer-lock', 'screen-wake-lock', 'speaker-selection', 'storage-access', 'window-management',
];
const MEDIA = [
  '(prefers-color-scheme: dark)', '(prefers-reduced-motion: reduce)', '(prefers-contrast: more)', '(forced-colors: active)',
  '(prefers-reduced-transparency: reduce)', '(hover: hover)', '(any-hover: hover)', '(pointer: fine)', '(any-pointer: coarse)',
  '(color-gamut: p3)', '(dynamic-range: high)', '(display-mode: browser)',
];
const CODECS = [
  'video/mp4; codecs="avc1.42E01E"', 'video/mp4; codecs="hvc1.1.6.L93.B0"', 'video/mp4; codecs="av01.0.04M.08"',
  'video/webm; codecs="vp9"', 'audio/mp4; codecs="mp4a.40.2"', 'audio/mp4; codecs="ac-3"', 'audio/ogg; codecs="opus"',
];

const send = (part, report) => fetch(`/report?who=${query.get('who')}&part=${part}`, { method: 'POST', body: JSON.stringify(report) });
const openPopup = () => window.open(`popup.html?who=${query.get('who')}`, '', 'width=500,height=400,left=120,top=90');
const readAll = (names, read) => Object.fromEntries(names.map((name) => [name, read(name)]));

function limit(promise, ms) {
  const timeout = new Promise((resolve) => { setTimeout(() => resolve({ error: 'timeout' }), ms); });
  return Promise.race([promise.catch((error) => ({ error: String(error) })), timeout]);
}

function readFrame(address) {
  return new Promise((resolve) => {
    addEventListener('message', (event) => event.data.frame && resolve(event.data.frame), { once: true });
    document.body.append(Object.assign(document.createElement('iframe'), address));
  });
}

async function readFrameText() {
  return (await (await fetch('frame.html')).text()).replace('context.js', new URL('context.js', location));
}

async function readBlobFrame() {
  return readFrame({ src: URL.createObjectURL(new Blob([await readFrameText()], { type: 'text/html' })) });
}

function readWorker() {
  return new Promise((resolve) => { new Worker('context.js').onmessage = (event) => resolve(event.data); });
}

function readShared() {
  return new Promise((resolve) => { new SharedWorker('context.js').port.onmessage = (event) => resolve(event.data); });
}

async function readService() {
  await navigator.serviceWorker.register('context.js');
  const registration = await navigator.serviceWorker.ready;
  return new Promise((resolve) => {
    navigator.serviceWorker.onmessage = (event) => resolve(event.data);
    registration.active.postMessage('describe');
  });
}

function readGeometry() {
  const { width, height, availWidth, availHeight, availLeft, availTop, colorDepth, orientation } = screen;
  return {
    screen: { width, height, availWidth, availHeight, availLeft, availTop, colorDepth, orientation: orientation.type, scale: devicePixelRatio },
    outer: [outerWidth, outerHeight],
    inner: [innerWidth, innerHeight],
    place: [screenX, screenY],
    bars: [outerWidth - innerWidth, outerHeight - innerHeight],
  };
}

function readScrollbar() {
  const box = document.createElement('div');
  box.style.cssText = 'overflow:scroll;width:100px;height:100px;position:absolute;top:-999px';
  document.body.append(box);
  const width = box.offsetWidth - box.clientWidth;
  box.remove();
  return width;
}

function readFonts() {
  const canvas = document.createElement('canvas').getContext('2d');
  const measure = (font) => { canvas.font = `72px ${font}`; return canvas.measureText('mmmmmmmmmmlliWW@').width; };
  return FONTS.filter((name) => ['monospace', 'serif'].some((base) => measure(`"${name}",${base}`) !== measure(base)));
}

function readGraphics() {
  const gl = document.createElement('canvas').getContext('webgl2');
  if (!gl) return null;
  const info = gl.getExtension('WEBGL_debug_renderer_info');
  return {
    vendor: info && gl.getParameter(info.UNMASKED_VENDOR_WEBGL),
    renderer: info && gl.getParameter(info.UNMASKED_RENDERER_WEBGL),
    limits: ['MAX_TEXTURE_SIZE', 'MAX_SAMPLES', 'MAX_VERTEX_UNIFORM_VECTORS'].map((name) => gl.getParameter(gl[name])),
    extensions: gl.getSupportedExtensions(),
  };
}

async function readAdapter() {
  const adapter = await navigator.gpu?.requestAdapter();
  return adapter ? [adapter.info.vendor, adapter.info.architecture, [...adapter.features].sort()] : null;
}

async function readPicture() {
  const canvas = document.createElement('canvas');
  const context = canvas.getContext('2d');
  context.font = '18px Arial';
  context.fillText('Window check \u{1F600} 12345', 4, 24);
  context.strokeStyle = 'rgba(120, 20, 200, .6)';
  context.arc(60, 60, 25, 0, 6.3);
  context.stroke();
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(canvas.toDataURL()));
  return new Uint8Array(digest).slice(0, 8).toHex();
}

async function readSound() {
  const context = new OfflineAudioContext(1, 5000, 44100);
  const tone = new OscillatorNode(context, { type: 'triangle', frequency: 10000 });
  tone.connect(new DynamicsCompressorNode(context)).connect(context.destination);
  tone.start();
  const sound = await context.startRendering();
  return sound.getChannelData(0).slice(4500).reduce((sum, value) => sum + Math.abs(value), 0);
}

// Windows loads its voices after the first request for the list, the Google voices are in it before them.
async function readVoices(speech) {
  let changedMs = performance.now();
  speech.onvoiceschanged = () => { changedMs = performance.now(); };
  speech.getVoices();
  while (performance.now() - changedMs < 2500) await new Promise((resolve) => { setTimeout(resolve, 100); });
  return speech.getVoices().map((voice) => voice.name);
}

// A new profile of Google Chrome gets the Google voices a moment after its start, and a document that has asked
// for the list before that never sees them. A document that asks later does.
async function readLateVoices(names) {
  const isChrome = navigator.userAgentData.brands.some(({ brand }) => brand === 'Google Chrome');
  for (let turn = 0; turn < 3 && isChrome && !names.some((name) => name.startsWith('Google')); turn += 1) {
    const frame = document.createElement('iframe');
    document.body.append(frame);
    names = await readVoices(frame.contentWindow.speechSynthesis);
    frame.remove();
  }
  return names;
}

// A document without a header of its server says the time now, in the zone of the computer.
function readClockGap() {
  const { lastModified } = new DOMParser().parseFromString('', 'text/html');
  return Math.round((new Date(lastModified) - Date.now()) / 60000);
}

async function readPermissions() {
  const states = {};
  for (const name of PERMISSIONS) {
    states[name] = await navigator.permissions.query({ name }).then((status) => status.state, (error) => error.name);
  }
  return states;
}

async function readWindow() {
  const voices = readVoices(speechSynthesis);
  const contexts = { page: await describeContext() };
  const readers = {
    frame: () => readFrame({ src: 'frame.html' }),
    srcdoc: async () => readFrame({ srcdoc: await readFrameText() }),
    blob: readBlobFrame,
    worker: readWorker,
    shared: readShared,
    service: readService,
  };
  for (const [name, read] of Object.entries(readers)) {
    contexts[name] = await limit(read(), 8000);
  }
  const { tableMs, ...traps } = countCdpLeaks();
  const { ownNavigatorProps, nonNativeGetters } = await collectCommon();
  const video = document.createElement('video');
  const battery = await navigator.getBattery();
  const devices = await navigator.mediaDevices.enumerateDevices();
  return {
    contexts,
    geometry: readGeometry(),
    names: {
      window: Object.getOwnPropertyNames(window),
      navigator: Object.getOwnPropertyNames(Navigator.prototype),
      document: Object.getOwnPropertyNames(Document.prototype),
      chrome: Object.keys(window.chrome ?? {}),
    },
    fonts: readFonts(),
    graphics: readGraphics(),
    adapter: await limit(readAdapter(), 4000),
    picture: await readPicture(),
    sound: await readSound(),
    voices: await readLateVoices(await voices),
    permissions: await readPermissions(),
    notification: Notification.permission,
    media: readAll(MEDIA, (name) => matchMedia(name).matches),
    codecs: readAll(CODECS, (name) => [video.canPlayType(name), MediaSource.isTypeSupported(name)]),
    devices: devices.map((device) => device.kind).sort(),
    plugins: [...navigator.plugins].map((plugin) => plugin.name),
    scrollbar: readScrollbar(),
    focus: [document.visibilityState, document.hasFocus()],
    battery: [battery.charging, battery.level],
    keyboard: await navigator.keyboard.getLayoutMap().then((map) => map.size, (error) => error.name),
    traps,
    patched: [ownNavigatorProps, nonNativeGetters],
    tableMs,
    clockGapMinutes: readClockGap(),
    cookies: document.cookie,
    storage: localStorage.getItem('login'),
  };
}

const events = [];
for (const name of ['mousedown', 'mouseup', 'click', 'keydown', 'input', 'keyup']) {
  document.addEventListener(name, ({ isTrusted, code, screenX, clientX, screenY, clientY }) => {
    events.push({ name, trusted: isTrusted, code, shift: [screenX - clientX, screenY - clientY] });
  }, true);
}
document.getElementById('open').addEventListener('click', openPopup);
document.getElementById('text').addEventListener('keyup', (event) => {
  if (event.key === 'Enter') send('input', { events, text: event.target.value, geometry: readGeometry() });
});

readWindow().then(async (report) => {
  await send('window', report);
  document.getElementById('status').textContent = `${query.get('who')}: ${navigator.userAgent}`;
  // Nobody clicks in a browser started by hand: its popup opens by itself.
  if (query.has('auto')) openPopup();
}, (error) => send('window', { error: String(error.stack) }));
