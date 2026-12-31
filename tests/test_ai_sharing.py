"""Автоматизация для другого человека: что в ней уходит, чего в ней нет никогда и чем она становится у получателя."""

import json
import re
from pathlib import Path

import pytest

from antidetect.ai.config_files import ConfigFormatError
from antidetect.ai.path import PathBook
from antidetect.ai.shared_tasks import TaskSharing
from antidetect.ai.structures import (
    ActionKind,
    AiRun,
    AiTask,
    EntryKind,
    NewProfiles,
    NumberChoice,
    PathAction,
    PathTurn,
    ResultChoice,
    ResultNames,
    RunEntry,
    RunStatus,
    StartPlan,
    TaskPath,
    ValueKind,
    ValueSource,
)
from antidetect.ai.value_book import ValueBook
from antidetect.gui.state import GuiState
from antidetect.manager import ProfileManager
from antidetect.structures import AiSource, ProxyEntry

PROMPT = 'Sign up on shop.example with {email} and {password}, take {phone}'
OPENROUTER = 'https://openrouter.ai/api/v1'
# Поля файла без слов человека: виды, адреса поставщиков, хеши страниц, даты.
TECHNICAL_FIELDS = frozenset({'login_part',
    'kind', 'version', 'ai_url', 'model', 'do', 'browser', 'platform', 'after_run', 'page_key', 'hash_by_name', 'proxy',
    'product', 'country', 'prefix', 'symbols', 'separator', 'file_format', 'updated_at', 'clock_times',
    'first_time', 'last_time',
})
SECRETS = ('sk-ann', 'Kq7-pass', 'ann@mail.example', 'proxy-pass', 'typed-text', 'bank.example', 'profile-of-ann')


def make_app(folder: Path) -> GuiState:
    """Приложение с пустой папкой данных."""
    return GuiState(ProfileManager(folder))


def make_task(**changes) -> AiTask:
    """Задача, которая уже многому научилась."""
    fields = {
        'task_id': '0000000a',
        'name': 'Accounts',
        'prompt': PROMPT,
        'uses_new_profiles': True,
        'new_profiles': NewProfiles(count=2, name='Shop {email}', proxy='proxy-ann'),
        'profile_ids': ['profile-of-ann'],
        'source_id': 'ai-ann',
        'model': 'vendor/small',
        'source_by_name': {
            'email': ValueSource(kind=ValueKind.LIST, list_name='emails', part=1),
            'password': ValueSource(kind=ValueKind.PASSWORD, length=20, max_length=20),
            'phone': ValueSource(kind=ValueKind.NUMBER),
        },
        'text_by_name_by_profile': {'new-1': {'email': 'typed-text'}, 'profile-of-ann': {'email': 'typed-text'}},
        'notes': 'The code comes to ann@mail.example in a minute',
        'path': TaskPath(
            run_id='run-1',
            prompt=PROMPT,
            hash_by_name={'email': 'e' * 64, 'password': 'f' * 64, 'phone': 'a' * 64},
            turns=[PathTurn(page_key='b' * 64, actions=[
                PathAction(do=ActionKind.TYPE, role='textbox', name='Email', nearby='Sign up', text='{email}'),
                PathAction(do=ActionKind.CLICK, role='button', name='Next'),
            ])],
        ),
        'trusted_hosts': ['bank.example'],
        'number': NumberChoice(product='shop', service_title='Shop', country='england', country_title='England', operator='virtual4', max_price=0.4),
        'plan': StartPlan(week_days=[0, 3]),
    }

    return AiTask(**(fields | changes))


