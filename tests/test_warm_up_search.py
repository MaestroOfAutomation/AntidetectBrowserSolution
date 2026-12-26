import asyncio
import random
from collections import Counter
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from patchright.async_api import Error as PlaywrightError

from antidetect.warm_up.clock import Clock
from antidetect.warm_up.constants import SEARCH_ENGINES
from antidetect.warm_up.page_structures import SearchEngine
from antidetect.warm_up.reading import ChallengeError, VisitError
from antidetect.warm_up.search import Searcher
from antidetect.warm_up.search_field import SearchField
from antidetect.warm_up.search_gate import SearchGate
from antidetect.warm_up.structures import Deed
from antidetect.warm_up.word_filter import WordFilter

GOOGLE, BING, DUCK = SEARCH_ENGINES


@pytest.fixture(autouse=True)
def no_pauses(monkeypatch: pytest.MonkeyPatch):
    """Человеческие паузы в тестах длятся один оборот цикла."""
    async def pause(self: Clock, least_s: float, most_s: float):
        await asyncio.sleep(0)

    monkeypatch.setattr(Clock, 'pause', pause)


class FakeTabs:
    """Вкладки: каждая новая со своим номером."""

    def __init__(self):
        self.count = 0
        self.given_up = []

    async def open_new(self) -> SimpleNamespace:
        """Открывает вкладку."""
        self.count += 1

        return SimpleNamespace(number=self.count, is_closed=lambda: False)

    def give_up(self, page: SimpleNamespace):
        """Помнит брошенные вкладки."""
        self.given_up.append(page.number)


@pytest.fixture
def searcher() -> Searcher:
    """Искатель, у которого дела складываются в список deeds."""
    deeds: list[Deed] = []
    searcher = Searcher(
        clock=Clock(),
        tabs=FakeTabs(),
        reader=SimpleNamespace(),
        gate=SearchGate(),
        search_field=None,
        on_deed=deeds.append,
    )
    searcher.deeds = deeds

    return searcher


def refuse(searcher: Searcher, error_by_name: dict[str, Exception]):
    """Поисковики из словаря отвечают ошибкой, остальные находят."""
    async def search_with(page: SimpleNamespace, engine: SearchEngine, search: str):
        if engine.name in error_by_name:
            raise error_by_name[engine.name]

    searcher._search_with = search_with


async def test_google_answers(searcher: Searcher):
    """Пока Google отвечает, другие поисковики не нужны."""
    refuse(searcher, {})
    page = await searcher.tabs.open_new()
    assert await searcher._find_place(page=page, search='tea') == (page, GOOGLE)
    assert not searcher.deeds


async def test_captcha_of_google(searcher: Searcher):
    """
    Google просит капчу: дальше ищет Bing в новой вкладке, а Google закрыт для всех прогревов за
    этим IP. Человек видит, почему.
    """
    refuse(searcher, {'Google': ChallengeError('asks for a captcha')})
    page, engine = await searcher._find_place(page=await searcher.tabs.open_new(), search='tea ')
    assert (page.number, engine) == (2, BING)
    assert searcher.tabs.given_up == [1]
    assert searcher.gate.is_closed('Google')
    assert searcher.list_engines() == [BING, DUCK]
    assert [(deed.text, deed.host, deed.problem) for deed in searcher.deeds] == [
        ('tea', 'google.com', 'asks for a captcha'),
    ]


async def test_google_without_results(searcher: Searcher):
    """Один промах Google не закрывает, после второго подряд он выключен до конца прогрева."""
    refuse(searcher, {'Google': VisitError('shows no results')})
    for expected in ([GOOGLE, BING, DUCK], [BING, DUCK]):
        await searcher._find_place(page=await searcher.tabs.open_new(), search='tea')
        assert searcher.list_engines() == expected
    assert not searcher.gate.is_closed('Google')


async def test_no_engine_answers(searcher: Searcher):
    """Не ответил никто: поиск не удался, каждый отказ записан."""
    refuse(searcher, {engine.name: VisitError('does not answer') for engine in SEARCH_ENGINES})
    with pytest.raises(VisitError, match='no search engine answers'):
        await searcher._find_place(page=await searcher.tabs.open_new(), search='tea')
    hosts = [deed.host for deed in searcher.deeds]
    assert hosts == ['google.com', 'bing.com', 'duckduckgo.com']


@pytest.mark.parametrize(('url', 'is_blocked'), [
    ('https://www.google.com/sorry/index?continue=https://www.google.com/search', True),
    ('https://www.google.co.uk/sorry/index', True),
    ('https://www.google.com/search?q=sorry/', False),
    ('https://shop.example/sorry/', False),
])
def test_captcha_page_of_google(url: str, is_blocked: bool):
    """Страница «Our systems have detected unusual traffic» узнаётся по адресу."""
    if not is_blocked:
        Searcher._raise_if_blocked(SimpleNamespace(url=url))
        return

    with pytest.raises(ChallengeError):
        Searcher._raise_if_blocked(SimpleNamespace(url=url))


