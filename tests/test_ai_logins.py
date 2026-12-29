"""Аккаунты из Logins в задачах: задача берёт только то, что ей дали, а пароля не видит никто."""
from pathlib import Path

import pytest

from antidetect.ai.config_files import ConfigFiles
from antidetect.ai.secret_guard import SecretGuard
from antidetect.ai.service import AiService, AiUnavailableError
from antidetect.ai.shared_tasks import TaskSharing
from antidetect.ai.structures import AiRun, AiTask, EntryKind, RunEntry, ValueKind, ValueSource
from antidetect.ai.value_book import ValueBook
from antidetect.login_vault import LoginVaultError
from antidetect.manager import ProfileManager
from antidetect.structures import Profile, SiteLogin, TwoFactorKey, TypedPart, utc_now

PASSWORD = 'Kq7-violet'
PROMPT = 'Log in at shop.example with {email} and {password}'


@pytest.fixture
def ai(tmp_path: Path) -> AiService:
    """Приложение с тремя профилями и двумя аккаунтами shop.example."""
    manager = ProfileManager(tmp_path / 'data')
    for name in ('one', 'two', 'three'):
        manager.store.save_profile(Profile(profile_id=name, name=name))
    for name in ('ann', 'bob'):
        manager.logins.save_login(
            SiteLogin(login_id=name, site='shop.example', login=f'{name}@mail.example', password=f'{PASSWORD}-{name}'),
        )

    return AiService(manager)


def make_task(login_ids: list[str], **changes) -> AiTask:
    """Задача, где почта и пароль это один аккаунт."""
    source = ValueSource(kind=ValueKind.LOGIN, login_ids=login_ids)

    return AiTask(**({
        'prompt': PROMPT,
        'profile_ids': ['one', 'two'],
        'source_by_name': {
            'email': source,
            'password': source.model_copy(update={'login_part': TypedPart.PASSWORD}),
        },
    } | changes))


async def start(ai: AiService, task: AiTask, profile_id: str, batch_id: str = 'batch') -> AiRun:
    """Прогон, который взял свои значения."""
    run = AiRun(
        task_id=task.task_id,
        batch_id=batch_id,
        profile_id=profile_id,
        profile_name=profile_id,
        model='stub',
        source_by_name=task.source_by_name,
        entries=[RunEntry(kind=EntryKind.PERSON, text=task.prompt)],
    )
    ai.run_by_id[run.run_id] = run
    await ai._prepare_values(run=run, model=None)

    return run


async def test_each_profile_gets_its_login(ai: AiService):
    """Профиль берёт свой прежний аккаунт, остальные по одному свободному, логин и пароль всегда из одной записи."""
    ai.manager.logins.mark_used(login_id='bob', profile_id='one')
    task = make_task(['ann', 'bob'])
    ai.save_task(task)
    runs = [await start(ai, task, profile_id) for profile_id in ('one', 'two')]
    assert [run.login_id_by_name for run in runs] == [
        {'email': 'bob', 'password': 'bob'}, {'email': 'ann', 'password': 'ann'},
    ]
    with pytest.raises(LoginVaultError, match='no free login is left for three'):
        await start(ai, task, 'three')


async def test_password_is_in_no_file(ai: AiService):
    """Прогон знает логин и номер записи, а пароля в нём нет, и модель видит только имя значения."""
    task = make_task(['ann'])
    ai.save_task(task)
    run = await start(ai, task, 'one')
    assert run.text_by_name == {'email': 'ann@mail.example'}
    assert 'password' in run.secret_names
    book = ValueBook(run.text_by_name | {'password': f'{PASSWORD}-ann'}, secret_names=run.secret_names, vault_names=['password'])
    assert book.hide(f'Your password is {PASSWORD}-ann') == 'Your password is {password}'
    files = [path for path in ai.manager.store.data_path.rglob('*') if path.is_file()]
    assert files
    assert not [path for path in files if PASSWORD.encode() in path.read_bytes()]


@pytest.mark.parametrize(('login_ids', 'changes', 'reason'), [
    (['ann', 'bob'], {}, None),
    (['ann'], {}, None),
    ([], {}, 'Choose a login'),
    (['gone'], {}, 'Choose a login'),
    (['ann', 'bob'], {'profile_ids': ['one', 'two', 'three']}, 'no free login is left for three'),
    (['ann', 'bob'], {'profile_ids': [], 'uses_new_profiles': True}, None),
    (['nothing'], {}, 'nothing@mail.example at shop.example has no password'),
])
def test_missing_login_is_named_before_start(ai: AiService, login_ids: list[str], changes: dict, reason: str | None):
    """Аккаунтов не хватает или в них нет пароля: об этом сказано до запуска браузеров."""
    ai.manager.logins.save_login(SiteLogin(login_id='nothing', site='shop.example', login='nothing@mail.example'))
    task = make_task(login_ids, **changes)
    row_ids = ['row1', 'row2'] if task.uses_new_profiles else task.profile_ids
    if not reason:
        ai._raise_if_no_login(task=task, row_ids=row_ids)
        return

    with pytest.raises(AiUnavailableError, match=reason):
        ai._raise_if_no_login(task=task, row_ids=row_ids)


