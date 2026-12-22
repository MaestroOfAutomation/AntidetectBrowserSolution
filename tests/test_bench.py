import json
import shutil
import subprocess

import pytest

from bench.checks import Check, check_cdp_leaks, check_surface
from bench.report import FAIL, GRADERS, PASS, SITE_TITLES, WARN, grade
from bench.sites import HELPERS, SITES

WAF_SITE_IDS: tuple[str, ...] = ('cloudflare-challenge', 'turnstile', 'datadome', 'akamai', 'human', 'aws-waf')


def test_every_site_has_title_and_grader():
    """У каждого сайта бенча есть строка в таблице отчёта и своя оценка."""
    for spec in SITES:
        assert spec.id in SITE_TITLES, spec.id
        assert spec.id in GRADERS, spec.id


def test_site_ids_unique():
    """Имена сайтов не повторяются: по ним сливаются прогоны с --only."""
    ids: list[str] = [spec.id for spec in SITES]

    assert len(ids) == len(set(ids))


@pytest.mark.parametrize('site_id', WAF_SITE_IDS)
def test_waf_grade_follows_score(site_id: str):
    """Защита от ботов: пропустила — ✅, блок или нет вердикта — ❌, сайт не открылся — ⚠️."""
    assert grade({'id': site_id, 'ok': True, 'verdict': 'passed | HTTP 200', 'score': 0}) == PASS
    assert grade({'id': site_id, 'ok': True, 'verdict': 'blocked: 403 | HTTP 403', 'score': 1}) == FAIL
    assert grade({'id': site_id, 'ok': False, 'verdict': '', 'score': None}) == WARN


@pytest.mark.skipif(not shutil.which('node'), reason='нужен node')
def test_scripts_compile():
    """Скрипты сайтов собираются в функцию так же, как их оборачивает раннер."""
    sources: dict[str, str] = {spec.id: f'(async () => {{ {HELPERS}\n{spec.extract}\n}})' for spec in SITES}
    sources.update({f'{spec.id}:ready': f'() => ({spec.ready})' for spec in SITES if spec.ready})
    program: str = (
        'const sources = ' + json.dumps(sources) + ';\n'
        'for (const [id, source] of Object.entries(sources)) {\n'
        '  try { new Function("return " + source); } catch (error) { console.log(id + ": " + error.message); process.exitCode = 1; }\n'
        '}\n'
    )
    # Через stdin: в командной строке Windows скрипт не поместится.
    result = subprocess.run(['node', '-'], input=program, capture_output=True, text=True, encoding='utf-8', timeout=30)

    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(('leaks', 'is_passed'), [
    ({'inheritedStack': 0, 'builtinGetter': 0, 'tableMs': 0.03}, True),
    ({'inheritedStack': 1, 'builtinGetter': 0, 'tableMs': 0.03}, False),
    ({'inheritedStack': 0, 'builtinGetter': 0, 'tableMs': 10.5}, False),
])
def test_cdp_leak_check(leaks: dict[str, float], is_passed: bool):
    """Сработавшая ловушка или медленный console.table — у страницы есть клиент с Runtime.enable."""
    checks: list[Check] = []
    check_cdp_leaks(check_id='cdp_runtime_leak_absent', leaks=leaks, checks=checks)
    assert [check.passed for check in checks] == [is_passed]


@pytest.mark.parametrize(('brand', 'major', 'has_trials', 'passed'), [
    ('Google Chrome', 159, True, [True, True, True]),
    ('Google Chrome', 159, False, [False, False, True]),
    ('Google Chrome', 156, False, [True, True, True]),
    ('Chromium', 159, False, []),
])
def test_surface_as_in_google_chrome(brand: str, major: int, has_trials: bool, passed: list[bool]):
    """Что живой Chrome показывает странице, зависит от его версии, а настоящий Chromium живёт без исследований Google."""
    main = {'ua': f'Chrome/{major}.0.0.0', 'uaData': {'brands': [{'brand': brand, 'version': str(major)}]}}
    surface = {'fence': not has_trials, 'globalPrivacyControl': has_trials, 'hrefTranslate': True}
    checks: list[Check] = []
    check_surface(main=main, surface=surface, checks=checks)
    assert [check.passed for check in checks] == passed
