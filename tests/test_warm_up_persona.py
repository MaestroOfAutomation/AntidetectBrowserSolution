import random
import re
from itertools import combinations

import pytest

from antidetect.warm_up.persona import PersonaMaker
from antidetect.warm_up.structures import Persona, WarmUpPlan
from antidetect.warm_up.wishes import Wishes

GERMAN = ['de-DE', 'de', 'en-US', 'en']


@pytest.fixture(scope='module')
def maker() -> PersonaMaker:
    """Один на все проверки: файл мест большой."""
    return PersonaMaker()


def draw(
    maker: PersonaMaker,
    key: str = 'profile-7',
    country_code: str | None = 'DE',
    languages: list[str] | None = None,
    **plan: list[str],
) -> Persona:
    """Привычки профиля."""
    return maker.draw(
        key=key,
        country_code=country_code,
        languages=languages or GERMAN,
        plan=WarmUpPlan(**plan),
    )


def test_habits_stay(maker: PersonaMaker):
    """Тот же профиль в другом прогреве любит те же сайты и темы."""
    assert draw(maker) == draw(PersonaMaker())


def test_habits_of_profiles_differ(maker: PersonaMaker):
    """У сорока профилей одной страны нет двух одинаковых наборов, общего в парах меньшая часть."""
    personas = [draw(maker, key=f'profile-{number}') for number in range(40)]
    for name in ('sites', 'searches', 'videos'):
        habits = [getattr(persona, name) for persona in personas]
        assert len({tuple(sorted(habit)) for habit in habits}) == len(personas)
        shares = [
            len(set(first) & set(second)) / len(first)
            for first, second in combinations(habits, 2)
        ]
        assert sum(shares) / len(shares) < 0.7


@pytest.mark.parametrize(('languages', 'expected'), [
    (['de-AT', 'de', 'en'], 'de'),
    (['pt-BR', 'pt'], 'pt-BR'),
    (['pt-PT', 'pt'], 'pt'),
    (['zh-TW', 'zh'], 'zh-TW'),
    # Для исландского списков нет, вторым языком в браузере стоит датский.
    (['is-IS', 'is', 'da'], 'da'),
    (['is-IS'], 'en'),
    ([], 'en'),
])
def test_language_of_searches(maker: PersonaMaker, languages: list[str], expected: str):
    """Искать на первом языке браузера, для которого есть списки, без них на английском."""
    persona = maker.draw(key='1', country_code='DE', languages=languages, plan=WarmUpPlan())
    assert persona.language == expected


@pytest.mark.parametrize(('country_code', 'languages', 'expected'), [
    ('FR', GERMAN, 'FR'),
    (None, GERMAN, 'DE'),
    (None, ['en'], None),
])
def test_country_of_sites(
    maker: PersonaMaker,
    country_code: str | None,
    languages: list[str],
    expected: str | None,
):
    """Страна выхода важнее языка, без выхода её говорит язык."""
    persona = draw(maker, country_code=country_code, languages=languages)
    local_sites = set(maker.places['sites_by_country'].get(expected, []))
    assert persona.country_code == expected
    assert bool(local_sites & set(persona.sites)) is bool(expected)


def test_country_without_sites(maker: PersonaMaker):
    """Для страны без своего списка остаются сайты всего мира."""
    persona = draw(maker, country_code='AQ')
    assert len(persona.sites) == maker.site_count
    assert set(persona.sites) <= set(maker.places['world_sites'])


def test_own_wishes_come_first(maker: PersonaMaker):
    """Свои запросы и сайты стоят в начале, привычки профиля идут между ними."""
    persona = draw(
        maker,
        sites=['shop.example', 'blog.example'],
        searches=['camping mit hund', 'zelt kaufen'],
    )
    assert persona.sites[0] == 'shop.example'
    assert persona.sites[2] == 'blog.example'
    assert persona.searches[0:3:2] == ['camping mit hund', 'zelt kaufen']
    assert persona.sites[1] in maker.places['sites_by_country']['DE']


def test_places_are_complete(maker: PersonaMaker):
    """У каждого языка хватает запросов и роликов, у каждой страны сайтов, сайт записан именем."""
    places = maker.places
    assert set(places['searches_by_language']) == set(places['videos_by_language'])
    for searches in places['searches_by_language'].values():
        assert len(set(searches)) == len(searches) >= maker.search_count * 2
    for videos in places['videos_by_language'].values():
        assert len(set(videos)) == len(videos) >= maker.video_count * 2
    for sites in [places['world_sites'], *places['sites_by_country'].values()]:
        assert len(set(sites)) == len(sites) >= maker.site_count
        assert all(re.fullmatch(r'[a-z0-9-]+(\.[a-z0-9-]+)+', site) for site in sites)


def test_own_wishes_are_done_first():
    """Каждое своё желание исполняется один раз, привычка между ними проскакивает редко."""
    random.seed(4)
    own = [f'own {number}' for number in range(20)]
    wishes = Wishes(own=own, habits=['tea', 'milk', *own])
    drawn = [wishes.draw() for _ in range(40)]
    assert sorted(wish for wish in drawn if wish in own) == sorted(own)
    assert max(drawn.index(wish) for wish in own) < 34
    assert drawn[-1] in ('tea', 'milk')


def test_habits_come_again_in_new_order():
    """Когда привычки кончились, они идут снова: до конца круга ни одна не повторяется."""
    habits = ['tea', 'milk', 'bread', 'salt']
    wishes = Wishes(own=[], habits=habits)
    rounds = [[wishes.draw() for _ in habits] for _ in range(8)]
    assert all(sorted(circle) == sorted(habits) for circle in rounds)
    assert len({tuple(circle) for circle in rounds}) > 1
