"""Markdown table of bench runs side by side: python -m bench.report legacy-mac chrome-mac ... > report.md"""

import json
import re
import sys
from pathlib import Path

from bench.checks import evaluate_probe

OUT_PATH = Path(__file__).parent / 'out'

SITE_TITLES: dict[str, str] = {
    'probe': 'Own probe (37 consistency checks)',
    'sannysoft': 'bot.sannysoft.com',
    'creepjs': 'CreepJS',
    'rebrowser': 'rebrowser bot-detector',
    'browserscan': 'BrowserScan',
    'pixelscan': 'Pixelscan',
    'deviceandbrowserinfo': 'deviceandbrowserinfo.com',
    'fingerprint-playground': 'Fingerprint Pro playground',
    'iphey': 'iphey.com',
    'incolumitas': 'bot.incolumitas.com',
    'brotector': 'Brotector',
    'browserleaks-webgl': 'BrowserLeaks WebGL',
}

PASS, WARN, FAIL, INFO = '✅', '⚠️', '❌', 'ℹ️'


def number(pattern: str, text: str) -> int | None:
    found = re.search(pattern, text)
    return int(found.group(1)) if found else None


def grade_creepjs(result: dict) -> str:
    verdict: str = result['verdict']
    if (number(r'(?<!like-)headless (\d+)%', verdict) or 0) > 0 or (number(r'stealth (\d+)%', verdict) or 0) > 0:
        return FAIL

    return WARN if (number(r'red sections (\d+)', verdict) or 0) > 0 else PASS


def grade_incolumitas(result: dict) -> str:
    fails: list[str] = result.get('details', {}).get('fails', [])
    if not fails:
        return PASS

    return WARN if fails == ['old.fpscanner.WEBDRIVER'] else FAIL


GRADERS = {
    'probe': lambda result: PASS if result['score'] == 0 else FAIL,
    'sannysoft': lambda result: PASS if result['score'] == 0 else FAIL,
    'creepjs': grade_creepjs,
    'rebrowser': lambda result: FAIL if result['score'] else (WARN if 'yellow' in result['verdict'] else PASS),
    'browserscan': lambda result: PASS if result['verdict'].startswith('Normal') and not result['score'] else FAIL,
    'pixelscan': lambda result: PASS if result['verdict'].startswith('consistent') else FAIL,
    'deviceandbrowserinfo': lambda result: PASS if 'human' in result['verdict'].lower() else FAIL,
    'fingerprint-playground': lambda result: PASS if result['verdict'].startswith('bot: Not detected') and 'tampering: Not detected' in result['verdict'] else FAIL,
    'iphey': lambda result: PASS if result['verdict'].startswith('Trustworthy') else FAIL,
    'incolumitas': grade_incolumitas,
    'brotector': lambda result: PASS if result['score'] == 0 else FAIL,
    'browserleaks-webgl': lambda result: INFO,
}


def grade(result: dict) -> str:
    if not result.get('ok'):
        # Brotector crashes the tab of a webdriver it catches.
        if result['id'] == 'brotector' and result.get('crashed'):
            return FAIL

        return WARN

    return GRADERS.get(result['id'], lambda _: INFO)(result)


def shorten(verdict: str, limit: int = 90) -> str:
    verdict = verdict.replace('|', '·').replace('\n', ' ')
    return verdict if len(verdict) <= limit else verdict[:limit - 1] + '…'


def load_run(name: str) -> tuple[dict, dict[str, dict]]:
    run_path: Path = OUT_PATH / name
    meta: dict = json.loads((run_path / 'meta.json').read_text(encoding='utf-8'))
    results: list[dict] = json.loads((run_path / 'results.json').read_text(encoding='utf-8'))
    result_by_site: dict[str, dict] = {result['id']: result for result in results}
    probe: dict | None = result_by_site.get('probe')
    if probe and probe.get('report'):
        rechecked: list[dict] = [check._asdict() for check in evaluate_probe(report=probe['report'], requests=probe['requests'])]
        failed: list[str] = [check['id'] for check in rechecked if not check['passed']]
        probe.update(checks=rechecked, score=len(failed), verdict=f'{len(failed)} failed / {len(rechecked)} checks')
    return meta, result_by_site


def label(name: str, meta: dict) -> str:
    if meta.get('target') == 'legacy':
        return f'v1 (browserforge) · {name}'

    return f'{meta.get("browser") or meta.get("engine")} · {name}'


def build_table(names: list[str]) -> str:
    runs: list[tuple[str, dict, dict[str, dict]]] = [(name, *load_run(name)) for name in names]
    lines: list[str] = [
        '| Site | ' + ' | '.join(label(name, meta) for name, meta, _ in runs) + ' |',
        '|---|' + '---|' * len(runs),
    ]
    for site_id, title in SITE_TITLES.items():
        cells: list[str] = []
        for _, _, results in runs:
            result: dict | None = results.get(site_id)
            cells.append(f'{grade(result)} {shorten(result["verdict"] or "no result")}' if result else '—')
        lines.append(f'| {title} | ' + ' | '.join(cells) + ' |')
    totals: list[str] = []
    for _, _, results in runs:
        grades: list[str] = [grade(result) for site_id, result in results.items() if site_id in SITE_TITLES]
        totals.append(f'{grades.count(PASS)} {PASS} · {grades.count(WARN)} {WARN} · {grades.count(FAIL)} {FAIL}')
    lines.append('| **Total** | ' + ' | '.join(totals) + ' |')
    return '\n'.join(lines)


def build_probe_failures(names: list[str]) -> str:
    lines: list[str] = []
    for name in names:
        _, results = load_run(name)
        probe: dict | None = results.get('probe')
        if not probe:
            continue

        failed: list[dict] = [check for check in probe['checks'] if not check['passed']]
        lines.append(f'**{name}**: ' + (', '.join(f'`{check["id"]}`' for check in failed) if failed else 'all checks passed'))
    return '\n\n'.join(lines)


def main():
    names: list[str] = sys.argv[1:] or sorted(path.name for path in OUT_PATH.iterdir() if (path / 'results.json').exists())
    print(build_table(names))
    print()
    print('Failed probe checks:\n')
    print(build_probe_failures(names))


if __name__ == '__main__':
    main()
