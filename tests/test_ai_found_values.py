import asyncio
import json
from pathlib import Path

import pytest

from antidetect.ai.next_try import NextTry
from antidetect.ai.service import AiService, AiUnavailableError
from antidetect.ai.shared_tasks import TaskSharing
from antidetect.ai.structures import (
    AiRun,
    AiTask,
    NewProfiles,
    ResultNames,
    RunStatus,
    ValueKind,
    ValueSource,
)
from antidetect.ai.value_book import ValueBook
from antidetect.manager import ProfileManager
from antidetect.structures import AiSource, Profile

FOUND = ValueSource(kind=ValueKind.FOUND)


@pytest.fixture
def service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AiService:
    """Служба с нейросетью и одним профилем, прогоны браузер не открывают."""
    service = AiService(ProfileManager(tmp_path / 'data'))
    service.manager.store.save_profile(Profile(profile_id='ann', name='ann'))
    service.save_source(AiSource(source_id='s1', name='Venice', url='https://ai.example/v1', key='k', model='cheap'))

    async def run_job(run: AiRun, **options):
        await service._prepare_values(run=run, model=None)
        run.status = RunStatus.DONE

    monkeypatch.setattr(service, '_run_job', run_job)
    monkeypatch.setattr('antidetect.ai.service.ChromeSetup.check_browser', lambda setup, browser: None)

    return service


def make_task(**changes) -> AiTask:
    """Задача, где цену находит ИИ, а товар даёт человек."""
    fields = {
        'task_id': 't1',
        'prompt': 'Open the page of {product} and write down {price}.',
        'profile_ids': ['ann'],
        'source_id': 's1',
        'model': 'cheap',
        'source_by_name': {'price': FOUND},
        'text_by_name_by_profile': {'ann': {'product': 'desk lamp'}},
    }

    return AiTask(**(fields | changes))


@pytest.mark.parametrize(('prompt', 'names'), [
    ('Write down {price}', ['price']),
    ('Open {product}, write down the {price}, its {delivery cost} and {day}.', ['price', 'delivery cost', 'day']),
    ('Write down: {price}; then close the page', ['price']),
    ('Write down {price} and close the page', ['price']),
    ('Write down {price}\nClose the page', ['price']),
    ('Запиши {цена} и {дата}', ['цена', 'дата']),
    ('Открой {товар} и выпишите {цена}, {срок}', ['цена', 'срок']),
    ('Знайди {товар} і запиши {ціна}', ['ціна']),
    ('Notiere {Preis} und {Datum}', ['Preis', 'Datum']),
    ('Notez le {prix} et la {date}', ['prix', 'date']),
    ('Anota el {precio} y la {fecha}', ['precio', 'fecha']),
    ('Anote o {preço} e a {data}', ['preço', 'data']),
    ('{fiyat} ve {tarih} not et', ['fiyat', 'tarih']),
    ('Ghi lại {giá} và {ngày}', ['giá', 'ngày']),
    ('打开{商品}，记下{价格}和{日期}', ['价格', '日期']),
    ('{価格}と{日付}を記録して', ['価格', '日付']),
    ('{가격}과 {날짜}를 적어줘', ['가격', '날짜']),
    # Человек даёт эти сам: слова после них говорят, куда, или глагол другой.
    ('Write down {comment} in the field of the order', []),
    ('Запиши {отзыв} в поле', []),
    ('Write down the price of {product}', []),
    ('Find {product}', []),
    ('Log in with {email} and write down the balance', []),
    ('Search for {product}, open it and write down {product}', []),
])
def test_names_found_by_run(prompt: str, names: list[str]):
    """Имена сразу после «write down» находит ИИ, остальные даёт человек, на каждом языке окна."""
    found_names = [name for name in ValueBook.list_names(prompt) if ValueBook.is_found_name(prompt=prompt, name=name)]
    assert found_names == names


