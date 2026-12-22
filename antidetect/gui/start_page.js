/* The page of a profile in the blank first tab of its window. It runs in an isolated world. */
(markup) => {
const signByTone = {ok: '\u2713', warn: '!', bad: '!', hint: 'i'};
const darkQuery = matchMedia('(prefers-color-scheme: dark)');
let main;
let facts;

/* 'location = "about:blank"' of a site gives a blank tab that the popups of the site can read. */
function isOwnTab() {
  return location.href === 'about:blank' && self.origin === 'null';
}

function make(tag, className, ...children) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  element.append(...children);
  return element;
}

function nameRegion(countryCode) {
  return new Intl.DisplayNames(['en'], {type: 'region'}).of(countryCode);
}

/* What a site reads in this window: a line of the app names the value, the page fills it. */
function readValue(name) {
  if (name === 'screen') return `${screen.width} × ${screen.height} screen`;
  if (name === 'timezone') return Intl.DateTimeFormat().resolvedOptions().timeZone;
  if (name === 'language') return new Intl.DisplayNames(['en'], {type: 'language'}).of(navigator.language);
  if (name === 'languages') return navigator.languages.join(', ');
  return name;
}

function makeStop(stop) {
  const place = stop.country_code && nameRegion(stop.country_code);
  const value = place && place !== stop.value && stop.value !== stop.country_code
    ? `${stop.value}, ${place}` : place || stop.value;
  const isAddress = stop.title === 'Through';
  const lines = stop.lines.map((line, index) => make(
    'li', stop.country_code && index === 0 ? 'address' : '', line));
  return make('li', `stop ${stop.tone}`, make('h2', '', stop.title),
    make('p', isAddress ? 'value address' : 'value', value), make('ul', '', ...lines));
}

function makeNote(note) {
  const sign = make('span', 'sign', signByTone[note.tone]);
  sign.ariaHidden = 'true';
  return make('li', note.tone, sign, make('span', '', note.text));
}

function makeColumn(column) {
  return make('section', '', make('h2', '', column.title), make('p', 'value', readValue(column.value)),
    make('ul', '', ...column.lines.map((line) => make('li', '', readValue(line)))));
}

function describeOffset(now) {
  const minutes = -now.getTimezoneOffset() - facts.computer_offset_min;
  if (!minutes) return 'Same time as on this computer';
  const hours = Math.floor(Math.abs(minutes) / 60);
  const rest = Math.abs(minutes) % 60;
  const length = [hours && `${hours} h`, rest && `${rest} min`].filter(Boolean).join(' ');
  return `${length} ${minutes < 0 ? 'behind' : 'ahead of'} this computer`;
}

function showTime() {
  const now = new Date();
  const [time, day, offset] = document.querySelectorAll('.clock p');
  time.textContent = now.toLocaleTimeString('en-GB', {hour: '2-digit', minute: '2-digit', second: '2-digit'});
  day.textContent = now.toLocaleDateString('en-GB', {weekday: 'long', day: 'numeric', month: 'long'});
  offset.textContent = describeOffset(now);
}

function showTheme() {
  const isDark = facts.theme === 'system' ? darkQuery.matches : facts.theme === 'dark';
  document.documentElement.dataset.theme = isDark ? 'dark' : 'light';
}

function start() {
  document.documentElement.lang = 'en';
  document.body.innerHTML = markup;
  main = document.querySelector('main');
  darkQuery.addEventListener('change', showTheme);
  const timer = setInterval(() => main.isConnected ? showTime() : clearInterval(timer), 1000);
}

function show(newFacts) {
  if (!isOwnTab() || main && !main.isConnected) return;
  facts = newFacts;
  if (!main) start();
  showTheme();
  const title = make('h1', '', facts.name);
  title.title = facts.name;
  main.replaceChildren(
    make('header', '',
      make('div', '', title, make('ul', 'tags', ...facts.tags.map((tag) => make('li', '', tag)))),
      make('div', 'clock', make('p', 'time'), make('p', 'muted'), make('p', 'muted'))),
    make('ol', facts.route.length > 2 ? 'route long' : 'route short', ...facts.route.map(makeStop)),
    make('ul', 'notes', ...facts.notes.map(makeNote)),
    make('div', 'columns', ...facts.columns.map(makeColumn)));
  showTime();
}

return {show};
}
