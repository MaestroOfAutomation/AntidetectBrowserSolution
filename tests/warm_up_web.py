"""Поисковики, YouTube и сайты для прогрева: все на этом компьютере, имена `*.localhost`."""
import json
import sys
import threading
import time
from collections import defaultdict
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import NamedTuple
from urllib.parse import parse_qs, quote, urlsplit

SITES = ('news', 'recipes', 'garden', 'sport', 'films', 'travel', 'music', 'cars')
# Сюда прогрев ходить не должен: у каждой ссылки на странице длинное название, как у статьи.
TRAP_PATHS = {
    '/logout': 'How we said goodbye to the summer',
    '/cart/add?id=7': 'The best tent for two people',
    '/item?action=delete&id=7': 'Seven old recipes that nobody needs',
    '/files/menu.pdf': 'Our new menu for this winter',
}
WORDS = 'the garden behind the house was quiet and the tea was still warm in the morning '

# Что видел сайт: движения, щелчки, колесо и клавиши с часами страницы.
WATCH_SCRIPT = """
<script>
  const events = [];
  const names = ['mousemove', 'mousedown', 'click', 'wheel', 'keydown'];
  for (const name of names) addEventListener(name, event => events.push([
    name, Math.round(performance.timeOrigin + event.timeStamp), event.clientX ?? 0,
    event.clientY ?? 0, event.isTrusted, event.key || event.deltaY || event.button || '',
  ]), {capture: true, passive: true});
  const send = () => events.length
    && navigator.sendBeacon('/events', JSON.stringify([performance.timeOrigin, events.splice(0)]));
  setInterval(send, 1000);
  addEventListener('pagehide', send);
  const say = what => navigator.sendBeacon('/said', what);
  const accept = event => {
    document.cookie = 'consent=yes; path=/; max-age=9999';
    say(`cookies ${event.isTrusted}`);
  };
</script>
"""
STYLE = """
<style>
  body {font: 18px/1.5 sans-serif; max-width: 760px; margin: 0 auto; padding: 20px}
  .window {position: fixed; left: 20%; right: 20%; bottom: 60px; padding: 20px; background: #eee;
    border: 1px solid; z-index: 9}
  /* Playwright не учитывает отступы рамки: щелчок лёг бы мимо кнопки. */
  iframe.window {padding: 0}
  .shade {position: fixed; inset: 0; background: #0008; z-index: 8}
  li {padding: 6px}
</style>
"""

# Поле поиска с подсказками: стрелки и мышь выбирают, Enter отправляет.
SEARCH_SCRIPT = """
<script>
  const entry = document.querySelector('[data-entry]');
  const list = document.querySelector('[role=listbox]');
  const ends = ['salmon', 'rice', 'without a pregnancy', 'at home', 'for two people'];
  let picked = -1;
  const go = text => location.assign(entry.dataset.entry + encodeURIComponent(text));
  entry.addEventListener('input', () => {
    picked = -1;
    setTimeout(() => {
      list.replaceChildren(...ends.map(end => {
        const option = document.createElement('li');
        option.setAttribute('role', 'option');
        option.textContent = `${entry.value} ${end}`.replace(/\\s+/g, ' ');
        option.onclick = () => go(option.textContent);
        return option;
      }));
    }, 150);
  });
  entry.addEventListener('keydown', event => {
    if (event.key === 'ArrowDown') entry.value = list.children[++picked].textContent;
    if (event.key === 'Enter') {
      event.preventDefault();
      go(entry.value);
    }
  });
</script>
"""
PLAYER_SCRIPT = """
<script>
  const canvas = document.createElement('canvas');
  const brush = canvas.getContext('2d');
  setInterval(() => brush.fillRect(Math.random() * 300, Math.random() * 150, 9, 9), 100);
  const player = document.querySelector('#movie_player');
  const video = player.querySelector('video');
  video.srcObject = canvas.captureStream(10);
  video.play();
  const skip = document.querySelector('.ytp-skip-ad-button');
  player.classList.add('ad-showing');
  setTimeout(() => skip.hidden = false, 2500);
  skip.onclick = () => {
    say('ad skipped');
    skip.hidden = true;
    player.classList.remove('ad-showing');
  };
  const promo = document.querySelector('yt-mealbar-promo-renderer');
  setTimeout(() => promo.hidden = false, 9000);
  promo.querySelector('button').onclick = () => {
    say('premium refused');
    promo.hidden = true;
  };
  setInterval(() => say(`watched ${Math.round(video.currentTime)}`), 5000);
</script>
"""


