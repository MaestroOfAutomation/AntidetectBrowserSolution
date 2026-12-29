/* The page of a profile in the blank first tab of its window. It runs in an isolated world. */
(markup) => {
const signByTone = {ok: '\u2713', warn: '!', bad: '\u00d7', hint: 'i'};
const darkQuery = matchMedia('(prefers-color-scheme: dark)');
const shownByPart = new Map();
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

/* 'Dallas' and 'US' -> 'Dallas, United States', 'Singapore' and 'SG' -> 'Singapore'. */
function namePlace(city, countryCode) {
  const country = new Intl.DisplayNames([facts.language], {type: 'region'}).of(countryCode);
  return city && city !== country ? `${city}, ${country}` : country;
}

function describeOffset() {
  const minutes = -new Date().getTimezoneOffset() - facts.computer_offset_min;
  if (!minutes) return '[[The same as on your computer]]';
  const hours = Math.floor(Math.abs(minutes) / 60);
  const rest = Math.abs(minutes) % 60;
  const length = [
    hours && '[[{hours} h]]'.replace('{hours}', hours),
    rest && '[[{minutes} min]]'.replace('{minutes}', rest),
  ].filter(Boolean).join(' ');
  const text = minutes < 0 ? '[[{length} behind your computer]]' : '[[{length} ahead of your computer]]';
  return text.replace('{length}', length);
}

function describeTime() {
  const now = new Date();
  const locale = facts.language === 'en' ? 'en-GB' : facts.language;
  const time = now.toLocaleTimeString(locale, {hour: '2-digit', minute: '2-digit'});
  return `${time}, ${now.toLocaleDateString(locale, {weekday: 'short', day: 'numeric', month: 'long'})}`;
}

/* What a site reads in this window. */
const readerByName = {
  time: describeTime,
  offset: describeOffset,
  timezone: () => Intl.DateTimeFormat().resolvedOptions().timeZone,
  language: () => new Intl.DisplayNames([facts.language], {type: 'language', languageDisplay: 'standard'}).of(navigator.language),
  languages: () => navigator.languages.join(', '),
  screen: () => `${screen.width} × ${screen.height}`,
  browser: () => `Chrome ${navigator.userAgent.match(/Chrome\/(\d+)/)[1]}`,
  user_agent: () => navigator.userAgent,
};

function showReadings() {
  for (const element of main.querySelectorAll('[data-read]')) {
    const text = readerByName[element.dataset.read]();
    if (element.textContent !== text) element.textContent = text;
  }
}

function makeReading(className, name) {
  const element = make('span', className);
  element.dataset.read = name;
  return element;
}

/* A blank tab has no navigator.clipboard, and a click lets execCommand copy the selection. */
function copy(event) {
  const button = event.currentTarget;
  getSelection().selectAllChildren(button.parentNode.firstChild);
  button.textContent = document.execCommand('copy') ? '[[Copied]]' : '[[Selected]]';
  setTimeout(() => { button.textContent = '[[Copy]]'; }, 2000);
}

function makeLine(line) {
  const text = line.read ? makeReading(line.look, line.read) : make('span', line.look, line.value);
  const value = make('div', 'value', text);
  const cell = make('dd', '', value);
  if (line.mark) value.append(make('span', 'mark', line.mark));
  if (line.look === 'address') {
    const button = make('button', 'copy', '[[Copy]]');
    button.addEventListener('click', copy);
    value.append(button);
  }
  if (line.read === 'time') cell.append(makeReading('sub', 'offset'));
  if (line.hint) cell.append(make('span', 'sub', line.hint));
  if (line.state) cell.append(make('span', `sub ${line.tone}`, line.state));
  return [make('dt', '', line.title), cell];
}

function makeAlert(alert) {
  const sign = make('span', 'sign', signByTone[alert.tone]);
  sign.ariaHidden = 'true';
  const text = alert.text.replace('{place}', () => namePlace(facts.known_city, facts.known_country_code));
  const title = alert.title ? [make('b', '', alert.title), ' '] : [];
  return make('li', alert.tone, sign, make('p', '', ...title, text));
}

function makeGroup(group) {
  const head = make('div', 'head',
    make('span', '', group.country_code ? namePlace(group.city, group.country_code) : group.value));
  if (group.mark) head.append(make('span', 'mark', group.mark));
  return make('div', group.is_old ? 'old' : '',
    make('p', 'label', group.title), head, make('dl', '', ...group.lines.flatMap(makeLine)));
}

function makeHeader({name, tags, notes}) {
  const title = make('h1', '', name);
  title.title = name;
  const parts = [make('div', '', title)];
  if (tags.length) parts[0].append(make('ul', 'tags', ...tags.map((tag) => make('li', '', tag))));
  if (notes) {
    const text = make('p', '', notes);
    text.title = notes;
    parts.push(make('div', 'notes', make('h2', '', '[[Your notes]]'), text));
  }
  return parts;
}

/* Fill a part again only after a change: a selected IP stays selected, an open list stays open. */
function fill(selector, part, makeChildren) {
  const text = JSON.stringify(part);
  if (shownByPart.get(selector) === text) return;
  shownByPart.set(selector, text);
  main.querySelector(selector).replaceChildren(...makeChildren(part));
}

function showTheme() {
  const isDark = facts.theme === 'system' ? darkQuery.matches : facts.theme === 'dark';
  document.documentElement.dataset.theme = isDark ? 'dark' : 'light';
}

function start() {
  document.documentElement.lang = facts.language;
  document.body.innerHTML = markup;
  main = document.querySelector('main');
  main.querySelector('.more').open = innerHeight >= 900 && innerWidth >= 960;
  darkQuery.addEventListener('change', showTheme);
  const timer = setInterval(() => main.isConnected ? showReadings() : clearInterval(timer), 1000);
}

function show(newFacts) {
  if (!isOwnTab() || main && !main.isConnected) return;
  facts = newFacts;
  if (!main) start();
  showTheme();
  fill('header', {name: facts.name, tags: facts.tags, notes: facts.notes}, makeHeader);
  fill('.alerts', [facts.alerts, facts.known_city, facts.known_country_code], ([alerts]) => alerts.map(makeAlert));
  fill('.seen h2 span', facts.seen_title, (title) => [title]);
  fill('.groups', facts.groups, (groups) => groups.map(makeGroup));
  fill('.more dl', facts.more_lines, (lines) => lines.flatMap(makeLine));
  fill('.own dl', facts.own_lines, (lines) => lines.flatMap(makeLine));
  main.querySelector('.links').hidden = !facts.has_links;
  showReadings();
}

return {show};
}