def test_login_limited_to_other_profile_is_not_given(ai: AiService):
    """Запись только для one: задача в two её не получает, даже единственную."""
    book = ai.manager.logins
    book.save_login(book.get_login('ann').model_copy(update={'profile_ids': ['one']}))
    with pytest.raises(AiUnavailableError, match='no free login is left for two'):
        ai._raise_if_no_login(task=make_task(['ann']), row_ids=['one', 'two'])


def test_two_own_logins_need_a_choice(ai: AiService):
    """Профиль пользуется обоими выбранными: приложение не угадывает."""
    for login_id in ('ann', 'bob'):
        ai.manager.logins.mark_used(login_id=login_id, profile_id='one')
    with pytest.raises(AiUnavailableError, match='one uses several of the chosen logins'):
        ai._raise_if_no_login(task=make_task(['ann', 'bob']), row_ids=['one'])


@pytest.mark.parametrize(('host', 'foreign'), [
    ('shop.example', []), ('accounts.shop.example', []), ('named.example', ['password']), ('myshop.example', ['password']),
])
def test_password_goes_only_to_its_site(host: str, foreign: list[str]):
    """Пароль аккаунта печатается на его сайте, а на другом нужен вопрос, даже если сайт назван в задаче."""
    guard = SecretGuard(
        book=ValueBook({'password': PASSWORD}),
        find_trusted_hosts=list,
        on_trust=print,
        site_by_name={'password': 'shop.example'},
    )
    text = 'Log in at shop.example and named.example with {password}'
    assert guard.list_foreign(text='{password}', host=host, task_text=text) == foreign


async def test_used_login_belongs_to_profile(ai: AiService):
    """Пароль напечатан: аккаунт теперь этого профиля. Прогон, который до пароля не дошёл, его не занимает."""
    task = make_task(['ann', 'bob'])
    ai.save_task(task)
    first, second = [await start(ai, task, profile_id) for profile_id in ('one', 'two')]
    ai._mark_logins(run=first, used_names={'password'})
    ai._mark_logins(run=second, used_names=set())
    used = {login.login_id: list(login.used_at_by_profile) for login in ai.manager.logins.list_logins()}
    assert used == {'ann': ['one'], 'bob': []}


async def test_files_leave_without_logins(ai: AiService):
    """Общая задача и перенос настроек не несут ни номеров записей, ни логинов, и об этом сказано."""
    task = make_task(['ann'])
    ai.save_task(task)
    sharing = TaskSharing(ai)
    shared = sharing.share(task=task, has_experience=True, has_values=True)
    exported = await ConfigFiles(ai).export()
    for text in (sharing.generate_file(shared), sharing.describe(shared), exported.text):
        assert 'ann@mail.example' not in text
        assert PASSWORD not in text
    assert all(not source.login_ids for source in shared.task.source_by_name.values())
    assert 'the account for {password}' in sharing.list_missing(shared)


async def test_closed_logins_stop_a_task(ai: AiService, keychain):
    """Доступы закрыты: задача не начинается и говорит, где их открыть."""
    keychain.key_by_id.clear()
    restarted = AiService(ProfileManager(ai.manager.store.data_path))
    with pytest.raises(AiUnavailableError, match='not on this computer'):
        restarted._raise_if_no_login(task=make_task(['ann']), row_ids=['one'])


def test_key_and_password_of_one_login(ai: AiService):
    """Код и пароль берутся из одной записи, а запись без ключа для {code} не подходит."""
    book = ai.manager.logins
    task = make_task(['bob'], prompt=f'{PROMPT}, then {{code}}')
    task.source_by_name['code'] = ValueSource(kind=ValueKind.TWO_FACTOR, login_ids=['bob'])
    with pytest.raises(AiUnavailableError, match='has no 2FA key'):
        ai._raise_if_no_login(task=task, row_ids=['one'])
    book.save_login(book.get_login('bob').model_copy(update={'two_factor': TwoFactorKey(secret='JBSWY3DPEHPK3PXP')}))
    ai._raise_if_no_login(task=task, row_ids=['one'])
    assert book.get_login('bob').changed_at <= utc_now()
