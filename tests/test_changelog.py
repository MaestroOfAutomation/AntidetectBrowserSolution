"""Журнал изменений: разбор CHANGELOG.md, ответ GitHub, копия на диске и HTML для окна."""
import re
from collections.abc import Callable
from datetime import date, timedelta
from html.parser import HTMLParser
from pathlib import Path
from time import monotonic

import pytest
from fastapi import FastAPI, Request, Response

from antidetect.gui.changelog import Changelog, ChangelogParser
from antidetect.gui.changelog_view import ChangeWriter
from antidetect.gui.constants import CHANGELOG_FILE
from antidetect.gui.structures import ChangelogRelease
from tests.conftest import serve

REPO_PATH = Path(__file__).parents[1]
CHANGELOG_PATH = REPO_PATH / 'CHANGELOG.md'
PACKAGE_PATH = REPO_PATH / 'antidetect' / 'gui' / CHANGELOG_FILE
CHANGES = """# Changelog

Every release with what it changes.

## [Unreleased]

### Added

- A secret of the next version.

## [5.10.0] - 2026-12-25

This version goes through the whole app.

### Added

- **A new page for proxies.** It checks
  a list of them.
- Press **Check** in the menu. It takes a second.

### Fixed

#### Profiles

- A profile kept `two tabs`. Now it keeps every one.
- Colors of the dark theme.

## [5.9.0] - 2026-12-24

### Changed

- A page opens sooner.

## [5.2.0] - 2026-12-20

- The first version.

[5.10.0]: https://github.com/example/example/releases/tag/v5.10.0
"""


class TagCollector(HTMLParser):
    """Теги и свойства, которые браузер увидит в HTML."""

    def __init__(self):
        super().__init__()
        self.tags: list[tuple[str, dict[str, str]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str]]):
        """Запоминает тег с его свойствами."""
        self.tags.append((tag, dict(attrs)))


def collect_tags(text_html: str) -> list[tuple[str, dict[str, str]]]:
    """Разбирает HTML так, как браузер, и возвращает его теги."""
    collector = TagCollector()
    collector.feed(text_html)
    collector.close()

    return collector.tags


def parse_notes(body: str) -> list[str]:
    """Строки одной версии с таким текстом под заголовком."""
    [release] = ChangelogParser().parse(f'## [5.10.0] - 2026-12-25\n\n{body}')

    return [note.text for section in release.sections for note in section.notes]


def list_versions(releases: list[ChangelogRelease]) -> list[str]:
    """Номера версий по порядку."""
    return [release.version for release in releases]


@pytest.fixture
def silent_changelog():
    """Здесь запрос настоящий, а GitHub свой, на 127.0.0.1."""


@pytest.fixture
def github() -> FastAPI:
    """GitHub, который отдаёт CHANGES и запоминает запросы."""
    app = FastAPI()
    app.state.answer = Response(CHANGES)
    app.state.requests = []

    @app.get('/{path:path}')
    async def answer(request: Request) -> Response:
        app.state.requests.append(request)

        return app.state.answer

    return app


@pytest.fixture
def make_changelog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., Changelog]:
    """Журнал приложения, в пакете которого лежит такой текст, с GitHub на порту этого компьютера."""

    def make(port: int = 9, package_text: str = '## [5.2.0] - 2026-12-20\n\n- The first version.\n') -> Changelog:
        monkeypatch.setattr('antidetect.gui.changelog.CHANGELOG_URL', f'http://127.0.0.1:{port}/CHANGELOG.md')
        changelog = Changelog(tmp_path)
        changelog.package_path = tmp_path / 'package.md'
        changelog.package_path.write_text(package_text, encoding='utf-8')
        changelog._load()

        return changelog

    return make


def test_every_word_of_file_is_read():
    """Из настоящего CHANGELOG.md не теряется ни слова и ни одного пункта, кроме Unreleased."""
    text = CHANGELOG_PATH.read_text(encoding='utf-8')
    raw_releases = re.split(r'^## \[(?=\d)', text, flags=re.MULTILINE)[1:]
    releases = ChangelogParser().parse(text)
    assert len(releases) == len(raw_releases) > 28
    for raw_release, release in zip(raw_releases, releases, strict=True):
        texts = [release.version, str(release.released_on)]
        for section in release.sections:
            texts += [section.title, *(note.text for note in section.notes)]
        assert re.findall(r'\w+', ' '.join(texts)) == re.findall(r'\w+', raw_release)
        assert release.change_count == len(re.findall(r'^ *- ', raw_release, flags=re.MULTILINE))


def test_versions_of_file_go_down():
    """В настоящем CHANGELOG.md новые версии стоят выше, и у каждой есть день."""
    releases = ChangelogParser().parse(CHANGELOG_PATH.read_text(encoding='utf-8'))
    numbers = [tuple(map(int, release.version.split('.'))) for release in releases]
    days = [release.released_on for release in releases]
    assert numbers == sorted(numbers, reverse=True)
    assert days == sorted(days, reverse=True)


