import asyncio
import random
from datetime import datetime, timedelta
from pathlib import Path

from loguru import logger
from pydantic import JsonValue, TypeAdapter, ValidationError

from antidetect.ai.structures import StartPlan
from antidetect.browser import BrowserUnavailableError
from antidetect.constants import WARM_UP_SCHEDULES_FILE
from antidetect.manager import ProfileOpenError
from antidetect.store import ProfileNotFoundError, Store
from antidetect.structures import utc_now
from antidetect.warm_up.service import (
    NewExitError,
    ProfileBusyError,
    WarmUpService,
)
from antidetect.warm_up.structures import WarmUpRequest, WarmUpSchedule


class WarmUpPlanner:
    """
    Warm-ups that start by themselves on the days that a person chose.
    """

    def __init__(self, service: WarmUpService):
        self.service: WarmUpService = service
        self.store: Store = service.manager.store
        self.path: Path = self.store.data_path / WARM_UP_SCHEDULES_FILE
        self.adapter: TypeAdapter[list[WarmUpSchedule]] = TypeAdapter(
            list[WarmUpSchedule],
        )
        self.schedules: list[WarmUpSchedule] = []
        self.check_interval_s: float = 5.0
        self.late_limit: timedelta = timedelta(minutes=15)

    def _save(self):
        """
        Write the schedules.
        """
        Store.write_atomic(
            path=self.path,
            text=self.adapter.dump_json(self.schedules, indent=2).decode(),
        )

    def load(self):
        """
        Read the schedules, a file with a broken one is set aside and the others go on.
        """
        self.schedules = []
        try:
            raw_schedules: list[JsonValue] = TypeAdapter(
                list[JsonValue],
            ).validate_json(self.path.read_bytes())

        except FileNotFoundError:
            return

        except ValidationError:
            self.store.set_aside(self.path)
            return

        for raw_schedule in raw_schedules:
            try:
                self.schedules.append(
                    WarmUpSchedule.model_validate(raw_schedule),
                )

            except ValidationError as error:
                logger.warning('Schedule of a warm-up not read', error=str(error))

        if len(self.schedules) < len(raw_schedules):
            self.store.set_aside(self.path)
            self._save()

    def find(self, profile_id: str) -> WarmUpSchedule | None:
        """
        Return the schedule of a profile, None for a profile that warms up by hand only.
        """
        return next(
            (
                schedule
                for schedule in self.schedules
                if profile_id in schedule.profile_ids
            ),
            None,
        )

    def _take_away(self, profile_ids: list[str]):
        """
        Take profiles out of their schedules, an empty one goes away.
        """
        for schedule in self.schedules:
            schedule.profile_ids = [
                profile_id
                for profile_id in schedule.profile_ids
                if profile_id not in profile_ids
            ]
            schedule.missed_ids = [
                profile_id
                for profile_id in schedule.missed_ids
                if profile_id not in profile_ids
            ]
        self.schedules = [
            schedule
            for schedule in self.schedules
            if schedule.profile_ids
        ]

    def add(
        self,
        profile_ids: list[str],
        plan: StartPlan,
        request: WarmUpRequest,
    ) -> WarmUpSchedule:
        """
        Give profiles one schedule in place of the ones that they had.
        """
        schedule: WarmUpSchedule = WarmUpSchedule(
            profile_ids=profile_ids,
            plan=plan,
            request=request,
            next_at=plan.find_next(utc_now()),
        )
        with self.store.lock_schedule():
            self.load()
            self._take_away(profile_ids)
            self.schedules.append(schedule)
            self._save()

        return schedule

    def remove(self, profile_ids: list[str]):
        """
        Leave the profiles to warm-ups by hand.
        """
        with self.store.lock_schedule():
            self.load()
            self._take_away(profile_ids)
            self._save()

    def switch(self, schedule_id: str, is_on: bool):
        """
        Turn a schedule on or off, one that is off keeps its days and wishes.
        """
        with self.store.lock_schedule():
            self.load()
            for schedule in self.schedules:
                if schedule.schedule_id == schedule_id:
                    schedule.is_on = is_on
                    schedule.next_at = (
                        schedule.plan.find_next(utc_now())
                        if is_on
                        else None
                    )
            self._save()

    def _claim(self, now: datetime) -> list[tuple[WarmUpSchedule, datetime]]:
        """
        Move the schedules whose time has come to their next start, return them with that time.
        """
        due: list[tuple[WarmUpSchedule, datetime]] = []
        with self.store.lock_schedule():
            self.load()
            for schedule in self.schedules:
                if schedule.next_at and schedule.next_at <= now:
                    due.append((schedule, schedule.next_at))
                    schedule.next_at = schedule.plan.find_next(now)
            if due:
                self._save()

        return due

    def _start(
        self,
        profile_ids: list[str],
        request: WarmUpRequest,
    ) -> dict[str, str]:
        """
        Put profiles into the queue and return why some of them do not warm up.
        """
        problem_by_profile: dict[str, str] = {}
        for profile_id in random.sample(profile_ids, len(profile_ids)):
            try:
                self.service.start(profile_id=profile_id, request=request)

            except (ProfileBusyError, ProfileOpenError) as error:
                logger.info('Warm-up left out', reason=str(error))

            except ProfileNotFoundError:
                continue

            except (BrowserUnavailableError, NewExitError) as error:
                logger.warning('Warm-up did not start by its plan', reason=str(error))
                problem_by_profile[profile_id] = str(error)

        return problem_by_profile

    def _miss(
        self,
        schedule: WarmUpSchedule,
        due_at: datetime,
        problem_by_profile: dict[str, str],
    ):
        """
        Remember a start that did not happen until the person has read about it.
        """
        with self.store.lock_schedule():
            self.load()
            for saved in self.schedules:
                if saved.schedule_id == schedule.schedule_id:
                    saved.missed_at = due_at
                    saved.missed_ids = list(problem_by_profile)
                    saved.problem = next(iter(problem_by_profile.values()), '')
            self._save()

    def start_due(self):
        """
        Warm up the profiles whose time has come.
        """
        now: datetime = utc_now()
        for schedule, due_at in self._claim(now):
            profile_ids: list[str] = [
                profile_id
                for profile_id in schedule.profile_ids
                if profile_id in self.store.profile_by_id
            ]
            problem_by_profile: dict[str, str] = dict.fromkeys(
                profile_ids,
                'ABS was closed or the computer slept',
            )
            if now - due_at <= self.late_limit:
                logger.info('Warm-up starts by its plan', profile_count=len(profile_ids))
                problem_by_profile = self._start(
                    profile_ids=profile_ids,
                    request=schedule.request,
                )
            if problem_by_profile:
                self._miss(
                    schedule=schedule,
                    due_at=due_at,
                    problem_by_profile=problem_by_profile,
                )

    async def start_worker(self):
        """
        Look every few seconds which profiles have to warm up.
        """
        while True:
            try:
                self.start_due()

            except Exception:
                logger.exception('Failed to start a warm-up by its plan')

            await asyncio.sleep(self.check_interval_s)

    def list_missed(self) -> list[WarmUpSchedule]:
        """
        Return the schedules whose start did not happen, the latest first.
        """
        return sorted(
            (schedule for schedule in self.schedules if schedule.missed_ids),
            key=lambda schedule: schedule.missed_at,
            reverse=True,
        )

    def forget_missed(self):
        """
        Leave the starts that did not happen, the next ones stay planned.
        """
        with self.store.lock_schedule():
            self.load()
            for schedule in self.schedules:
                schedule.missed_ids = []
            self._save()

    def start_missed(self) -> list[str]:
        """
        Warm up the profiles that did not start by themselves, return why some still do not.
        """
        problems: list[str] = []
        for schedule in self.list_missed():
            problem_by_profile: dict[str, str] = self._start(
                profile_ids=schedule.missed_ids,
                request=schedule.request,
            )
            self._miss(
                schedule=schedule,
                due_at=schedule.missed_at,
                problem_by_profile=problem_by_profile,
            )
            problems += problem_by_profile.values()

        return problems
