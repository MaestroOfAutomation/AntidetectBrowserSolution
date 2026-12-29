const requestId = Number(new URLSearchParams(location.search).get('request'));
const find = (selector) => document.querySelector(selector);

const choose = (choice) => chrome.runtime.sendMessage({requestId, choice});

const addAccount = ({key, title, detail}) => {
  const button = document.createElement('button');
  const name = document.createElement('strong');
  const place = document.createElement('small');
  button.type = 'button';
  name.textContent = title;
  place.textContent = detail;
  button.append(name, place);
  button.onclick = () => choose(key);
  find('#accounts').append(button);
};

// The window of the browser itself comes only with the next request of the site.
const showAgain = (view) => {
  find('#text').textContent = view.again;
  find('#accounts').replaceChildren();
  find('#note').hidden = true;
  find('#other').hidden = true;
  find('#cancel').hidden = true;
  find('#confirm').hidden = false;
  find('#confirm').textContent = view.againConfirm;
  find('#confirm').onclick = () => close();
};

const show = (view) => {
  const isDark = view.theme === 'dark'
    || (view.theme === 'system' && matchMedia('(prefers-color-scheme: dark)').matches);
  document.documentElement.dataset.theme = isDark ? 'dark' : 'light';
  document.title = view.title;
  find('h1').textContent = view.title;
  find('#text').textContent = view.text;
  find('#note').textContent = view.note;
  find('#note').hidden = !view.note;
  find('#other').textContent = view.other;
  find('#cancel').textContent = view.cancel;
  find('#confirm').textContent = view.confirm;
  find('#confirm').hidden = !view.confirm;
  view.accounts.forEach(addAccount);
  find('#other').onclick = () => {
    choose('other');
    showAgain(view);
  };
  find('#cancel').onclick = () => choose('cancel');
  find('#confirm').onclick = () => choose('confirm');
  // A site can open the window right under a click or a key that the person makes for the page.
  const buttons = document.querySelectorAll('button:not(#cancel)');
  buttons.forEach((button) => { button.disabled = true; });
  setTimeout(() => buttons.forEach((button) => { button.disabled = false; }), 500);
};

addEventListener('keydown', ({key}) => {
  if (key === 'Escape') {
    choose('cancel');
  }
});

chrome.runtime.sendMessage({requestId}).then((view) => (view ? show(view) : close()));