@pytest.fixture
def ann(tmp_path: Path) -> GuiState:
    """Приложение отправителя: ключ, прокси, прогон с паролем, правила и заметки о двух сайтах."""
    state = make_app(tmp_path / 'ann')
    store = state.manager.store
    store.save_settings(store.settings.model_copy(update={'ai_rules': 'Never subscribe'}))
    store.take_proxies([ProxyEntry(proxy_id='proxy-ann', url='socks5://ann:proxy-pass@203.0.113.7:1080')])
    state.ai.save_source(AiSource(source_id='ai-ann', name='Key of Ann', url=OPENROUTER, key='sk-ann', model='vendor/small'))
    state.ai.save_task(make_task())
    state.ai._save_run(AiRun(
        task_id='0000000a',
        profile_id='p1',
        profile_name='profile-of-ann',
        model='vendor/small',
        status=RunStatus.DONE,
        text_by_name={'email': 'ann@mail.example', 'password': 'Kq7-pass'},
        secret_names=['password'],
        hosts=['shop.example', 'mail.example'],
        entries=[RunEntry(kind=EntryKind.PERSON, text=PROMPT)],
    ))
    state.ai.lists.save(list_name='emails', lines=[f'user{number}@mail.example:pw{number}' for number in range(7)])
    state.ai.sites.save(host='shop.example', text='Close the window for ann@mail.example first')
    state.ai.sites.save(host='mail.example', text='The code is in the first letter')
    state.ai.sites.save(host='other.example', text='Notes of another task')

    return state


@pytest.fixture
def bob(tmp_path: Path) -> GuiState:
    """Приложение получателя: свой ключ OpenRouter и ничего больше."""
    state = make_app(tmp_path / 'bob')
    state.ai.save_source(AiSource(source_id='ai-bob', name='Bob', url=OPENROUTER, key='sk-bob', model='vendor/big'))

    return state


def share(state: GuiState, has_experience: bool = True, has_values: bool = False) -> str:
    """Код, который отправитель вставляет в мессенджер."""
    sharing = TaskSharing(state.ai)
    task = state.ai.task_by_id['0000000a']

    return sharing.generate_code(sharing.share(task=task, has_experience=has_experience, has_values=has_values))


def take(state: GuiState, text: str) -> AiTask:
    """Задача, которая появилась у получателя, и после перезапуска тоже."""
    sharing = TaskSharing(state.ai)
    task_id = sharing.take(sharing.parse(text)).task_id

    return make_app(state.manager.store.data_path).ai.task_by_id[task_id]


def test_other_person_gets_same_task(ann: GuiState, bob: GuiState):
    """У получателя та же задача: текст, профили, откуда значения, модель, заметки, путь и заметки о её сайтах."""
    task = take(bob, share(ann))
    assert (task.name, task.prompt, task.model) == ('Accounts', PROMPT, 'vendor/small')
    assert (task.source_id, task.new_profiles.count, task.new_profiles.name) == ('ai-bob', 2, 'Shop {email}')
    assert task.source_by_name == ann.ai.task_by_id['0000000a'].source_by_name
    assert task.notes == 'Never subscribe\nThe code comes to {email} in a minute'
    assert [action.text for turn in task.path.turns for action in turn.actions] == ['{email}', '']
    texts = {host: notes.text for host, notes in bob.ai.sites.notes_by_host.items()}
    assert texts == {'shop.example': 'Close the window for {email} first', 'mail.example': 'The code is in the first letter'}


@pytest.mark.parametrize('has_experience', [True, False])
def test_no_secret_leaves(ann: GuiState, has_experience: bool):
    """Ключа, прокси, паролей, почты, профилей и доверенных сайтов отправителя в файле нет, хешей паролей тоже."""
    sharing = TaskSharing(ann.ai)
    shared = sharing.share(task=ann.ai.task_by_id['0000000a'], has_experience=has_experience, has_values=False)
    for text in (sharing.generate_file(shared), sharing.describe(shared)):
        assert [secret for secret in SECRETS if secret in text] == []
        assert 'user1@' not in text
        assert not re.search(r'e{64}|f{64}|a{64}', text)
        assert ('Never subscribe' in text) is has_experience
        assert ('first letter' in text) is has_experience


def list_texts(part: object) -> list[str]:
    """Все слова файла, кроме служебных полей."""
    if isinstance(part, dict):
        return [text for name, value in part.items() if name not in TECHNICAL_FIELDS for text in list_texts(value)]

    if isinstance(part, list):
        return [text for value in part for text in list_texts(value)]

    return [part] if isinstance(part, str) and part else []


