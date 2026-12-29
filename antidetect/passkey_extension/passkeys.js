// The app reads the requests of sites with next() and answers with ask() and answer().
const proxy = chrome.webAuthenticationProxy;
const events = [];
const viewByRequest = new Map();
const windowByRequest = new Map();
const actionByRequest = new Map();
// The time in which a running app handles an event and asks for the next one.
const APP_LIMIT_MS = 30000;
const REFUSED = {
  name: 'NotAllowedError',
  message: 'The operation either timed out or was not allowed. '
    + 'See: https://www.w3.org/TR/webauthn-2/#sctn-privacy-considerations-client.',
};
let wake = null;
let handled = null;

const push = (event) => {
  events.push(event);
  if (wake) {
    wake();
    wake = null;
  }
};

const closeWindow = (requestId) => {
  actionByRequest.delete(requestId);
  const windowId = windowByRequest.get(requestId);
  windowByRequest.delete(requestId);
  viewByRequest.delete(requestId);
  if (windowId !== undefined) {
    chrome.windows.remove(windowId).catch(() => {});
  }
};

const complete = ({action, requestId, responseJson, error}) => {
  actionByRequest.delete(requestId);
  const details = error ? {requestId, error} : {requestId, responseJson};
  return action === 'create'
    ? proxy.completeCreateRequest(details)
    : proxy.completeGetRequest(details);
};

const refuse = (requestId) => {
  const action = actionByRequest.get(requestId);
  if (action) {
    complete({action, requestId, error: REFUSED}).catch(() => {});
    push({kind: 'end', requestId, text: ''});
  }
};

// Without an answer of the app the page would wait for hours.
const refuseLater = (event) => setTimeout(() => {
  if (handled === event || events.includes(event)) {
    refuse(event.requestId);
  }
}, APP_LIMIT_MS);

const take = (action) => ({requestId, requestDetailsJson}) => {
  const event = {kind: action, requestId, text: requestDetailsJson};
  const {timeout} = JSON.parse(requestDetailsJson);
  actionByRequest.set(requestId, action);
  push(event);
  refuseLater(event);
  // Chrome leaves the time of a site to the extension: 'timeout' is 180000 also for a shorter one.
  // As with the window of Chrome, a page waits as long as the person sees the question.
  if (timeout) {
    setTimeout(() => {
      if (!viewByRequest.has(requestId)) {
        refuse(requestId);
      }
    }, timeout);
  }
};

proxy.onCreateRequest.addListener(take('create'));
proxy.onGetRequest.addListener(take('get'));
proxy.onRequestCanceled.addListener((requestId) => {
  closeWindow(requestId);
  push({kind: 'end', requestId, text: ''});
});
// The answer never waits for the app: a slow one tells sites about the extension.
proxy.onIsUvpaaRequest.addListener(({requestId}) => {
  proxy.completeIsUvpaaRequest({requestId, isUvpaa: true});
});

const choose = ({requestId, choice}) => {
  const event = {kind: 'choice', requestId, text: choice};
  push(event);
  refuseLater(event);
};

chrome.windows.onRemoved.addListener((windowId) => {
  for (const [requestId, knownId] of windowByRequest) {
    if (knownId === windowId) {
      windowByRequest.delete(requestId);
      viewByRequest.delete(requestId);
      choose({requestId, choice: 'cancel'});
    }
  }
});

chrome.runtime.onMessage.addListener(({requestId, choice}, sender, reply) => {
  if (choice === undefined) {
    reply(viewByRequest.get(requestId));
    return;
  }
  const windowId = windowByRequest.get(requestId);
  windowByRequest.delete(requestId);
  viewByRequest.delete(requestId);
  // The window tells what to press next.
  if (choice !== 'other' && windowId !== undefined) {
    chrome.windows.remove(windowId).catch(() => {});
  }
  choose({requestId, choice});
});

self.next = async () => {
  handled = null;
  while (!events.length) {
    await new Promise((resolve) => { wake = resolve; });
  }
  handled = events.shift();
  return handled;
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

self.answer = complete;