def test_package_has_same_changes():
    """В пакете те же версии, что в CHANGELOG.md: перед выпуском его копируют в antidetect/gui/changelog.md."""
    texts = [path.read_text(encoding='utf-8') for path in (PACKAGE_PATH, CHANGELOG_PATH)]
    in_package, in_file = (ChangelogParser().parse(text) for text in texts)
    assert in_package == in_file


@pytest.mark.parametrize(('title', 'version', 'day'), [
    ('## [5.3.0] - 2026-12-25', '5.3.0', date(2026, 12, 25)),
    ('## 5.3.0 (2026-12-25)', '5.3.0', date(2026, 12, 25)),
    ('##  v5.3.0 ##', '5.3.0', None),
    ('## [5.3.0](https://example.com/v5.3.0) - 25 December', '5.3.0', None),
    ('## [5.3.0] - 2026-13-45', '5.3.0', None),
    ('## [1.10] - 2025-03-01', '1.10', date(2025, 3, 1)),
])
def test_title_of_version(title: str, version: str, day: date | None):
    """Версия читается из любого обычного заголовка, а без понятной даты обходится без неё."""
    [release] = ChangelogParser().parse(f'{title}\n\n- A change.\n')
    assert (release.version, release.released_on, release.change_count) == (version, day, 1)


@pytest.mark.parametrize('title', [
    '## [Unreleased]',
    '## Unreleased',
    '## [5.4.0] - Unreleased',
    '## [5.4.0rc1] - 2026-12-26',
    '## 5.4.0-beta.2',
    '## Plans',
])
def test_unfinished_version_is_hidden(title: str):
    """Того, что ещё не вышло, человек не видит, где бы оно ни стояло."""
    text = f'{title}\n\n### Added\n\n- A secret.\n\n```\nsecret\n```\n\n## [5.3.0] - 2026-12-25\n\n- A change.\n'
    releases = ChangelogParser().parse(f'{text}\n{title}\n\n#### Secret\n')
    assert list_versions(releases) == ['5.3.0']
    assert 'secret' not in str(releases).casefold()


@pytest.mark.parametrize(('body', 'notes'), [
    ('- One\n  goes on.\n- Two.', ['One goes on.', 'Two.']),
    ('- One.\r\n- Two.\r\n', ['One.', 'Two.']),
    ('* One.\n+ Two.', ['One.', 'Two.']),
    ('- One.\n    - Inside one.', ['One.', 'Inside one.']),
    ('Before.\n\n- One.\n\nAfter\nall.', ['Before.', 'One.', 'After all.']),
    ('- One <!-- a note\n- for us --> goes on.', ['One  goes on.']),
    ('- One.\n<!-- never closed\n- Two.', ['One.']),
    ('```bash\n# no title\nuv tool upgrade antidetect\n```\n- One.', ['`` # no title ``', '`` uv tool upgrade antidetect ``', 'One.']),
    ('---\n\n***\n\n- One.\n\n-\n', ['One.']),
    ('#### Small title\n- One.', ['**Small title**', 'One.']),
    ('[5.3.0]: https://example.com\n- One.', ['One.']),
])
def test_unusual_text_is_read(body: str, notes: list[str]):
    """Текст написан не так, как обычно: пункты на месте, служебное не видно."""
    assert parse_notes(body) == notes


@pytest.mark.parametrize('text', ['', '404: Not Found', '<!DOCTYPE html><h2>Sign in</h2>', '{"message": "Not Found"}', '\0\ufffd\n## \n'])
def test_text_without_versions(text: str):
    """Пустой ответ, страница входа в чужой Wi-Fi или сообщение об ошибке: версий нет, и ничего не падает."""
    assert ChangelogParser().parse(text) == []


@pytest.mark.parametrize(('after', 'newest', 'versions'), [
    ('5.2.0', '5.10.0', ['5.10.0', '5.9.0']),
    ('5.9.0', '5.10.0', ['5.10.0']),
    ('5.3.7', '5.9.4', ['5.9.0']),
    ('5.10.0', '5.10.0', []),
    ('', '5.9.0', ['5.9.0', '5.2.0']),
    ('5.2.0', '', ['5.10.0', '5.9.0']),
])
def test_versions_between_two(make_changelog: Callable, after: str, newest: str, versions: list[str]):
    """Человек видит то, что пропустил: новее его версии и не новее той, что вышла, 5.10 новее 5.9."""
    assert list_versions(make_changelog(package_text=CHANGES).list_releases(after=after, newest=newest)) == versions


