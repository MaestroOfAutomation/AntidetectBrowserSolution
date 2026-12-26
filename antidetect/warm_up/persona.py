import json
import random
from collections.abc import Iterable
from functools import cached_property

from pydantic import JsonValue

from antidetect.warm_up.constants import PLACES_PATH, SPARE_LANGUAGE
from antidetect.warm_up.structures import Persona, WarmUpPlan


class PersonaMaker:
    """
    Maker of the habits of a profile out of the places of its country.
    """

    def __init__(self):
        self.search_count: int = 16
        self.video_count: int = 10
        self.site_count: int = 9
        self.world_site_count: int = 3

    @cached_property
    def places(self) -> dict[str, JsonValue]:
        """
        Read the sites by country and the searches by language.
        """
        return json.loads(PLACES_PATH.read_text(encoding='utf-8'))

    def _choose_language(self, languages: list[str]) -> str:
        """
        Return the first language of a browser that has searches: ['de-AT', 'en'] -> 'de'.
        """
        for language in languages:
            for name in (language, language.partition('-')[0]):
                if name in self.places['searches_by_language']:
                    return name

        return SPARE_LANGUAGE

    @staticmethod
    def _choose_country(
        country_code: str | None,
        languages: list[str],
    ) -> str | None:
        """
        Return the country of a profile, or the one of its first language: 'de-AT' -> 'AT'.
        """
        if country_code:
            return country_code

        regions: list[str] = [
            language.rpartition('-')[2]
            for language in languages
            if '-' in language
        ]

        return regions[0] if regions else None

    @staticmethod
    def _draw_some(
        habits: Iterable[str],
        count: int,
        rng: random.Random,
    ) -> list[str]:
        """
        Draw some of the habits, all of them when they are few.
        """
        ordered: list[str] = sorted(set(habits))

        return rng.sample(ordered, min(count, len(ordered)))

    @staticmethod
    def mix(own: list[str], habits: list[str]) -> list[str]:
        """
        Put the wishes of a person between habits: ['a', 'b'] and ['x', 'y', 'z'] -> 'axbyz'.
        """
        mixed: list[str] = []
        for index in range(max(len(own), len(habits))):
            mixed += own[index:index + 1] + habits[index:index + 1]

        return list(dict.fromkeys(mixed))

    def draw(
        self,
        key: str,
        country_code: str | None,
        languages: list[str],
        plan: WarmUpPlan,
    ) -> Persona:
        """
        Draw the habits of a profile, its key always gives the same ones.
        """
        rng: random.Random = random.Random(f'warm-up {key}')
        language: str = self._choose_language(languages)
        country: str | None = self._choose_country(
            country_code=country_code,
            languages=languages,
        )
        local_sites: list[str] = self._draw_some(
            habits=self.places['sites_by_country'].get(country, []),
            count=self.site_count,
            rng=rng,
        )
        world_sites: list[str] = self._draw_some(
            habits=set(self.places['world_sites']) - set(local_sites),
            count=(
                self.world_site_count
                if local_sites
                else self.site_count
            ),
            rng=rng,
        )
        searches: list[str] = self._draw_some(
            habits=self.places['searches_by_language'][language],
            count=self.search_count,
            rng=rng,
        )
        videos: list[str] = self._draw_some(
            habits=self.places['videos_by_language'].get(language, searches),
            count=self.video_count,
            rng=rng,
        )

        return Persona(
            language=language,
            country_code=country,
            searches=self.mix(own=plan.searches, habits=searches),
            videos=videos,
            sites=self.mix(
                own=plan.sites,
                habits=[*local_sites, *world_sites],
            ),
        )
