import asyncio

import pytest

from antidetect.ai.run_queue import RunQueue, RunSlot
from antidetect.ai.structures import AiRun


class Places:
    """Очередь, в которой видно, кто работает и в каком порядке начинал."""

    def __init__(self):
        self.paused_models: set[str] = set()
        self.full_batches: set[str] = set()
        self.queue = RunQueue(is_paused=lambda run: run.model in self.paused_models, on_work=self.take_work)
        self.is_working = False
        self.begun: list[str] = []
        self.jobs: list[asyncio.Task] = []

    def take_work(self, is_working: bool):
        """Работает ли хоть один прогон: пока да, компьютер не засыпает."""
        self.is_working = is_working

    async def work(self, slot: RunSlot):
        """Ждёт место и записывает, что дождался."""
        await slot.acquire()
        self.begun.append(slot.run.profile_name)

    def add(self, name: str, batch: str, limit: int, profile: str = '', model: str = 'm', is_continued: bool = False) -> RunSlot:
        """Ставит прогон в очередь, он сразу просит место."""
        run = AiRun(task_id='t', profile_id=profile or name, profile_name=name, batch_id=batch, model=model)
        slot = self.queue.join(run=run, limit=limit, is_continued=is_continued)
        self.jobs.append(asyncio.create_task(self.work(slot)))

        return slot

    async def find_begun(self) -> list[str]:
        """Кто начал с прошлого раза."""
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        begun, self.begun = self.begun, []

        return begun


@pytest.fixture
def places() -> Places:
    """Пустая очередь."""
    return Places()


async def test_starts_share_their_places(places: Places):
    """Пять задач по три прогона сразу: браузеров три, а не пятнадцать."""
    for batch in 'abcde':
        for number in range(3):
            places.add(name=f'{batch}{number}', batch=batch, limit=3)
    assert await places.find_begun() == ['a0', 'a1', 'a2']


async def test_small_start_beside_long_one(places: Places):
    """В очереди сотня прогонов, человек запустил ещё один: он идёт следующим, а не последним."""
    slots = [places.add(name=f'a{number}', batch='a', limit=2) for number in range(100)]
    places.add(name='b0', batch='b', limit=1)
    assert await places.find_begun() == ['a0', 'a1']
    slots[0].leave()
    assert await places.find_begun() == ['b0']
    slots[1].leave()
    assert await places.find_begun() == ['a2']


async def test_starts_get_places_alternately(places: Places):
    """Одно место на два запуска: они идут по очереди, хотя первый раньше занял всю очередь."""
    slots = {name: places.add(name=name, batch=name[0], limit=1) for name in ('a0', 'a1', 'a2', 'b0', 'b1')}
    order = []
    for _ in slots:
        [name] = await places.find_begun()
        order.append(name)
        slots[name].leave()
    assert order == ['a0', 'b0', 'a1', 'b1', 'a2']


async def test_start_has_no_more_than_it_may(places: Places):
    """Второму запуску можно пять сразу, а первому по-прежнему только один."""
    slots = [places.add(name=f'a{number}', batch='a', limit=1) for number in range(3)]
    for number in range(6):
        places.add(name=f'b{number}', batch='b', limit=5)
    assert await places.find_begun() == ['a0', 'b0', 'b1', 'b2', 'b3']
    slots[0].leave()
    assert await places.find_begun() == ['a1']


async def test_answered_run_goes_first(places: Places):
    """Человек прислал код из письма: прогон получает первое же место, а не ждёт ещё сотню прогонов."""
    slots = [places.add(name=f'a{number}', batch='a', limit=1) for number in range(5)]
    assert await places.find_begun() == ['a0']
    slots[0].release()
    assert await places.find_begun() == ['a1']
    places.jobs.append(asyncio.create_task(places.work(slots[0])))
    assert await places.find_begun() == []
    slots[1].leave()
    assert await places.find_begun() == ['a0']


