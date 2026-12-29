import asyncio
from datetime import datetime, timedelta

from loguru import logger

from antidetect.ai.service import AiService, AiUnavailableError
from antidetect.ai.structures import AiRun, AiTask, PlannedStart, StartPlan
from antidetect.structures import utc_now


class StartPlanner:
    """
    Starts of the tasks at the times of their plans.
    """

    def __init__(self, service: AiService):
        self.service: AiService = service
        self.check_interval_s: float = 5.0
        self.late_limit: timedelta = timedelta(minutes=15)

    def _save(self, task: AiTask, changes: dict[str, object]):
        """
        Save what has changed in the planned start of a task, the person can edit it meanwhile.
        """
        saved: AiTask | None = self.service.task_by_id.get(task.task_id)
        if saved:
            saved.planned = saved.planned.model_copy(update=changes)
            self.service.save_task(saved)

    def _claim(self, task: AiTask, next_at: datetime | None) -> bool:
        """
        Move a task to its next start, one that another app has changed is taken as it is there.
        """
        with self.service.manager.store.lock_schedule():
            saved: AiTask | None = self.service.find_saved_task(task)
            if not saved:
                # Another app with this data folder has deleted its 'task.json'.
                task.planned = PlannedStart()
                return False

            if saved != task:
                self.service.task_by_id[task.task_id] = saved
            if saved.planned.next_at != task.planned.next_at:
                return False

            self._save(task=task, changes={'next_at': next_at})

        return True

    async def _start_left(self, task: AiTask, is_planned: bool):
        """
        Start a task in the profiles that it still has.
        """
        await self.service.start(
            task=task,
            row_ids=self.service.list_left_rows(task) or None,
            is_planned=is_planned,
        )

    async def _start(self, task: AiTask) -> str:
        """
        Start a task and return why it does not start.
        """
        runs: list[AiRun] = self.service.list_runs(task.task_id)
        if any(self.service.is_busy(run) for run in runs):
            if task.plan.interval_min:
                return ''

            return 'the runs of its last start still work'

        logger.info('Task starts by its plan', task=task.title[:80])
        try:
            await self._start_left(task=task, is_planned=True)

        except AiUnavailableError as error:
            return str(error)

        return ''

    async def _start_late(self, task: AiTask, now: datetime) -> str:
        """
        Start a task whose time is long past, one with times of the clock waits for the person.
        """
        if not task.plan.interval_min:
            return 'ABS was closed or the computer slept'

        return await self._start(task) if task.plan.is_open(now) else ''

    @staticmethod
    def _find_next(
        plan: StartPlan,
        due_at: datetime,
        now: datetime,
    ) -> datetime | None:
        """
        Return the start after this one, starts that were missed do not pile up.
        """
        next_at: datetime | None = plan.find_next(due_at)
        if next_at and next_at <= now:
            return plan.find_next(now)

        return next_at

    async def start_due(self):
        """
        Start the tasks whose time has come.
        """
        now: datetime = utc_now()
        for task in self.service.list_tasks():
            due_at: datetime | None = task.planned.next_at
            if not due_at or due_at > now:
                continue

            next_at: datetime | None = self._find_next(
                plan=task.plan,
                due_at=due_at,
                now=now,
            )
            old_problem: str = task.planned.problem
            if not self._claim(task=task, next_at=next_at):
                continue

            task = self.service.task_by_id[task.task_id]
            if now - due_at <= self.late_limit:
                problem: str = await self._start(task)
            else:
                problem = await self._start_late(task=task, now=now)
            # An interval of 10 minutes tells 'the list emails has 0 fitting lines' once.
            if task.plan.interval_min and problem == old_problem:
                continue

            if problem:
                logger.warning(
                    'Task did not start by its plan',
                    task=task.title[:80],
                    reason=problem,
                )
                self._save(task=task, changes={'missed_at': due_at, 'problem': problem})

    async def start_worker(self):
        """
        Look every few seconds which tasks have to start.
        """
        while not self.service.is_closing:
            try:
                await self.start_due()

            except Exception:
                logger.exception('Failed to start a task by its plan')

            await asyncio.sleep(self.check_interval_s)

    def list_missed(self) -> list[AiTask]:
        """
        Return the tasks whose planned start did not happen, the latest first.
        """
        tasks: list[AiTask] = [
            task
            for task in self.service.list_tasks()
            if task.planned.missed_at
        ]

        return sorted(
            tasks,
            key=lambda task: task.planned.missed_at,
            reverse=True,
        )

    def forget_missed(self, tasks: list[AiTask]):
        """
        Leave the starts that did not happen, the next ones stay planned.
        """
        for task in tasks:
            self._save(task=task, changes={'missed_at': None, 'problem': ''})

    async def start_missed(self, tasks: list[AiTask]) -> list[str]:
        """
        Start the tasks that did not start by themselves and return why some still do not.
        """
        problems: list[str] = []
        for task in tasks:
            try:
                await self._start_left(task=task, is_planned=False)

            except AiUnavailableError as error:
                problems.append(f'{task.title[:80]}: {error}')

        return problems