@pytest.mark.parametrize(('url', 'expected'), [
    ('https://www.chefkoch.de/rezepte/1', True),
    ('https://www.google.com/goto?url=CAES', False),
    ('https://www.google.de/url?q=https://www.chefkoch.de', False),
    ('https://consent.google.com/m?continue=x', False),
    ('https://googlesites.example/', True),
    ('about:blank', False),
])
def test_tab_that_has_left_google(url: str, expected: bool):
    """Адрес /goto ещё Google, сайт это только чужой адрес."""
    assert Searcher._is_there(engine=GOOGLE, url=url) is expected


@pytest.mark.parametrize(('place', 'expected'), [
    ('https://www.chefkoch.de › rezepte › suppe', 'chefkoch.de'),
    ('www.bbc.co.uk/food', 'bbc.co.uk'),
    ('https://кулинар.рф › супы', 'кулинар.рф'),
    ('29K+ views · 1 year ago', ''),
    ('2.6K+ likes · 2 years ago', ''),
])
def test_site_of_result(place: str, expected: str):
    """Сайт берётся из строки над названием: сам адрес Google прячет."""
    assert Searcher._parse_host(place) == expected


async def test_results_for_guests(searcher: Searcher, monkeypatch: pytest.MonkeyPatch):
    """Соцсети с окном входа, ролики и файлы не открываются, первые места берутся чаще."""
    places = [
        '29K+ views · 1 year ago',
        'https://www.facebook.com › groups',
        'https://shop.example › soup',
        'https://x.com › status',
        'https://pdf.example › menu.pdf',
        'https://blog.example › soup',
        'https://m.youtube.com › watch',
    ]
    monkeypatch.setattr(
        'antidetect.warm_up.search.PageScripts',
        SimpleNamespace(
            find=AsyncMock(),
            read=AsyncMock(return_value=places),
            find_element=AsyncMock(),
        ),
    )
    page = SimpleNamespace(
        locator=lambda _: SimpleNamespace(first=SimpleNamespace(wait_for=AsyncMock())),
    )
    counts = Counter()
    for _ in range(300):
        searcher.seen_places.clear()
        counts[(await searcher._choose_result(page=page, engine=GOOGLE)).host] += 1
    assert set(counts) == {'shop.example', 'blog.example'}
    assert counts['shop.example'] > counts['blog.example']

    # Тот же сайт второй раз за прогрев не открывается.
    searcher.seen_places.clear()
    found = [await searcher._choose_result(page=page, engine=GOOGLE) for _ in range(3)]
    assert {result.host for result in found[:2]} == set(counts)
    assert found[2] is None


async def test_opened_result_is_read(searcher: Searcher):
    """Время поиска вышло, пока открывался сайт: на него всё равно смотрят, а не сразу уходят."""
    opened = SimpleNamespace(url='https://shop.example/soup')
    result = SimpleNamespace(link=None, host='shop.example')
    searcher._choose_result = AsyncMock(return_value=result)
    searcher.tabs.follow = AsyncMock(return_value=opened)
    searcher.reader = SimpleNamespace(arrive=AsyncMock(), browse=AsyncMock())
    for limit_s in (-3.0, 40.0):
        assert await searcher._open_result(page=opened, engine=GOOGLE, limit_s=limit_s) is opened
        read_s = searcher.reader.browse.await_args.kwargs['limit_s']
        assert max(limit_s, 5.0) <= read_s <= max(limit_s, 14.0)


class FakeEntry:
    """Поле поиска: помнит набранное."""

    def __init__(self):
        self.typed = []

    async def wait_for(self, timeout: float):
        """Поле есть сразу."""

    async def fill(self, text: str, timeout: float):
        """Набирает текст."""
        self.typed.append(text)


class FakeSuggestions:
    """Подсказки под полем, без текстов их нет."""

    def __init__(self, texts: list[str]):
        self.texts = texts
        self.first = self
        self.clicked = []

    async def wait_for(self, timeout: float):
        """Ждёт первую подсказку."""
        if not self.texts:
            raise PlaywrightError('Timeout 2500ms exceeded')

    async def all_inner_texts(self) -> list[str]:
        """Тексты подсказок."""
        return self.texts

    def nth(self, index: int) -> SimpleNamespace:
        """Подсказка по номеру."""
        async def click(timeout: float):
            self.clicked.append(self.texts[index])

        return SimpleNamespace(click=click)