async def test_answer_is_kept_for_next_start(github: FastAPI, make_changelog: Callable):
    """Текст с GitHub виден сразу и после перезапуска без сети, и четыре часа его не спрашивают снова."""
    async with serve(github) as port:
        changelog = make_changelog(port)
        assert changelog.is_due('5.2.0')
        await changelog.fetch()
    reopened = make_changelog()
    for current in (changelog, reopened):
        assert list_versions(current.releases) == ['5.10.0', '5.9.0', '5.2.0']
        assert current.error == ''
        assert not current.is_due('5.10.0')
    assert abs(reopened.fetched_at - changelog.fetched_at) < timedelta(seconds=5)
    assert reopened.is_due('5.11.0')
    reopened.max_age = timedelta()
    assert reopened.is_due('5.10.0')


async def test_request_says_nothing_about_user(github: FastAPI, make_changelog: Callable):
    """GitHub узнаёт из запроса только имя приложения: ни версии, ни системы, ни профилей."""
    async with serve(github) as port:
        await make_changelog(port).fetch()
    [request] = github.state.requests
    assert (request.url.path, request.url.query) == ('/CHANGELOG.md', '')
    assert set(request.headers) == {'host', 'accept', 'accept-encoding', 'user-agent'}
    assert request.headers['user-agent'] == 'antidetect'


@pytest.mark.parametrize(('status', 'text', 'error'), [
    (404, '404: Not Found', 'GitHub answered 404'),
    (403, CHANGES, 'GitHub takes no more questions from this IP now, wait an hour'),
    (429, '', 'GitHub takes no more questions from this IP now, wait an hour'),
    (503, '', 'GitHub answered 503'),
    (200, '<!DOCTYPE html><title>Sign in</title>', 'GitHub answered with a page without versions'),
    (200, '', 'GitHub answered with a page without versions'),
])
async def test_refusal_keeps_old_text(github: FastAPI, make_changelog: Callable, status: int, text: str, error: str):
    """Отказ GitHub или чужая страница: причина названа, прежний текст на месте, минуту приложение само не спрашивает."""
    github.state.answer = Response(text, status_code=status)
    async with serve(github) as port:
        changelog = make_changelog(port)
        await changelog.fetch()
        assert changelog.error == error
        assert (list_versions(changelog.releases), changelog.fetched_at) == (['5.2.0'], None)
        assert not changelog.saved_path.exists()
        assert not changelog.is_due('5.2.0')
        changelog.pause_s = 0.0
        assert changelog.is_due('5.2.0')
        github.state.answer = Response(CHANGES)
        await changelog.fetch()
    assert (changelog.error, len(changelog.releases)) == ('', 3)


async def test_github_is_not_reachable(make_changelog: Callable):
    """Интернета нет: сказано словами, прежний текст на месте."""
    changelog = make_changelog()
    await changelog.fetch()
    assert changelog.error == 'GitHub is not reachable, check the internet'
    assert list_versions(changelog.releases) == ['5.2.0']


async def test_old_answer_does_not_replace_newer(github: FastAPI, make_changelog: Callable):
    """Сервер GitHub ещё отдаёт прежний файл, а в пакете уже есть новая версия: она остаётся."""
    async with serve(github) as port:
        changelog = make_changelog(port, package_text='## [5.11.0] - 2026-12-26\n\n- Something new.\n')
        await changelog.fetch()
    assert (list_versions(changelog.releases), changelog.error) == (['5.11.0'], '')
    assert not changelog.saved_path.exists()


async def test_text_is_shown_without_saving(github: FastAPI, make_changelog: Callable, monkeypatch: pytest.MonkeyPatch):
    """Диск полон: текст с GitHub виден и без копии."""

    def refuse(**_):
        raise OSError(28, 'No space left on device')

    monkeypatch.setattr('antidetect.store.Store.write_atomic', refuse)
    async with serve(github) as port:
        changelog = make_changelog(port)
        await changelog.fetch()
    assert (len(changelog.releases), changelog.error) == (3, '')


@pytest.mark.parametrize(('text', 'text_html'), [
    ('Press **Check** in *Settings*.', 'Press <strong>Check</strong> in <em>Settings</em>.'),
    ('**A bold `code`.** Rest', '<strong>A bold <code>code</code>.</strong> Rest'),
    ('`**no bold**` and ``a ` b``', '<code>**no bold**</code> and <code>a ` b</code>'),
    ('2 * 3 * 4 and snake_case_name', '2 * 3 * 4 and snake_case_name'),
    ('A & B < C', 'A &amp; B &lt; C'),
    ('**never closed', '**never closed'),
    ('``a` stays', '``a` stays'),
])
def test_markdown_is_written(text: str, text_html: str):
    """Жирное, код и наклонное выглядят так же, как на GitHub, остальное остаётся текстом."""
    assert ChangeWriter().write_text(text) == text_html