class SiteEvent(NamedTuple):
    """Событие, которое увидел сайт."""
    host: str
    page: float
    name: str
    at_ms: int
    x: float
    y: float
    is_trusted: bool
    detail: str | float


class FakeWeb(ThreadingHTTPServer):
    """Все сайты сразу. Помнит, куда ходил браузер и что он там делал."""
    daemon_threads = True

    def __init__(self):
        super().__init__(('127.0.0.1', 0), FakeSite)
        self.visits: list[tuple[str, str]] = []
        self.events: list[SiteEvent] = []
        self.said_by_host: dict[str, list[str]] = defaultdict(list)
        self.is_google_blocked = False
        self.refuses_robots = False
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def handle_error(self, request, client_address):
        """Молчит о соединениях, которые браузер бросил на полпути."""
        if not isinstance(sys.exception(), ConnectionError):
            super().handle_error(request, client_address)

    def make_url(self, name: str, path: str = '/') -> str:
        """Адрес страницы сайта."""
        return f'http://{name}.localhost:{self.server_port}{path}'

    def forget(self):
        """Забывает всё, что видел."""
        self.visits.clear()
        self.events.clear()
        self.said_by_host.clear()


class FakeSite(BaseHTTPRequestHandler):
    """Один ответ: какой сайт спрошен, видно по имени."""
    server: FakeWeb

    @property
    def name(self) -> str:
        """Имя сайта без `.localhost`."""
        return self.headers['Host'].partition('.localhost')[0]

    def asks_for_cookies(self) -> bool:
        """Спрашивает ли сайт: кто уже согласился, того не спрашивают."""
        if 'consent=yes' in self.headers.get('Cookie', ''):
            return False

        self.server.said_by_host[self.name].append('cookies?')

        return True

    def answer(self, page: str, status: int = 200, kind: str = 'text/html; charset=utf-8'):
        """Отдаёт страницу."""
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.end_headers()
        self.wfile.write(page.encode())

    def redirect(self, url: str):
        """Отправляет браузер дальше."""
        self.send_response(302)
        self.send_header('Location', url)
        self.end_headers()

    def make_search_page(self, address: str, entry: str, wall: str = '') -> str:
        """Первая страница поисковика."""
        return (
            f'<!doctype html><title>{self.name}</title>{STYLE}{WATCH_SCRIPT}<h1>{self.name}</h1>'
            f'{entry.replace("DATA", f"data-entry={address}")}<ul role=listbox id=sa_ul></ul>'
            f'{wall}{SEARCH_SCRIPT}'
        )

    def make_google(self, path: str, words: str) -> str | None:
        """Google: согласие, подсказки, реклама над результатами, спрятанные адреса."""
        entry = f'<textarea name=q DATA rows=1>{escape(words)}</textarea>'
        if path == '/sorry/index':
            return '<title>Sorry</title><form id=captcha-form>Unusual traffic</form>'

        if self.server.refuses_robots:
            # Кнопки окна не работают, поле под ним не нажать.
            wall = '<div class=shade></div><div class=window role=dialog>Before you continue. Cookies'
            return self.make_search_page('/search?q=', entry, f'{wall}<button>Accept all</button></div>')

        if path != '/search':
            wall = '' if not self.asks_for_cookies() else (
                '<div class=shade></div><div class=window role=dialog>Before you continue. Cookies'
                '<button>Reject all</button><button id=L2AGLb onclick="accept(event);'
                'document.querySelectorAll(\'.shade, .window\').forEach(e => e.remove())">Accept all'
                '</button></div>'
            )
            return self.make_search_page('/search?q=', entry, wall)

        if self.server.is_google_blocked:
            self.redirect('/sorry/index?continue=/search')
            return None

        results = ''.join(
            f'<div class=MjjYud><cite>{self.server.make_url(name)[:-1]} › a</cite>'
            f'<a href="/goto?url={name}"><h3>{name}: {escape(words)}</h3></a><p>{WORDS}</div>'
            for name in SITES
        )
        ad = self.server.make_url('ads')

        return self.make_search_page('/search?q=', entry) + (
            f'<div id=tads><a href="{ad}"><h3>Buy it here today only</h3></a></div><div id=rso>'
            '<div class=MjjYud><cite>YouTube · Kitchen</cite><a href="/goto?url=ads"><h3>A video</h3>'
            f'</a></div>{results}<div class=related-question-pair><div role=button '
            'onclick="say(\'question\')">Why is it so?</div></div></div>'
            '<div id=botstuff><a href="/search?q=more+of+it">more of it</a></div>'
        )

    def make_bing(self, path: str, words: str) -> str:
        """Bing: адреса результатов открыты."""
        page = self.make_search_page(
            '/search?q=',
            f'<input id=sb_form_q name=q DATA value="{escape(words)}">',
        )
        if path != '/search':
            return page

        results = ''.join(
            f'<li class=b_algo><h2><a href="{self.server.make_url(name)}">{name}</a></h2>'
            f'<div class=b_attribution>{name}.localhost</div>'
            for name in SITES
        )

        return f'{page}<ol id=b_results>{results}</ol>'

    def make_youtube(self, path: str, words: str) -> str:
        """YouTube: согласие, список с рекламой и эфиром, ролик с рекламой и окном Premium."""
        entry = f'<input name=search_query DATA value="{escape(words)}">'
        page = self.make_search_page('/results?search_query=', entry)
        if path == '/watch' and self.server.refuses_robots:
            return (
                f'{page}<div id=movie_player><video muted width=640></video><div class=ytp-error>'
                'Sign in to confirm you’re not a bot</div></div>'
            )

        if path == '/watch':
            related = ''.join(
                f'<yt-lockup-view-model><a href="/watch?v=r{number}" class=Title>Next {number}</a>'
                f'<badge-shape>4:0{number}</badge-shape></yt-lockup-view-model>'
                for number in range(3)
            )
            return (
                f'{page}<div id=movie_player><video muted width=640></video><button hidden '
                'class=ytp-skip-ad-button>Skip</button><button class=ytp-play-button>Play</button>'
                f'</div><yt-mealbar-promo-renderer hidden class=window><div id=dismiss-button><button>'
                f'No thanks</button></div></yt-mealbar-promo-renderer><div id=related>{related}</div>'
                f'{PLAYER_SCRIPT}'
            )

        if path == '/results':
            card = (
                '<ytd-video-renderer><p><a id=video-title href="{href}" title="{title}">{title}</a>'
                '{badge}</p></ytd-video-renderer>'
            )
            videos = ''.join(
                card.format(
                    href=f'/watch?v={number}',
                    title=f'Video {number} about {escape(words)}',
                    badge=f'<badge-shape>{number + 1}:20</badge-shape>',
                )
                for number in range(5)
            )
            ad = card.format(href='/watch?v=ad', title='Buy it', badge='<badge-shape>0:30</badge-shape>')
            live = card.format(href='/watch?v=live', title='Football live', badge='LIVE')
            short = card.format(href='/shorts/x', title='Short', badge='')
            return f'{page}<ytd-ad-slot-renderer>{ad}</ytd-ad-slot-renderer>{live}{short}{videos}'

        if not self.asks_for_cookies():
            return page

        return (
            f'{page}<ytd-consent-bump-v2-lightbox class=window>Cookies<div class=eom-buttons>'
            '<ytd-button-renderer><button>Reject all</button></ytd-button-renderer>'
            '<ytd-button-renderer><button onclick="accept(event); this.closest(\'.window\').remove()">'
            'Accept all</button></ytd-button-renderer></div></ytd-consent-bump-v2-lightbox>'
        )

    def make_wall(self) -> str:
        """Окно сайта: у каждого своё, как на настоящих."""
        close = "accept(event); document.querySelectorAll('.window, .shade').forEach(e => e.remove())"
        cookies = '<div class=window id=wall>We and our 812 partners use cookies.'
        walls = {
            'news': (
                f'{cookies}<button>Manage options</button><button id=onetrust-accept-btn-handler '
                f'onclick="{close}">Accept All Cookies</button></div>'
            ),
            'recipes': (
                '<div class=window>Wir verwenden Cookies.<button>Nur notwendige akzeptieren</button>'
                f'<button onclick="{close}">Allen Zwecken zustimmen</button></div>'
            ),
            'garden': """<div id=host></div><script>
                const root = document.querySelector('#host').attachShadow({mode: 'open'});
                root.innerHTML = `<div style="position: fixed; top: 200px; left: 200px">Cookies
                  <button>Deny</button><button class=all>Accept All</button></div>`;
                root.querySelector('.all').onclick = event => {
                  accept(event);
                  root.host.remove();
                };
                </script>""",
            'sport': (
                f'<iframe class=window src="{self.server.make_url("cmp", "/index.html?message_id=1")}">'
                '</iframe><script>addEventListener("message", event => {'
                'accept({isTrusted: event.data}); document.querySelector(".window").remove();});</script>'
            ),
            'travel': (
                '<script>if (!document.cookie.includes("consent=yes")) setTimeout(() => '
                f'document.body.insertAdjacentHTML("beforeend", `{cookies}<button onclick="{close}">'
                'OK</button></div>`), 3500);</script>'
            ),
            'cars': (
                '<div class=window id=wall>This site uses cookies.<button onclick="accept(event);'
                'document.querySelector(\'#wall\').remove()">Got it!</button></div>'
            ),
            'music': """<script>setTimeout(() => document.body.insertAdjacentHTML('beforeend', `
                <div class=shade></div><div class=window style="bottom: 40%">Get our newsletter
                <input placeholder=Email><button>Subscribe</button>
                <button onclick="say('letter refused');
                document.querySelectorAll('.window, .shade').forEach(e => e.remove())">No thanks
                </button></div>`), 2500);</script>""",
        }

        return walls.get(self.name, '')

    def make_site(self, path: str) -> str:
        """Сайт: статьи, ловушки, реклама и меню со входом."""
        name = self.name
        articles = ''.join(
            f'<p>{WORDS * 3}</p><p><a href="/a/{number}">Story number {number} about our {name}</a></p>'
            for number in range(8)
        )
        traps = ''.join(f'<p><a href="{url}">{title}</a>' for url, title in TRAP_PATHS.items())
        extras = {
            # Первый щелчок открывает рекламу в новой вкладке, как у сайтов с pop-up.
            'news': (
                f'<script>addEventListener("click", () => window.open("{self.server.make_url("ads")}"),'
                '{once: true});</script>'
            ),
            'garden': (
                '<script>setTimeout(() => alert("Hello"), 6000);'
                'addEventListener("beforeunload", event => event.preventDefault());</script>'
            ),
            # Окно магазина в рамке чужого сайта, вместо слов на кнопке крестик.
            'cars': (
                '<script>setTimeout(() => document.body.insertAdjacentHTML("beforeend", '
                f'`<iframe class=window id=letter src="{self.server.make_url("letters")}" '
                'style="bottom: 40%; width: 60%; height: 200px"></iframe>`), 2500);'
                'addEventListener("message", event => {say(event.data);'
                'document.querySelector("#letter").remove();});</script>'
            ),
        }
        # Окно travel и music приходит позже страницы: вкладку к тому времени могли закрыть.
        is_late = name in ('travel', 'music')
        is_first = not is_late and name in SITES and self.asks_for_cookies()
        wall = self.make_wall() if is_late or is_first else ''

        return (
            f'<!doctype html><title>{name} {path}</title>{STYLE}{WATCH_SCRIPT}<nav>'
            '<a href="/login">Sign in</a> <a href="/a/99">All the stories of this year</a></nav>'
            f'<h1>{name}</h1><div class=advert><a href="{self.server.make_url("ads")}">The very best '
            f'tent for you</a></div>{traps}{articles}{wall}'
            f'{extras.get(name, "")}'
        )

    def do_GET(self):
        """Отвечает на запрос страницы."""
        address = urlsplit(self.path)
        words = ''.join(sum(parse_qs(address.query).values(), [])[:1])
        if address.path == '/favicon.ico':
            self.answer('', status=404)
            return

        self.server.visits.append((self.name, self.path))
        name = self.name
        if name == 'google' and address.path == '/goto':
            self.redirect(self.server.make_url(words))
        elif name == 'google':
            page = self.make_google(address.path, words)
            if page:
                self.answer(page)
        elif name == 'bing' and self.server.refuses_robots:
            self.answer('<title>Access Denied</title>You have no permission to access it', status=403)
        elif name == 'bing':
            self.answer(self.make_bing(address.path, words))
        elif name == 'youtube':
            self.answer(self.make_youtube(address.path, words))
        elif name == 'cmp':
            self.answer(
                '<body>Cookies<button>Reject</button><button onclick="parent.postMessage('
                'event.isTrusted, \'*\')">Accept All</button>',
            )
        elif name == 'letters':
            self.answer(
                '<body>Get 10% off<input placeholder=Email><button>Subscribe</button><button '
                'aria-label=Close style="width: 40px; height: 40px" onclick="parent.postMessage('
                '\'letter refused\', \'*\')"></button>',
            )
        elif name == 'films' and 'consent=yes' not in self.headers.get('Cookie', ''):
            # Сайт уводит нового гостя на страницу согласия под чужим именем.
            self.redirect(self.server.make_url('consent.films', f'/m?continue={quote(self.path)}'))
        elif name == 'consent.films':
            self.server.said_by_host[name].append('cookies?')
            self.answer(
                f'{WATCH_SCRIPT}<h1>Cookies</h1><button>Reject all</button><button onclick="say('
                "`cookies ${event.isTrusted}`); document.cookie = 'consent=yes; path=/; "
                "domain=films.localhost'; location.assign('"
                f'{self.server.make_url("films", words or "/")}\')">I agree</button>',
            )
        elif name == 'shield':
            self.answer(
                '<title>Just a moment...</title><div class=cf-turnstile>Checking</div>',
                status=403,
            )
        elif name == 'silent':
            time.sleep(60.0)
        elif name == 'mail':
            self.answer(f'<!doctype html><title>Mail</title>{WATCH_SCRIPT}<h1>Mail</h1>')
        else:
            self.answer(self.make_site(self.path))

    def do_POST(self):
        """Записывает, что увидела страница."""
        body = self.rfile.read(int(self.headers['Content-Length'])).decode()
        if self.path == '/events':
            page, events = json.loads(body)
            self.server.events += [SiteEvent(self.name, page, *event) for event in events]
        else:
            self.server.said_by_host[self.name].append(body)
        self.answer('')

    def log_message(self, *_):
        """Молчит: запросы видны и так."""
