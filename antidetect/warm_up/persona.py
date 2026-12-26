from antidetect.warm_up.structures import Persona, WarmUpPlan


class PersonaMaker:
    """
    Maker of the habits of a profile out of the places of its country.
    """

    def draw(
        self,
        profile_id: str,
        country_code: str | None,
        languages: list[str],
        plan: WarmUpPlan,
    ) -> Persona:
        """
        Draw the habits of a profile, its id always gives the same ones.
        """
        raise NotImplementedError
