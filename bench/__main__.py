"""Run the detection bench: python -m bench --target current|playwright-relay|playwright|seleniumbase|camoufox --out bench/out/<name>."""

import argparse
import asyncio
import json
import platform
import time
from pathlib import Path

from bench.runner import SiteRunner, fetch_public_ips
from bench.targets import (
    launch_camoufox,
    launch_current,
    launch_legacy,
    launch_playwright,
    launch_relay,
    launch_seleniumbase,
)

LAUNCHER_BY_TARGET = {
    'playwright': launch_playwright,
    'seleniumbase': launch_seleniumbase,
    'camoufox': launch_camoufox,
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog='python -m bench')
    parser.add_argument('--target', choices=('current', 'legacy', 'playwright-relay', *LAUNCHER_BY_TARGET), required=True)
    parser.add_argument('--legacy-src', type=Path, help='checkout of the original repository')
    parser.add_argument('--browser', choices=('chrome', 'chromium', 'abs'), help='browser of the current package')
    parser.add_argument('--proxy', help='proxy of the profile in any format the GUI accepts')
    parser.add_argument('--fingerprint-platform', choices=('windows', 'macos', 'linux'), help='OS of the abs device')
    parser.add_argument('--device', help='abs device of the editor list, such as windows-rtx-3060')
    parser.add_argument('--data', type=Path, help='data folder of the current package, default: its usual one')
    parser.add_argument('--profile', default='bench')
    parser.add_argument('--headless', action='store_true')
    parser.add_argument('--raw', action='store_true', help='relay without the filter of CDP')
    parser.add_argument('--only', help='comma separated site ids')
    parser.add_argument('--out', type=Path, required=True)
    return parser.parse_args()


async def main():
    args = parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    ips: list[str] = fetch_public_ips()
    if args.target == 'legacy':
        target = await launch_legacy(legacy_src=args.legacy_src.resolve(), profile_name=args.profile)
    elif args.target == 'playwright-relay':
        target = await launch_relay(
            profile_name=args.profile,
            browser=args.browser,
            headless=args.headless,
            data_path=args.data,
            is_raw=args.raw,
        )
    elif args.target in LAUNCHER_BY_TARGET:
        target = await LAUNCHER_BY_TARGET[args.target]()
    else:
        target = await launch_current(
            profile_name=args.profile,
            browser=args.browser,
            proxy=args.proxy,
            fingerprint_platform=args.fingerprint_platform,
            device=args.device,
            headless=args.headless,
            data_path=args.data,
        )
    meta: dict = {
        'started_at': time.strftime('%Y-%m-%d %H:%M:%S %z'),
        'host': f'{platform.system()} {platform.machine()} {platform.release()}',
        **target.info,
    }
    (args.out / 'meta.json').write_text(json.dumps(meta, indent=1, ensure_ascii=False, default=str), encoding='utf-8')
    print(json.dumps(meta, ensure_ascii=False, default=str), flush=True)
    only: list[str] | None = args.only.split(',') if args.only else None
    try:
        runner = SiteRunner(context=target.context, out_path=args.out, is_chromium=target.is_chromium, ips=ips)
        await runner.run(only)
    finally:
        await target.stop()


if __name__ == '__main__':
    asyncio.run(main())