async def test_model_gets_word_without_braces(service: AiService):
    """Прогону уходит тот же текст, что без скобок, и значение не требуется, а товар без значения не пускает."""
    runs = await service.start(make_task())
    await asyncio.gather(*service.job_by_run_id.values())
    assert runs[0].entries[0].text == 'Open the page of {product} and write down price.'
    assert runs[0].text_by_name == {'product': 'desk lamp'}
    assert ValueBook.list_names(runs[0].entries[0].text) == ['product']
    with pytest.raises(AiUnavailableError, match='{product} has no value'):
        service.raise_if_unready(make_task(text_by_name_by_profile={}), row_ids=['ann'])


async def test_way_of_last_run_stays(service: AiService):
    """Текст задачи тот же: путь удачного прогона остаётся, со словом вместо скобок его меняет только правка текста."""
    runs = await service.start(make_task())
    await asyncio.gather(*service.job_by_run_id.values())
    assert not service._is_task_rewritten(runs[0])
    service.save_form(make_task(prompt='Write down {price} and {day}'))
    assert service._is_task_rewritten(runs[0])


async def test_next_try_does_not_ask_for_it(service: AiService):
    """«Try again» показывает только то, что дал человек."""
    runs = await service.start(make_task())
    await asyncio.gather(*service.job_by_run_id.values())
    next_try = NextTry(run=runs[0], task=service.task_by_id['t1'], profile=service.manager.store.get_profile('ann'))
    assert list(next_try.value_by_name) == ['product']
    assert next_try.prompt == runs[0].entries[0].text


async def test_next_try_of_earlier_version(service: AiService):
    """Задача 6.2 держит {price} как «впечатываю сам»: новая попытка о цене не спрашивает, сама задача прежняя."""
    runs = await service.start(make_task())
    await asyncio.gather(*service.job_by_run_id.values())
    task = make_task(source_by_name={'price': ValueSource()})
    profile = service.manager.store.get_profile('ann')
    next_try = NextTry(run=runs[0], task=task, profile=profile)
    assert list(next_try.value_by_name) == ['product']
    assert next_try.prompt == 'Open the page of {product} and write down price.'
    assert task.source_by_name == {'price': ValueSource()}
    runs[0].text_by_name['price'] = '5 €'
    assert list(NextTry(run=runs[0], task=task, profile=profile).value_by_name) == ['product', 'price']


def test_name_of_profile_cannot_have_it(service: AiService):
    """Имя нового профиля нужно до прогона, а цену ИИ ещё не нашёл."""
    task = make_task(uses_new_profiles=True, new_profiles=NewProfiles(name='Shop {price}'))
    assert service.profile_maker.list_name_values(task) == ['product']
    assert service.profile_maker.find_name_problem(task).endswith('the AI finds it only in the run')


def test_shared_task_keeps_it(service: AiService):
    """Другой человек получает тот же выбор вместе с именами столбцов и ничего для цены не выбирает."""
    task = make_task(result_names=ResultNames(prompt='Open the page of {product} and write down price.', names=['price'], looks=[]))
    service.save_task(task)
    sharing = TaskSharing(service)
    shared = sharing.parse(sharing.share(task, has_experience=True, has_values=False).model_dump_json())
    assert shared.task.source_by_name['price'].kind is ValueKind.FOUND
    assert shared.task.result_names.names == ['price']
    assert sharing.list_missing(shared) == ['the profiles', 'the text of {product}']
    assert 'price: found by the AI' in sharing.describe(shared)


def test_task_of_earlier_version(service: AiService):
    """Нетронутая задача 6.2 с пустым {price} прежняя: по расписанию она, как и там, не запускается."""
    task = make_task(source_by_name={'price': ValueSource()})
    service.save_task(task)
    saved = AiService(service.manager).task_by_id['t1']
    assert saved.run_prompt == saved.prompt == task.prompt
    assert json.loads(saved.model_dump_json())['source_by_name']['price']['kind'] == 'own'
    with pytest.raises(AiUnavailableError, match='{price} has no value'):
        service.raise_if_unready(saved, row_ids=['ann'])
