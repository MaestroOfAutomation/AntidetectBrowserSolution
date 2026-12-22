"""Open each detection site in a browser context, wait for the verdict, extract it and take a screenshot."""

import asyncio
import json
import time
import urllib.request
from pathlib import Path
from typing import Any

from bench.checks import evaluate_probe
from bench.probe_server import ProbeServer
from bench.sites import HELPERS, SITES, SiteSpec

PROBE_SITE = SiteSpec(
    id='probe',
    url='',
    settle_ms=500,
    ready="document.documentElement.dataset.probeDone === '1'",
    ready_timeout_ms=20000,
    extract="return JSON.parse(document.getElementById('out').textContent);",
)


def fetch_public_ips() -> list[str]:
    ips: list[str] = []
    for url in ('https://api.ipify.org', 'https://api64.ipify.org'):
        try:
            with urllib.request.urlopen(url, timeout=10) as response:
                ips.append(response.read().decode().strip())
        except OSError:
            continue

    return [ip for ip in dict.fromkeys(ips) if ip]


def redact(text: str, ips: list[str]) -> str:
    for ip in ips:
        text = text.replace(ip, '[host-ip]')

    return text


class SiteRunner:
    """Run the detection sites one by one in a single browser context."""

    def __init__(self, context: Any, out_path: Path, is_chromium: bool, ips: list[str]):
        self.context = context
        self.out_path = out_path
        self.is_chromium = is_chromium
        self.ips = ips

    async def isolated_eval(self, page: Any, body: str) -> Any:
        expression: str = f'(async () => {{ {HELPERS}\n{body}\n}})()'
        if not self.is_chromium:
            return await asyncio.wait_for(page.evaluate(expression), 25)

        # Every CDP call waits forever on a crashed tab: Brotector crashes the webdrivers it catches.
        session = await asyncio.wait_for(self.context.new_cdp_session(page), 10)
        try:
            tree: dict = await asyncio.wait_for(session.send('Page.getFrameTree'), 10)
            world: dict = await asyncio.wait_for(
                session.send(
                    'Page.createIsolatedWorld',
                    {'frameId': tree['frameTree']['frame']['id'], 'worldName': 'bench-extract'},
                ),
                10,
            )
            evaluated: dict = await asyncio.wait_for(
                session.send(
                    'Runtime.evaluate',
                    {
                        'expression': expression,
                        'contextId': world['executionContextId'],
                        'returnByValue': True,
                        'awaitPromise': True,
                        'timeout': 15000,
                    },
                ),
                25,
            )
        finally:
            await asyncio.wait_for(session.detach(), 10)
        if 'exceptionDetails' in evaluated:
            details: dict = evaluated['exceptionDetails']
            raise RuntimeError(details.get('exception', {}).get('description') or details['text'])

        return evaluated['result'].get('value')

    async def wait_ready(self, page: Any, expression: str, timeout_ms: int) -> bool:
        deadline: float = time.monotonic() + timeout_ms / 1000
        while time.monotonic() < deadline:
            try:
                if await self.isolated_eval(page, f'return !!({expression});'):
                    return True

            except (TimeoutError, RuntimeError, Exception):
                pass
            await asyncio.sleep(1.0)

        return False

    @staticmethod
    async def behave(page: Any, width: int, height: int):
        for x, y in ((0.2, 0.3), (0.5, 0.45), (0.35, 0.7), (0.7, 0.4), (0.55, 0.55)):
            await page.mouse.move(round(width * x), round(height * y), steps=12)
            await asyncio.sleep(0.12)
        await page.mouse.wheel(0, 600)
        await asyncio.sleep(0.5)
        await page.mouse.wheel(0, -600)
        await asyncio.sleep(0.3)
        await page.mouse.move(round(width * 0.97), round(height * 0.92), steps=8)

    async def redact_page(self, page: Any):
        if not self.ips:
            return

        body: str = f"""
            const ips = {json.dumps(self.ips)};
            const w = document.createTreeWalker(document.documentElement, NodeFilter.SHOW_TEXT);
            let n;
            while ((n = w.nextNode())) {{
              for (const ip of ips) if (n.nodeValue.includes(ip)) n.nodeValue = n.nodeValue.split(ip).join('[host-ip]');
            }}
            for (const el of document.querySelectorAll('input, textarea')) {{
              for (const ip of ips) if ((el.value || '').includes(ip)) el.value = el.value.split(ip).join('[host-ip]');
            }}
            return true;
        """
        await self.isolated_eval(page, body)

    async def screenshot(self, page: Any, site_id: str) -> str | None:
        path: Path = self.out_path / f'site-{site_id}.png'
        dims: dict | None = await self.isolated_eval(
            page,
            'return {w: window.innerWidth, h: Math.max(document.documentElement.scrollHeight, '
            'document.body ? document.body.scrollHeight : 0, window.innerHeight)};',
        )
        clip: dict = {'x': 0, 'y': 0, 'width': min(dims['w'], 1920), 'height': min(dims['h'], 7000)}
        await page.screenshot(path=str(path), full_page=True, clip=clip, timeout=45000)
        return path.name

    async def run_site(self, spec: SiteSpec) -> dict:
        started_at: float = time.monotonic()
        result: dict = {'id': spec.id, 'url': spec.url, 'ok': False, 'verdict': '', 'score': None}
        page = await asyncio.wait_for(self.context.new_page(), 30)
        page.on('crash', lambda _: result.update(crashed=True))
        try:
            response = await page.goto(spec.url, wait_until='domcontentloaded', timeout=60000)
            result['http_status'] = response.status if response else None
            try:
                await page.wait_for_load_state('networkidle', timeout=20000)
            except Exception:
                pass
            size: list[int] = await self.isolated_eval(page, 'return [window.innerWidth, window.innerHeight];')
            await asyncio.wait_for(self.behave(page, size[0], size[1]), 30)
            await asyncio.sleep(spec.settle_ms / 1000)
            if spec.click_selector:
                await page.click(spec.click_selector, timeout=10000)
                await asyncio.sleep(3.0)
            if spec.main_world_action:
                result['main_world_action'] = str(await asyncio.wait_for(page.evaluate(spec.main_world_action), 20))
                await asyncio.sleep(3.0)
            if spec.ready:
                result['ready'] = await self.wait_ready(page, spec.ready, spec.ready_timeout_ms)
            extracted: dict = await self.isolated_eval(page, spec.extract)
            extracted = json.loads(redact(json.dumps(extracted, ensure_ascii=False), self.ips))
            result.update(extracted if spec.id != 'probe' else {'report': extracted})
            result['ok'] = True
        except Exception as error:
            result['error'] = f'{type(error).__name__}: {error}'[:500]
            if result.get('crashed'):
                result['verdict'] = 'tab crashed'
        try:
            result['final_url'] = page.url
            text: str = await self.isolated_eval(page, 'return document.body ? document.body.innerText : "";')
            result['text'] = redact(text or '', self.ips)[:20000]
            await self.redact_page(page)
            result['screenshot'] = await asyncio.wait_for(self.screenshot(page, spec.id), 30)
        except Exception as error:
            result['screenshot_error'] = f'{type(error).__name__}: {error}'[:300]
        try:
            await asyncio.wait_for(page.close(), 10)
        except Exception:
            pass
        result['duration_s'] = round(time.monotonic() - started_at, 1)
        return result

    async def run_probe(self) -> dict:
        server = ProbeServer()
        server.start()
        try:
            result: dict = await self.run_site(PROBE_SITE._replace(url=f'{server.base_url}/probe.html'))
        finally:
            server.stop()
        report: dict = result.pop('report', None) or {}
        result['report'] = report
        result['requests'] = server.request_log
        checks = evaluate_probe(report=report, requests=server.request_log) if report else []
        result['checks'] = [check._asdict() for check in checks]
        failed: list[str] = [check.id for check in checks if not check.passed]
        result['verdict'] = f'{len(failed)} failed / {len(checks)} checks' + (f' ({", ".join(failed)})' if failed else '')
        result['score'] = len(failed)
        return result

    async def run(self, only: list[str] | None) -> list[dict]:
        results_path: Path = self.out_path / 'results.json'
        results: list[dict] = []
        if only and results_path.exists():
            results = [result for result in json.loads(results_path.read_text(encoding='utf-8')) if result['id'] not in only]
        if not only or 'probe' in only:
            results.append(await self.run_probe())
            print(f"[probe] {results[-1]['verdict']}", flush=True)
        for spec in SITES:
            if only and spec.id not in only:
                continue

            result: dict = await self.run_site(spec)
            results.append(result)
            status: str = result['verdict'] if result['ok'] else f"ERROR {result.get('error')}"
            print(f'[{spec.id}] {status} ({result["duration_s"]} s)', flush=True)
            results_path.write_text(json.dumps(results, indent=1, ensure_ascii=False), encoding='utf-8')
        results_path.write_text(json.dumps(results, indent=1, ensure_ascii=False), encoding='utf-8')
        return results