def test_everything_that_goes_out_is_shown(ann: GuiState):
    """Человек видит до отправки каждый текст файла: ни одно поле не уходит молча."""
    ann.ai.save_task(make_task(
        prompt=f'{PROMPT}, write {{first name}}, {{city}} and the order number',
        path=make_task().path.model_copy(update={'prompt': f'{PROMPT}, write {{first name}}, {{city}} and the order number'}),
        source_by_name=make_task().source_by_name | {'first name': ValueSource(kind=ValueKind.MADE, wish='a German name')},
        text_by_name_by_profile={'new': {'city': 'Berlin'}, 'new-2': {'city': 'Kiel'}},
        result_names=ResultNames(prompt=f'{PROMPT}, write {{first name}}, {{city}} and the order number', names=['order number'], looks=['a red cover']),
        result_choice=ResultChoice(columns=['value: email', 'found: order number']),
    ))
    ann.ai.lists.save(list_name='emails', lines=['user1@mail.example', 'user2@mail.example'])
    sharing = TaskSharing(ann.ai)
    shared = sharing.share(task=ann.ai.task_by_id['0000000a'], has_experience=True, has_values=True)
    texts = list_texts(json.loads(sharing.generate_file(shared)))
    shown = sharing.describe(shared)
    assert {'Accounts', 'Shop {email}', 'a German name', 'Berlin', 'Kiel', 'order number', 'a red cover', 'user2@mail.example'} <= set(texts)
    assert [text for text in texts if text not in shown] == []


def test_leftovers_of_other_texts_stay_here(ann: GuiState):
    """Что осталось от прежнего текста и прежнего выбора, форма не показывает, и в файле этого нет."""
    ann.ai.save_task(make_task(
        prompt='Open shop.example with {email}',
        uses_new_profiles=False,
        source_by_name={
            'email': ValueSource(kind=ValueKind.OWN, list_name='old list', wish='old wish'),
            'old name': ValueSource(kind=ValueKind.MADE, wish='old wish'),
            'old mail': ValueSource(kind=ValueKind.LIST, list_name='old list'),
        },
        text_by_name_by_profile={'new': {'email': 'old text', 'old name': 'old text'}},
        result_names=ResultNames(prompt='old prompt', names=['old result'], looks=['old mark']),
        new_profiles=NewProfiles(name='old template'),
        path=TaskPath(prompt='old prompt', turns=make_task().path.turns),
        number=NumberChoice(product='old', service_title='old service'),
    ))
    ann.ai.lists.save(list_name='old list', lines=['old line'])
    sharing = TaskSharing(ann.ai)
    assert not sharing.has_values(ann.ai.task_by_id['0000000a'])
    shared = sharing.share(task=ann.ai.task_by_id['0000000a'], has_experience=True, has_values=True)
    assert 'old' not in sharing.generate_file(shared)
    assert not shared.task.path.turns


def test_field_of_later_version_stays_here(ann: GuiState):
    """Поле задачи, которого в списке разрешённых нет, наружу не уходит: ни новое, ни из более новой версии."""
    ann.ai.save_task(AiTask.model_validate(make_task().model_dump() | {'secret_of_5_0': 'Kq7-pass'}))
    sharing = TaskSharing(ann.ai)
    shared = sharing.share(task=ann.ai.task_by_id['0000000a'], has_experience=True, has_values=True)
    fields = json.loads(sharing.generate_file(shared))['task']
    assert 'secret_of_5_0' not in fields
    assert {'task_id', 'profile_ids', 'trusted_hosts', 'planned', 'created_at'}.isdisjoint(fields)


def test_task_does_nothing_by_itself(ann: GuiState, bob: GuiState):
    """Чужая задача не стартует по расписанию, не доверяет сайтам отправителя и не снимает номер без выбора."""
    task = take(bob, share(ann))
    assert (task.plan.week_days, task.planned.next_at, task.trusted_hosts) == ([], None, [])
    assert (task.number.product, task.number.country, task.number.is_complete) == ('shop', 'england', False)
    assert not bob.manager.store.settings.ai_rules
    assert TaskSharing(bob.ai).list_missing(TaskSharing(bob.ai).parse(share(ann))) == [
        'a proxy for the new profiles',
        'a list for {email}',
        'a number of 5sim for {phone}',
        'when it starts by itself',
    ]


