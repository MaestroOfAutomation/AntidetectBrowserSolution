import platform
import shutil
import tempfile
from pathlib import Path
from time import monotonic

from antidetect import __version__
from antidetect.abs_install import AbsInstallation
from antidetect.agents.connector import AgentConnector
from antidetect.agents.doctor import AgentDoctor
from antidetect.browser import ChromeSetup
from antidetect.constants import (
    ABS_MISSING_HINT,
    ABS_VERSION,
    APP_TITLE,
    CHECK_COPY_PREFIX,
    PLATFORM_TITLE_BY_NAME,
)
from antidetect.launcher import LAUNCH_ERRORS
from antidetect.manager import ProfileManager
from antidetect.structures import (
    BrowserKind,
    FindingCode,
    FingerprintPlatform,
    HealthFact,
    HealthState,
    Profile,
    ProfileCheck,
    ProfileFields,
    SeenDevice,
    Settings,
)


class Doctor:
    """
    Check that abs starts on this computer and that a page sees the identity of its profile.
    """

    def __init__(
        self,
        proxy: str | None,
        fingerprint_platform: FingerprintPlatform | None,
        connector: AgentConnector | None,
        settings: Settings,
    ):
        self.proxy: str | None = proxy
        self.fingerprint_platform: FingerprintPlatform | None = (
            fingerprint_platform
        )
        # None: nobody has opened the app here, so no agent uses it.
        self.connector: AgentConnector | None = connector
        self.settings: Settings = settings
        self.facts: list[HealthFact] = []
        self.needed_bytes: int = 1_000_000_000

    @property
    def is_healthy(self) -> bool:
        """
        Check if nothing has failed.
        """
        return all(fact.state is not HealthState.FAILED for fact in self.facts)

    def _add(self, state: HealthState, name: str, text: str):
        """
        Add a fact to the answer.
        """
        self.facts.append(HealthFact(state=state, name=name, text=text))

    def _check_package(self):
        """
        Name the package, its Python and the system.
        """
        self._add(
            state=HealthState.OK,
            name='package',
            text=(
                f'{APP_TITLE} {__version__}, Python {platform.python_version()}, '
                f'{platform.system()} {platform.release()} {platform.machine()}'
            ),
        )

    def _check_disk(self):
        """
        Check that the folder of temporary files has room for the data of a browser.
        """
        folder: str = tempfile.gettempdir()
        free_bytes: int = shutil.disk_usage(folder).free
        self._add(
            state=(
                HealthState.OK
                if free_bytes >= self.needed_bytes
                else HealthState.WARNING
            ),
            name='disk',
            text=f'{free_bytes / 1_000_000_000:.0f} GB free in {folder}',
        )

    def _check_abs(self) -> bool:
        """
        Check that abs is here and not older than the one of the package.
        """
        setup: ChromeSetup = ChromeSetup(self.settings)
        problem: str | None = setup.check_browser(BrowserKind.ABS)
        if problem == ABS_MISSING_HINT:
            problem = f'No ABS here yet. antidetect fetch downloads it, {ABS_VERSION}'
        if problem:
            others: list[str] = [
                kind.value
                for kind in BrowserKind
                if not setup.check_browser(kind)
            ]
            is_enough: bool = bool(others) and not self.fingerprint_platform
            if is_enough:
                problem = f'{problem}. Ready without it: {", ".join(others)}'
            self._add(
                state=HealthState.WARNING if is_enough else HealthState.FAILED,
                name='browser',
                text=problem,
            )

            return False

        version: str | None = setup.find_browser_version(BrowserKind.ABS)
        numbers: tuple[int, ...] | None = AbsInstallation.parse_version(
            version or '',
        )
        is_old: bool = bool(
            numbers
            and numbers < AbsInstallation.parse_version(ABS_VERSION),
        )
        text: str = f'ABS {version or "of an unknown version"} at {setup.find_abs_path()}'
        if is_old:
            text = f'{text}. This package fits ABS {ABS_VERSION}: run antidetect fetch'
        self._add(
            state=HealthState.WARNING if is_old else HealthState.OK,
            name='browser',
            text=text,
        )

        return True

    @staticmethod
    def _describe_seen(seen: SeenDevice) -> str:
        """
        Describe a device: '8 cores, 16 GB, 1920x1080, Europe/Lisbon, pt-PT, ANGLE (Intel, …)'.
        """
        parts: list[str | None] = [
            f'{seen.hardware_concurrency} cores',
            f'{seen.device_memory} GB',
            f'{seen.screen_width}x{seen.screen_height}' if seen.screen_width else None,
            seen.timezone,
            seen.languages[0] if seen.languages else None,
            seen.gpu_renderer or 'no WebGL: this computer has no graphics card',
        ]

        return ', '.join(filter(None, parts))

    def _read_check(
        self,
        profile: Profile,
        check: ProfileCheck,
        passed_s: float,
    ):
        """
        Add what a page saw and the problems of a check.
        """
        shown: FingerprintPlatform = ChromeSetup.determine_platform(profile)
        self._add(
            state=HealthState.OK,
            name='start',
            text=f'ABS opened a page without a window and closed in {passed_s:.1f} s',
        )
        self._add(
            state=HealthState.OK,
            name='page sees',
            text=', '.join([
                PLATFORM_TITLE_BY_NAME[shown],
                self._describe_seen(check.seen),
            ]),
        )
        if check.geo and check.is_exit_checked:
            self._add(
                state=HealthState.OK,
                name='proxy',
                text=f'{check.geo.ip} {check.geo.country_code} {check.geo.city or ""}'.strip(),
            )
        for finding in check.findings:
            if finding.code is FindingCode.NO_PROXY:
                continue

            state: HealthState = HealthState.WARNING
            if finding.code is FindingCode.PROXY_FAILED:
                state = HealthState.FAILED
            self._add(
                state=state,
                name='problem',
                text=f'{finding.title}. {finding.text} {finding.advice}'.strip(),
            )

    async def _check_start(self):
        """
        Start abs in a profile of its own and compare what a page sees with its identity.
        """
        with tempfile.TemporaryDirectory(
            prefix=CHECK_COPY_PREFIX,
            ignore_cleanup_errors=True,
        ) as folder:
            manager: ProfileManager = ProfileManager(Path(folder))
            manager.store.update_settings({'abs_path': self.settings.abs_path})
            started_at: float = monotonic()
            try:
                profile: Profile = manager.writer.create_profile(
                    name='doctor',
                    fields=ProfileFields(
                        browser=BrowserKind.ABS,
                        os=self.fingerprint_platform,
                        proxy=self.proxy,
                    ),
                )
                check: ProfileCheck = await manager.check_profile(
                    profile.profile_id,
                )

            except LAUNCH_ERRORS as error:
                self._add(state=HealthState.FAILED, name='start', text=str(error))
                return

            self._read_check(
                profile=profile,
                check=check,
                passed_s=monotonic() - started_at,
            )

    async def examine(self) -> list[HealthFact]:
        """
        Run every check and return the facts.
        """
        self._check_package()
        self._check_disk()
        if self._check_abs():
            await self._check_start()
        if self.connector:
            self.facts += await AgentDoctor(self.connector).examine()

        return self.facts
