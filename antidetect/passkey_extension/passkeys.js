// The app reads the requests of sites with next() and answers with ask() and answer().
const proxy = chrome.webAuthenticationProxy;
const events = [];
const viewByRequest = new Map();
const windowByRequest = new Map();
let wake = null;

const push = (event) => {
  events.push(event);
  if (wake) {
    wake();
    wake = null;
  }
};

const closeWindow = (requestId) => {
  const windowId = windowByRequest.get(requestId);
  windowByRequest.delete(requestId);
  viewByRequest.delete(requestId);
  if (windowId !== undefined) {
    chrome.windows.remove(windowId).catch(() => {});
  }
};

proxy.onCreateRequest.addListener(({requestId, requestDetailsJson}) => {
  push({kind: 'create', requestId, text: requestDetailsJson});
});
proxy.onGetRequest.addListener(({requestId, requestDetailsJson}) => {
  push({kind: 'get', requestId, text: requestDetailsJson});
});
proxy.onRequestCanceled.addListener((requestId) => {
  closeWindow(requestId);
  push({kind: 'end', requestId, text: ''});
});
// The answer never waits for the app: a slow one tells sites about the extension.
proxy.onIsUvpaaRequest.addListener(({requestId}) => {
  proxy.completeIsUvpaaRequest({requestId, isUvpaa: true});
});

chrome.windows.onRemoved.addListener((windowId) => {
  for (const [requestId, knownId] of windowByRequest) {
    if (knownId === windowId) {
      windowByRequest.delete(requestId);
      viewByRequest.delete(requestId);
      push({kind: 'choice', requestId, text: 'cancel'});
    }
  }
});

chrome.runtime.onMessage.addListener(({requestId, choice}, sender, reply) => {
  if (choice === undefined) {
    reply(viewByRequest.get(requestId));
    return;
  }
  if (choice === 'other') {
    windowByRequest.delete(requestId);
    viewByRequest.delete(requestId);
  } else {
    closeWindow(requestId);
  }
  push({kind: 'choice', requestId, text: choice});
});

self.next = async () => {
  while (!events.length) {
    await new Promise((resolve) => { wake = resolve; });
  }
  return events.shift();
};

self.ask = async ({requestId, view, width, height}) => {
  viewByRequest.set(requestId, view);
  const near = await chrome.windows.getLastFocused().catch(() => null);
  const place = near && near.width
    ? {left: Math.round(near.left + (near.width - width) / 2), top: near.top + 90}
    : {};
  const options = {
    url: `ask.html?request=${requestId}`,
    type: 'popup',
    focused: true,
    width,
    height,
  };
  // Chrome refuses a place that is mostly outside of the screens.
  const created = await chrome.windows.create({...options, ...place})
    .catch(() => chrome.windows.create(options));
  if (viewByRequest.has(requestId)) {
    windowByRequest.set(requestId, created.id);
  } else {
    chrome.windows.remove(created.id).catch(() => {});
  }
};

self.answer = ({action, requestId, responseJson, error}) => {
  const details = error ? {requestId, error} : {requestId, responseJson};
  return action === 'create'
    ? proxy.completeCreateRequest(details)
    : proxy.completeGetRequest(details);
};
