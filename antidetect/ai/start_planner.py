import asyncio
from datetime import datetime, timedelta

from loguru import logger

from antidetect.ai.service import AiService, AiUnavailableError
from antidetect.ai.structures import AiRun, AiTask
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

    async def _start(self, task: AiTask) -> str:
        """
        Start a task and return why it does not start.
        """
        runs: list[AiRun] = self.service.list_runs(task.task_id)
        if any(self.service.is_busy(run) for run in runs):
            return 'the runs of its last start still work'

        try:
            await self.service.start(task)

        except AiUnavailableError as error:
            return str(error)

        return ''

    async def start_due(self):
        """
        Start the tasks whose time has come, one that is long past waits for the person.
        """
        now: datetime = utc_now()
        for task in self.service.list_tasks():
            due_at: datetime | None = task.planned.next_at
            if not due_at or due_at > now:
                continue

            self._save(
                task=task,
                changes={
                    'next_at': task.plan.find_next(now),
                    'missed_at': None,
                    'problem': '',
                },
            )
            problem: str = 'ABS was closed or the computer slept'
            if now - due_at <= self.late_limit:
                logger.info('Task starts by its plan', task=task.title[:80])
                problem = await self._start(task)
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
                await self.service.start(task)

            except AiUnavailableError as error:
                problems.append(f'{task.title[:80]}: {error}')

        return problems
