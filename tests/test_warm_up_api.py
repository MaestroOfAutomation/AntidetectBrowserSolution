import asyncio

import pytest
from aiohttp import ClientSession
from fastapi import FastAPI

from antidetect.ai.service import AiService
from antidetect.gui.api import LocalApi
from antidetect.warm_up.structures import WarmUpStatus
from tests.conftest import serve
from tests.warm_up_browser import BERLIN, WarmUpStand, open_stand


class WarmUpApi:
    """Скрипт, который зовёт API приложения с подставными браузерами."""

    def __init__(self, stand: WarmUpStand, session: ClientSession):
        self.stand = stand
        self.session = session

    async def call(self, method: str, path: str = '', name: str = 'Shop', body: object = None) -> tuple[int, dict]:
        """Ответ адреса прогрева: '/wait?timeout_s=1' профиля Shop."""
        async with self.session.request(method, f'/api/profiles/{name}/warm-up{path}', json=body) as answer:
            return answer.status, await answer.json()


@pytest.fixture
async def api(tmp_path, monkeypatch):
    """Приложение на настоящем порту: прогрев живёт дольше запроса."""
    async with open_stand(tmp_path / 'data', monkeypatch) as stand:
        app = FastAPI()
        LocalApi(manager=stand.manager, ai=AiService(stand.manager), warm_up=stand.service).register(app=app, token=None)
        async with serve(app) as port, ClientSession(f'http://127.0.0.1:{port}') as session:
            yield WarmUpApi(stand, session)


async def test_script_warms_profile_up(api: WarmUpApi):
    """Запуск, ход, ожидание, которое не дождалось, и конец с числами."""
    profile = api.stand.add_profile('Shop')
    body = {'minutes': 5, 'videos': False, 'searches': [' camping with a dog '], 'sites': ['https://Shop.example/sale?a=1'], 'headless': True}
    status, answer = await api.call('POST', body=body)
    plan = {'minutes': 5, 'videos': False, 'searches': ['camping with a dog'], 'sites': ['shop.example']}
    assert (status, answer['status'], answer['plan'], answer['headless']) == (200, 'waiting', plan, True)
    run = api.stand.service.run_by_profile[profile.profile_id]
    await api.stand.wait_for(run, WarmUpStatus.WORKING)
    _, answer = await api.call('GET')
    assert (answer['status'], answer['ended_at']) == ('working', None)
    assert [deed['text'] for deed in answer['deeds']] == ['how to cook salmon', 'chefkoch.de', 'shop.example', 'How to tie a tie']
    status, answer = await api.call('GET', '/wait?timeout_s=0.05')
    assert (status, answer) == (408, {'detail': 'Shop still warms up after 0.05 seconds', 'code': 'wait_timeout'})
    api.stand.ending.set()
    status, answer = await api.call('GET', '/wait')
    counts = [answer[f'{kind}_count'] for kind in ('search', 'site', 'video')]
    assert (status, answer['status'], answer['reason'], counts) == (200, 'done', '', [1, 1, 1])


async def test_body_can_be_left_out(api: WarmUpApi):
    """Без тела прогрев такой, как в окне: десять минут, с видео, с окном."""
    api.stand.add_profile('Shop')
    status, answer = await api.call('POST')
    assert (status, answer['plan'], answer['headless']) == (200, {'minutes': 10, 'videos': True, 'searches': [], 'sites': []}, False)


async def test_stop_waits_for_browser(api: WarmUpApi):
    """«Stop» отвечает, когда профиль свободен. Остановить остановленный не ошибка."""
    profile = api.stand.add_profile('Shop')
    await api.call('POST')
    await api.stand.wait_for(api.stand.service.run_by_profile[profile.profile_id], WarmUpStatus.WORKING)
    for _ in range(2):
        status, answer = await api.call('POST', '/stop')
        assert (status, answer['status']) == (200, 'stopped')
        assert not api.stand.manager.is_open(profile.profile_id)


async def test_stop_of_profile_empties_queue(api: WarmUpApi):
    """Скрипт остановил профиль, который ждал прогрева: через минуту его браузер сам не откроется."""
    runs = [api.stand.start(api.stand.add_profile(name), parallel=1) for name in ('Shop', 'Mail')]
    await api.stand.wait_for(runs[0], WarmUpStatus.WORKING)
    async with api.session.post('/api/profiles/Mail/stop') as answer:
        assert (answer.status, (await answer.json())['status']) == (200, 'stopped')
    assert [run.status for run in runs] == [WarmUpStatus.WORKING, WarmUpStatus.STOPPED]


@pytest.mark.parametrize(('method', 'path'), [('GET', ''), ('GET', '/wait'), ('POST', '/stop')])
async def test_profile_without_warm_up(api: WarmUpApi, method: str, path: str):
    """Нет профиля и нет прогрева: два разных отказа."""
    api.stand.add_profile('Shop')
    status, answer = await api.call(method, path)
    assert (status, answer['code']) == (404, 'warm_up_not_found')
    assert answer['detail'] == 'Shop has had no warm-up since the app started: POST /api/profiles/Shop/warm-up starts one'
    status, answer = await api.call(method, path, name='nobody')
    assert (status, answer['code']) == (404, 'profile_not_found')


async def test_refusals_have_codes(api: WarmUpApi):
    """Открытый профиль, второй прогрев и пропавший прокси."""
    shop, lost = api.stand.add_profile('Shop'), api.stand.add_profile('Lost', geo=BERLIN)
    assert (await api.call('POST', name='Lost'))[1] == {
        'detail': (
            'Lost has no proxy now, and sites know it from DE Berlin: give it a proxy or allow a new exit'
        ),
        'code': 'new_exit',
    }
    assert (await api.call('POST', name='Lost', body={'allow_new_exit': True}))[0] == 200
    await api.stand.manager.start(shop.profile_id)
    status, answer = await api.call('POST')
    assert (status, answer) == (409, {'detail': 'Shop is open: close it before a warm-up', 'code': 'profile_open'})
    await api.stand.wait_for(api.stand.service.run_by_profile[lost.profile_id], WarmUpStatus.WORKING)
    status, answer = await api.call('POST', name='Lost', body={'allow_new_exit': True})
    assert (status, answer) == (409, {'detail': 'Lost is warming up already', 'code': 'profile_busy'})


@pytest.mark.parametrize(('body', 'loc', 'text'), [
    ({'minutes': 0}, ['body', 'minutes'], 'greater than or equal to 1'),
    ({'parallel': 0}, ['body', 'parallel'], 'greater than or equal to 1'),
    ({'searches': ['']}, ['body', 'searches', 0], 'at least 1 character'),
    ({'sites': ['shop.example', 'file:///etc/passwd']}, ['body', 'sites', 1], '"file:///etc/passwd" is not a site'),
    ({'sites': ['127.0.0.1:8188']}, ['body', 'sites', 0], '"127.0.0.1:8188" is not a public site. Write one like shop.example.'),
    ({'minuts': 5}, ['body', 'minuts'], 'Known: allow_new_exit, headless, minutes, parallel, searches, sites, videos'),
])
async def test_wrong_body_is_explained(api: WarmUpApi, body: dict, loc: list, text: str):
    """Отказ называет поле, строку списка и что в ней не так."""
    api.stand.add_profile('Shop')
    status, answer = await api.call('POST', body=body)
    [problem] = answer['detail']
    assert (status, answer['code'], problem['loc']) == (422, 'invalid_request', loc)
    assert text in problem['msg']
    await asyncio.sleep(0)
    assert api.stand.launches == []