@pytest.mark.parametrize(('browser', 'limit', 'count'), [('abs 159', 1, 20), ('abs 159', 30, 30), ('', 1, 50)])
async def test_unanswered_runs_do_not_fill_memory(places: Places, browser: str, limit: int, count: int):
    """Каждый прогон открыл браузер, спросил и ждёт человека: после двадцати новые не открываются. Без браузера ждать можно любому числу."""
    slots = [places.add(name=f'a{number}', batch='a', limit=limit) for number in range(50)]
    begun = []
    while names := await places.find_begun():
        for name in names:
            slot = slots[int(name[1:])]
            slot.run.browser = browser
            slot.release()
        begun += names
    assert len(begun) == count
    assert places.queue.needs_answers() is (count < 50)
    places.jobs.append(asyncio.create_task(places.work(slots[0])))
    assert await places.find_begun() == ['a0']
    slots[0].leave()
    assert await places.find_begun() == ([f'a{count}'] if browser else [])


async def test_continued_run_goes_first(places: Places):
    """Человек нажал «Go on» и ждёт у экрана: место достаётся этому прогону первым."""
    slots = [places.add(name=f'a{number}', batch='a', limit=1) for number in range(3)]
    places.add(name='old', batch='a', limit=1, is_continued=True)
    assert await places.find_begun() == ['a0']
    slots[0].leave()
    assert await places.find_begun() == ['old']


async def test_profile_has_one_run(places: Places):
    """Профиль занят другой задачей, хотя та и ждёт ответа человека: его прогон стоит, остальные идут."""
    first = places.add(name='a0', batch='a', limit=3, profile='ann')
    assert await places.find_begun() == ['a0']
    first.release()
    places.add(name='b0', batch='b', limit=3, profile='ann')
    places.add(name='b1', batch='b', limit=3, profile='bob')
    assert await places.find_begun() == ['b1']
    first.leave()
    assert await places.find_begun() == ['b0']


async def test_paused_ai_holds_no_place(places: Places):
    """У одного ИИ кончились деньги: его прогоны стоят, место занимает прогон с другим ИИ."""
    places.paused_models = {'dear'}
    places.add(name='a0', batch='a', limit=1, model='dear')
    second = places.add(name='b0', batch='b', limit=1, model='own')
    assert await places.find_begun() == ['b0']
    second.leave()
    assert await places.find_begun() == []
    places.paused_models = set()
    places.queue.give_places()
    assert await places.find_begun() == ['a0']


async def test_stopped_run_leaves_no_hole(places: Places):
    """Прогон остановили в очереди и в тот миг, когда место уже его: оно достаётся следующему."""
    slots = [places.add(name=f'a{number}', batch='a', limit=1) for number in range(4)]
    assert await places.find_begun() == ['a0']
    places.jobs[1].cancel()
    await asyncio.sleep(0)
    slots[1].leave()
    slots[0].leave()
    places.jobs[2].cancel()
    await asyncio.sleep(0)
    slots[2].leave()
    assert await places.find_begun() == ['a3']
    assert not places.queue.last_given_by_batch.keys() - {'a'}
    slots[3].leave()
    assert (places.queue.slots, places.queue.last_given_by_batch) == ([], {})


async def test_waiting_runs_let_computer_sleep(places: Places):
    """Прогон ждёт ответа человека или свою нейросеть: компьютер может уснуть. Работает хоть один: не может."""
    places.paused_models.add('silent')
    asking = places.add(name='a0', batch='a', limit=1)
    places.add(name='b0', batch='b', limit=1, model='silent')
    await places.find_begun()
    assert places.is_working
    asking.release()
    assert not places.is_working
    places.paused_models.clear()
    places.queue.give_places()
    assert places.is_working
    for slot in list(places.queue.slots):
        slot.leave()
    assert not places.is_working


async def test_full_start_begins_no_runs(places: Places):
    """Запуск истратил разрешённое: начатый прогон доделывает и после вопроса получает место, новые ждут слова."""
    places.queue.is_start_full = lambda run: run.batch_id in places.full_batches
    slots = [places.add(name=f'a{number}', batch='a', limit=2) for number in range(4)]
    assert await places.find_begun() == ['a0', 'a1']
    places.full_batches = {'a'}
    slots[0].release()
    places.jobs.append(asyncio.create_task(places.work(slots[0])))
    slots[1].leave()
    places.add(name='b0', batch='b', limit=2)
    assert await places.find_begun() == ['a0', 'b0']
    assert [run.profile_name for run in places.queue.list_stopped()] == ['a2', 'a3']
    places.full_batches = set()
    slots[0].leave()
    assert await places.find_begun() == ['a2']