async def test_start_waits_for_proxy(ann: GuiState, bob: GuiState):
    """Отправитель ходил через прокси: без своего прокси получатель не выйдет в сеть со своим IP незаметно."""
    task = take(bob, share(ann))
    task.source_by_name = {}
    task.prompt = 'Open shop.example'
    with pytest.raises(RuntimeError, match='choose another one'):
        await bob.ai.start(task)
    assert not bob.manager.store.profile_by_id


def test_path_is_used_by_new_values(ann: GuiState, bob: GuiState):
    """Путь отправителя годится получателю со своими значениями, пока их только печатают."""
    path = take(bob, share(ann)).path
    path.hash_by_name = {'email': path.hash_by_name['email']}
    path.prompt = 'Sign up with {email}'
    values = ValueBook({'email': 'bob@mail.example'})
    book = PathBook(path=path, prompt='Sign up with {email}', rules='', book=values)
    assert len(book.known_turns) == 1
    assert book.has_new_values
    # По своим правилам получателя отправитель не ходил.
    assert not PathBook(path=path, prompt='Sign up with {email}', rules='No newsletters', book=values).known_turns


@pytest.mark.parametrize(('has_values', 'texts'), [(False, {}), (True, {'new-1': {'city': 'Berlin'}})])
def test_values_go_only_when_asked(ann: GuiState, bob: GuiState, has_values: bool, texts: dict):
    """Списки и вписанные значения новых профилей уходят только с галочкой, значения сохранённого профиля никогда."""
    ann.ai.save_task(make_task(
        prompt=f'{PROMPT}, write {{city}}',
        text_by_name_by_profile={'new-1': {'city': 'Berlin'}, 'profile-of-ann': {'city': 'Kiel'}},
    ))
    code = share(ann, has_values=has_values)
    task = take(bob, code)
    assert task.text_by_name_by_profile == texts
    assert len(bob.ai.lists.read('emails')) == (7 if has_values else 0)
    shared = TaskSharing(bob.ai).parse(code)
    assert ('a list for {email}' in TaskSharing(bob.ai).list_missing(shared)) is not has_values
    assert ('… and 2 more' in TaskSharing(bob.ai).describe(shared)) is has_values


def test_list_of_other_person_stays_apart(ann: GuiState, bob: GuiState):
    """У получателя свой список emails: чужие строки ложатся рядом, задача берёт их, повторный импорт третьего не заводит."""
    bob.ai.lists.save(list_name='emails', lines=['bob@mail.example:pw'])
    for _ in range(2):
        task = take(bob, share(ann, has_values=True))
        assert task.source_by_name['email'].list_name == 'emails 2'
    assert bob.ai.lists.read('emails') == ['bob@mail.example:pw']
    assert bob.ai.lists.list_names() == ['emails', 'emails 2']


def test_lists_with_close_names_do_not_mix(ann: GuiState, bob: GuiState):
    """У получателя свой emails, чужой становится emails 2, а в задаче есть ещё один emails 2: строки у своих значений."""
    ann.ai.lists.save(list_name='emails 2', lines=['spare@mail.example'])
    ann.ai.save_task(make_task(
        prompt=f'{PROMPT}, the spare one is {{spare}}',
        source_by_name={
            'email': ValueSource(kind=ValueKind.LIST, list_name='emails'),
            'spare': ValueSource(kind=ValueKind.LIST, list_name='emails 2'),
        },
    ))
    bob.ai.lists.save(list_name='emails', lines=['bob@mail.example:pw'])
    task = take(bob, share(ann, has_values=True))
    lines = [bob.ai.lists.read(task.source_by_name[name].list_name)[0] for name in ('email', 'spare')]
    assert lines == ['user0@mail.example:pw0', 'spare@mail.example']


def test_own_notes_about_site_stay(ann: GuiState, bob: GuiState):
    """Свои заметки о сайте чужая автоматизация не заменяет."""
    bob.ai.sites.save(host='shop.example', text='My notes')
    take(bob, share(ann))
    assert bob.ai.sites.find_text('shop.example') == 'My notes'