async def ask(
    search: str,
    texts: list[str],
    language: str = 'en',
    own_searches: tuple[str, ...] = (),
) -> tuple[str, list[str], str]:
    """Набирает запрос. Отдаёт набранное, нажатые клавиши и подсказку, взятую мышью."""
    entry = FakeEntry()
    suggestions = FakeSuggestions(texts)
    keys = []

    async def press(key: str):
        keys.append(key)

    search_field = SearchField(
        clock=Clock(),
        language=language,
        word_filter=WordFilter(language),
        own_searches=list(own_searches),
    )
    await search_field.ask(
        page=SimpleNamespace(keyboard=SimpleNamespace(press=press)),
        entry=entry,
        suggestions=suggestions,
        search=search,
    )

    return entry.typed[0], keys, ''.join(suggestions.clicked)


async def test_beginning_takes_suggestion():
    """К «how to cook » добавлена одна буква, конец взят из подсказок мышью или стрелками."""
    random.seed(3)
    ways = Counter()
    for _ in range(40):
        typed, keys, clicked = await ask('how to cook ', ['how to cook salmon', 'how to cook rice'])
        assert len(typed) == len('how to cook ') + 1
        if clicked:
            assert not keys
        else:
            assert keys in (['ArrowDown', 'Enter'], ['ArrowDown', 'ArrowDown', 'Enter'])
        ways['mouse' if clicked else 'keys'] += 1
    assert min(ways.values()) > 5


async def test_beginning_without_suggestions():
    """Подсказок нет: лишняя буква стирается, запрос уходит и без неё."""
    typed, keys, _ = await ask('how to cook ', [])
    assert typed.startswith('how to cook ')
    assert keys == ['Backspace', 'Enter']


async def test_own_words_are_typed_whole():
    """Запрос человека уходит слово в слово, готовый запрос профиля иногда длиннее."""
    words = 'camping with a dog'
    longer = [f'{words} in winter']
    own = [await ask(words, longer, own_searches=(words,)) for _ in range(30)]
    assert own == [(words, ['Enter'], '')] * 30
    habits = [await ask(words, longer) for _ in range(60)]
    assert {typed for typed, _, _ in habits} == {words}
    assert 5 < sum(answer != own[0] for answer in habits) < 40


@pytest.mark.parametrize(('language', 'letters'), [
    ('ru', 'абвгдежзиклмнопрстуфхцчшэ'),
    ('zh-TW', ''),
    ('pt-BR', 'abcdefghijklmnoprstuvw'),
])
async def test_letter_after_beginning(language: str, letters: str):
    """Буква после начала запроса из алфавита языка, у китайского её нет."""
    typed, _, _ = await ask('a ', [], language=language)
    assert typed.removeprefix('a ') in letters


async def test_every_search_is_counted(searcher: Searcher):
    """Запрос и похожий поиск под выдачей оба идут в счёт этого IP, а без места похожего поиска нет: Google встретил бы капчей и человека."""
    searcher.search_field = SimpleNamespace(
        ask=AsyncMock(),
        word_filter=SimpleNamespace(is_wanted=bool),
        click_timeout_ms=1.0,
    )
    searcher.reader = SimpleNamespace(read=AsyncMock())
    searcher._wait_for_answer = searcher._find_results = AsyncMock()
    searcher._read_words = AsyncMock(return_value='tea')
    related = FakeSuggestions(['green tea'])
    page = SimpleNamespace(url='https://www.google.com/', locator=lambda _: related)
    engine = GOOGLE._replace(questions='')
    await searcher._search_with(page=page, engine=engine, search='tea')
    assert len(searcher.gate.searched_at) == 1
    await searcher._ask_further(page=page, engine=engine)
    assert len(searcher.gate.searched_at) == 2
    searcher.gate.max_searches = 2
    await searcher._ask_further(page=page, engine=engine)
    assert related.clicked == ['green tea']


async def test_searches_of_one_address(monkeypatch: pytest.MonkeyPatch):
    """За час с одного IP уходит тридцать поисков, через час места снова есть."""
    now = SimpleNamespace(s=1000.0)
    monkeypatch.setattr('antidetect.warm_up.search_gate.monotonic', lambda: now.s)
    gate = SearchGate()
    for _ in range(30):
        assert gate.has_place()
        gate.add_search()
        now.s += 60.0
    assert not gate.has_place()
    now.s += 60.0 * 31
    assert gate.has_place()


async def test_refusal_lasts_some_hours(monkeypatch: pytest.MonkeyPatch):
    """Google закрыт для этого IP шесть часов, Bing это не касается."""
    now = SimpleNamespace(s=1000.0)
    monkeypatch.setattr('antidetect.warm_up.search_gate.monotonic', lambda: now.s)
    gate = SearchGate()
    gate.close('Google')
    now.s += 60 * 60 * 5.9  # 5.9 часа
    assert gate.is_closed('Google')
    assert not gate.is_closed('Bing')
    now.s += 60 * 60 * 0.2  # 12 минут
    assert not gate.is_closed('Google')