@pytest.mark.parametrize(('text', 'url', 'title'), [
    ('[Guide](docs/api.md)', 'https://github.com/MaestroOfAutomation/AntidetectBrowserSolution/blob/main/docs/api.md', 'Guide'),
    ('[**Bold**](https://example.com/a?b=1&c=2)', 'https://example.com/a?b=1&c=2', '<strong>Bold</strong>'),
    ('[Page](https://example.com/Page_(a) "Title")', 'https://example.com/Page_(a)', 'Page'),
    ('![Screen](https://example.com/a.png)', 'https://example.com/a.png', 'Screen'),
    ('![](https://example.com/a.png)', 'https://example.com/a.png', 'Picture'),
])
def test_links_open_outside(text: str, url: str, title: str):
    """Ссылка открывается снаружи и показывает адрес, картинка сама не грузится, а становится ссылкой."""
    text_html = ChangeWriter().write_text(text)
    assert collect_tags(text_html)[0] == (
        'a',
        {'href': url, 'title': url, 'target': '_blank', 'rel': 'noopener noreferrer'},
    )
    assert f'>{title}</a>' in text_html


@pytest.mark.parametrize('text', [
    '<script>alert(1)</script>',
    '<img src=x onerror=alert(1)>',
    '**<b onclick=alert(1)>**',
    '`</code><iframe src=//example.com>`',
    '[<svg onload=alert(1)>](https://example.com)',
    '[open](javascript:alert(1))',
    '[open](JaVaScRiPt:alert(1))',
    '[open](data:text/html,<script>alert(1)</script>)',
    '[open](http://example.com)',
    '[open](file:///etc/passwd)',
    '[open](https://example.com/"onmouseover="alert(1))',
    "[open](https://example.com/'><script>alert(1)</script>)",
    '[open](https://[)',
    '![x](https://example.com/a.png"onerror="alert(1))',
])
def test_harmful_text_stays_text(text: str):
    """Чужой HTML в тексте виден как текст, а ссылка бывает только на https и без своих свойств."""
    changes = f'- {text}\n- One. {text}\n- {text} and **more**\n'
    [release] = ChangelogParser().parse(f'## [5.3.0]\n\n{text}\n\n### {text}\n\n{changes}')
    writer = ChangeWriter()
    for text_html in (writer.write_all(release), writer.write_main(release)):
        for tag, attributes in collect_tags(text_html):
            assert tag in {'p', 'ul', 'li', 'span', 'strong', 'em', 'code', 'div', 'h3', 'a'}
            assert set(attributes) <= {'class', 'href', 'title', 'target', 'rel'}
            if tag == 'a':
                assert attributes['href'].startswith('https://')


@pytest.mark.parametrize('piece', ['[a](', '[a](b ', '[a](b(', '[`a ', '**a ', '*a ', '`a. ', '`a** '])
def test_endless_markup_does_not_hang(piece: str):
    """Разметка, которую тысячи раз открыли и не закрыли, читается сразу: пока идёт разбор, всё приложение стоит."""
    started_at = monotonic()
    [release] = ChangelogParser().parse(f'## [5.3.0]\n\n- {piece * 5000}\n')
    assert ChangeWriter().write_all(release).count('a') >= 5000
    assert monotonic() - started_at < 3.0


def test_version_in_short():
    """Коротко о версии: вступление и по фразе на пункт, первым идёт пункт с жирным началом."""
    [release, *_] = ChangelogParser().parse(CHANGES)
    text_html = ChangeWriter().write_main(release)
    assert re.findall(r'<p>(.+?)</p>', text_html) == ['This version goes through the whole app.']
    assert re.findall(r'<li><span>(.+?)</span></li>', text_html) == [
        'A new page for proxies',
        'Press <strong>Check</strong> in the menu',
        'A profile kept <code>two tabs</code>',
    ]
    assert re.findall(r'<h3 class="(\w*)">(.+?)</h3>', text_html) == [('ok', 'Added'), ('', 'Fixed')]


def test_whole_version():
    """Вся версия: первая фраза пункта отделена от подробностей, малые заголовки на месте."""
    [release, *_] = ChangelogParser().parse(CHANGES)
    text_html = ChangeWriter().write_all(release)
    assert '<li><span><strong>A new page for proxies.</strong></span> It checks a list of them.</li>' in text_html
    assert '<p><strong>Profiles</strong></p><ul><li><span>A profile kept <code>two tabs</code>.</span> Now' in text_html
    assert text_html.count('<li>') == release.change_count == 4


def test_every_version_is_short():
    """У каждой настоящей версии короткий вид: от одной до пяти строк, и ни одной пустой."""
    for release in ChangelogParser().parse(CHANGELOG_PATH.read_text(encoding='utf-8')):
        lines = re.findall(r'<li><span>(.*?)</span></li>', ChangeWriter().write_main(release))
        assert min(release.change_count, 3) <= len(lines) <= 5
        assert all(lines)
