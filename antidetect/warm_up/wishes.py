import random


class Wishes:
    """
    List of what is left to do, the wishes of a person go before the habits of the profile.
    """

    def __init__(self, own: list[str], habits: list[str]):
        self.own: list[str] = random.sample(own, len(own))
        self.habits: list[str] = [
            habit
            for habit in habits
            if habit not in own
        ] or own
        self.rest: list[str] = []
        self.habit_share: float = 0.25

    def draw_habit(self) -> str:
        """
        Return the next habit, none comes again before all the others.
        """
        if not self.rest:
            self.rest = random.sample(self.habits, len(self.habits))

        return self.rest.pop()

    def draw(self, is_own: bool = False) -> str:
        """
        Return the next wish, a habit slips in between unless only the own ones count.
        """
        if self.own and (is_own or random.random() > self.habit_share):
            return self.own.pop()

        return self.draw_habit()