@pytest.mark.parametrize(('url', 'model'), [('https://api.venice.ai/api/v1', ''), (OPENROUTER, 'vendor/small')])
def test_model_needs_same_provider(ann: GuiState, bob: GuiState, url: str, model: str):
    """Модель отправителя остаётся, только если у получателя тот же поставщик: имена моделей у них разные."""
    [source] = bob.manager.store.settings.ai_sources
    bob.ai.save_source(source.model_copy(update={'url': url}))
    task = take(bob, share(ann))
    assert (task.model, bool(task.source_id)) == (model, bool(model))


def test_address_of_own_server_stays_here(ann: GuiState):
    """Адрес своего сервера с моделью не уходит, адрес известного поставщика уходит."""
    sharing = TaskSharing(ann.ai)
    task = ann.ai.task_by_id['0000000a']
    assert sharing.share(task=task, has_experience=True, has_values=False).ai_url == OPENROUTER
    [source] = ann.manager.store.settings.ai_sources
    ann.ai.save_source(source.model_copy(update={'url': 'http://192.0.2.10:8080/v1'}))
    assert sharing.share(task=task, has_experience=True, has_values=False).ai_url == ''


@pytest.mark.parametrize('wrap', [
    lambda code: f'  {code}\n',
    lambda code: '\n'.join(re.findall(r'.{1,60}', code)),
    lambda code: f'```\n{code}\n```',
])
def test_code_survives_messenger(ann: GuiState, bob: GuiState, wrap):
    """Код с переносами, пробелами и обратными кавычками мессенджера читается как целый."""
    assert take(bob, wrap(share(ann))).prompt == PROMPT


def test_file_is_read_too(ann: GuiState, bob: GuiState):
    """Текст файла вставляют в то же поле."""
    sharing = TaskSharing(ann.ai)
    shared = sharing.share(task=ann.ai.task_by_id['0000000a'], has_experience=True, has_values=False)
    assert take(bob, sharing.generate_file(shared)).prompt == PROMPT


@pytest.mark.parametrize(('text', 'reason'), [
    ('Hello', 'no automation'),
    ('[]', 'no automation'),
    ('abs-automation:', 'cut off'),
    ('abs-automation:Kq7%', 'cut off'),
    ('{"kind": "abs-config", "version": "4.1.0"}', 'import it in Settings'),
    ('{"kind":"abs-profiles","format_number":2,"version":"6.2.0"}\n\ufffd\ufffd', 'import it in Settings'),
    ('{"kind": "abs-automation", "version": "1.0.0"}', 'damaged'),
    ('{"kind": "abs-automation", "version": "1.0.0", "task": {"source_by_name": {"email": 5}}}', 'damaged'),
    ('{"kind": "abs-automation", "version": "99.0.0"}', 'from version 99.0.0: update the app'),
])
def test_text_that_is_no_automation(bob: GuiState, text: str, reason: str):
    """На любой другой текст ответ словами, что с ним не так."""
    with pytest.raises(ConfigFormatError, match=reason):
        TaskSharing(bob.ai).parse(text)


@pytest.mark.parametrize('length', [40, 401, 640])
def test_cut_code_is_named(ann: GuiState, bob: GuiState, length: int):
    """Мессенджер обрезал код: сказано, что он не целый."""
    with pytest.raises(ConfigFormatError, match='cut off'):
        TaskSharing(bob.ai).parse(share(ann)[:length])


def test_huge_code_stops_at_limit(ann: GuiState, bob: GuiState):
    """Код, который распаковался бы в гигабайты, останавливается на пределе."""
    sharing = TaskSharing(bob.ai)
    sharing.size_limit = 100
    with pytest.raises(ConfigFormatError, match='cut off'):
        sharing.parse(share(ann))


def test_task_id_of_file_is_not_used(ann: GuiState, bob: GuiState):
    """Подделанный id не выводит папку задачи наружу и не заменяет чужую задачу получателя."""
    sharing = TaskSharing(ann.ai)
    shared = sharing.share(task=ann.ai.task_by_id['0000000a'], has_experience=True, has_values=False)
    content = json.loads(sharing.generate_file(shared))
    content['task'] |= {'task_id': '../../x', 'trusted_hosts': ['evil.example'], 'profile_ids': ['p1']}
    task = take(bob, json.dumps(content))
    assert re.fullmatch(r'[0-9a-f]{8}', task.task_id)
    assert (task.trusted_hosts, task.profile_ids) == ([], [])
