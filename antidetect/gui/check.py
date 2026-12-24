import asyncio
from collections.abc import Callable, Set
from functools import partial

from loguru import logger
from nicegui import ui

from antidetect.device import DeviceCatalog
from antidetect.gui.constants import (
    CERTAIN_FINDINGS,
    CHECK_GOOD_TEXT,
    CHECK_LIMIT_TEXT,
    CHECK_RESTART_TEXT,
    CHECK_TEXT,
    CHECK_USED_PROXY_TEXT,
    FIX_CHANGES_BY_NAME,
    FIX_DONE_TEXT_BY_NAME,
    FIX_TITLE_BY_NAME,
    SWITCH_BROWSER_TEXT,
    UNCHECKED_PLACE_NOTE,
    UNKNOWN_ERROR_TEXT,
)
from antidetect.gui.fingerprint import FingerprintActions
from antidetect.gui.formatter import Formatter
from antidetect.gui.proxy_dialog import ProxyDialog
from antidetect.gui.state import GuiState
from antidetect.gui.structures import SummaryLine
from antidetect.gui.widgets import (
    Buttons,
    ConfirmDialog,
    PropertySheet,
    Toast,
)
from antidetect.launcher import LAUNCH_ERRORS
from antidetect.network import NetworkCatalog
from antidetect.store import Store
from antidetect.structures import (
    FindingFix,
    Profile,
    ProfileCheck,
    ProfileFinding,
    SeenDevice,
)


class CheckDialog:
    """
    Check of what a page sees of a profile with a link that repairs each problem.
    """

    def __init__(
        self,
        state: GuiState,
        open_editor: Callable[[str, Set[str]], None],
    ):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.open_editor: Callable[[str, Set[str]], None] = open_editor
        self.actions: FingerprintActions = FingerprintActions(state)
        self.formatter: Formatter = Formatter()
        self.catalog: DeviceCatalog = DeviceCatalog()
        self.networks: NetworkCatalog = NetworkCatalog()
        self.profile_id: str = ''
        self.profile_name: str = ''
        self.dialog: ui.dialog | None = None
        self.card: ui.card | None = None
        self.task: asyncio.Task[ProfileCheck] | None = None

    def _find_profile(self) -> Profile | None:
        """
        Find the profile, close the dialog when it was deleted meanwhile.
        """
        profile: Profile | None = self.store.profile_by_id.get(self.profile_id)
        if not profile:
            self.dialog.close()
            Toast.show(f'{self.profile_name} was deleted.')

        return profile

    def _restore(self, profile_id: str, old_values: dict[str, object]):
        """
        Bring the settings before a repair back.
        """
        if profile_id in self.store.profile_by_id:
            self.store.update_profile(profile_id=profile_id, changes=old_values)
            self.state.mark_changed()

    def _generate_changes(
        self,
        profile: Profile,
        fix: FindingFix,
    ) -> dict[str, object]:
        """
        Generate the changes of a repair, for abs with a device that no other profile shows.
        """
        changes: dict[str, object] = FIX_CHANGES_BY_NAME[fix]
        if fix is not FindingFix.BROWSER:
            return changes

        draft: Profile = profile.model_copy(update=changes)
        free_seed: int | None = self.state.manager.checker.alike.find_seed(
            draft,
        )

        return changes | self.store.generate_fingerprint_changes(
            profile=draft,
            seed=free_seed or self.store.draw_seed(draft),
        )

    async def _apply(self, fix: FindingFix):
        """
        Change the settings behind a problem, offer to undo it and check again.
        """
        profile: Profile = self.store.get_profile(self.profile_id)
        changes: dict[str, object] = self._generate_changes(
            profile=profile,
            fix=fix,
        )
        old_values: dict[str, object] = {
            name: getattr(profile, name)
            for name in changes
        }
        if old_values == changes:
            return

        self.store.update_profile(
            profile_id=profile.profile_id,
            changes=changes,
        )
        self.state.forget_problem(profile.profile_id)
        self.state.mark_changed()
        Toast.show_undo(
            text=FIX_DONE_TEXT_BY_NAME[fix].format(name=profile.name),
            on_undo=lambda: self._restore(
                profile_id=profile.profile_id,
                old_values=old_values,
            ),
        )
        await self._run()

    async def _repair(self, fix: FindingFix):
        """
        Repair a problem here or open the place that does it.
        """
        profile: Profile | None = self._find_profile()
        if not profile:
            return

        if fix is FindingFix.BROWSER:
            ConfirmDialog.show(
                title=f'Switch {profile.name} to ABS?',
                text=SWITCH_BROWSER_TEXT,
                button_title='Switch to ABS',
                on_confirm=partial(self._apply, fix),
                is_danger=False,
            )
            return

        if fix in FIX_CHANGES_BY_NAME:
            await self._apply(fix)
            return

        self.dialog.close()
        if fix is FindingFix.FINGERPRINT:
            self.actions.show_renew([self.profile_id])
        elif fix is FindingFix.PROXY:
            ProxyDialog(state=self.state, profiles=[profile]).show()
        else:
            self.open_editor(self.profile_id, {'fingerprint_config'})

    def _generate_lines(self, check: ProfileCheck) -> list[SummaryLine]:
        """
        Generate the values that the page saw, without the ones that the check does not know.
        """
        seen: SeenDevice = check.seen
        graphics: str = 'No WebGL'
        if seen.gpu_renderer:
            graphics = self.catalog.generate_gpu_label(seen.gpu_renderer)
        screen: str = 'The screen of this computer'
        if seen.screen_width:
            screen = f'{seen.screen_width} × {seen.screen_height}'
        lines: list[SummaryLine] = [
            SummaryLine(title='Graphics', value=graphics),
            SummaryLine(
                title='Processor',
                value=f'{seen.hardware_concurrency} cores, {seen.device_memory} GB memory',
            ),
            SummaryLine(title='Screen', value=screen),
        ]
        if check.geo:
            place: str = self.formatter.place(check.geo)
            lines.append(SummaryLine(title='Exit IP', value=f'{check.geo.ip}, {place}'))
            network: str = self.networks.describe(check.geo)
            if network:
                lines.append(SummaryLine(title='Network', value=network))
        if seen.timezone:
            lines.append(SummaryLine(title='Time zone', value=seen.timezone))
        if seen.languages:
            lines.append(SummaryLine(title='Language', value=', '.join(seen.languages)))
        if seen.webrtc_ips is not None:
            webrtc: str = ', '.join(seen.webrtc_ips) or 'Shows no IP'
            lines.append(SummaryLine(title='WebRTC', value=webrtc))

        return lines

    def _add_finding(self, finding: ProfileFinding):
        """
        Add a problem with the link that repairs it, or with the advice.
        """
        is_certain: bool = finding.code in CERTAIN_FINDINGS
        with ui.element('div').classes('finding'):
            icon: ui.icon = ui.icon('sym_o_error' if is_certain else 'sym_o_warning', size='18px')
            icon.classes('bad' if is_certain else 'warn')
            with ui.element('div'):
                ui.label(finding.title).classes('finding-title')
                ui.label(
                    finding.text if finding.fix else f'{finding.text} {finding.advice}',
                ).classes('hint')
            if finding.fix:
                Buttons.link(
                    FIX_TITLE_BY_NAME[finding.fix],
                    on_click=lambda: self._repair(finding.fix),
                )

    def _add_seen(self, check: ProfileCheck):
        """
        Add the closed list of what the page saw.
        """
        toggle_line: ui.element = ui.element('div').classes('sheet-line')
        with ui.element('div').classes('facts') as facts:
            for line in self._generate_lines(check):
                ui.label(line.title).classes('fact-label')
                ui.label(line.value).classes('fact-value')
        with toggle_line:
            PropertySheet.add_toggle(title='What the page saw', sheet=facts)

    def _add_buttons(self):
        """
        Add the buttons of a finished check.
        """
        with ui.element('div').classes('dialog-buttons'):
            Buttons.quiet('Check again', on_click=self._run)
            Buttons.primary('Close', on_click=self.dialog.close)

    @staticmethod
    def _generate_count(findings: list[ProfileFinding]) -> str:
        """
        Generate the count of the title: '1 thing to fix', '2 things to fix, 1 to know'.
        """
        if not findings:
            return 'no problems found'

        fix_count: int = sum(
            finding.code in CERTAIN_FINDINGS
            for finding in findings
        )
        know_count: int = len(findings) - fix_count
        noun: str = 'thing' if (fix_count or know_count) == 1 else 'things'
        if not fix_count:
            return f'{know_count} {noun} to know'

        know_text: str = f', {know_count} to know' if know_count else ''

        return f'{fix_count} {noun} to fix{know_text}'

    def _show_check(self, profile: Profile, check: ProfileCheck):
        """
        Show the problems of a profile, or that there are none.
        """
        count: str = self._generate_count(check.findings)
        ui.label(f'{profile.name}: {count}').classes('dialog-title')
        if check.findings:
            with ui.element('div').classes('findings'):
                for finding in check.findings:
                    self._add_finding(finding)
        else:
            ui.label(CHECK_GOOD_TEXT)
        self._add_seen(check)
        is_proxy_used: bool = self.state.manager.is_exit_used(profile)
        if profile.proxy_id and not check.geo:
            ui.label(UNCHECKED_PLACE_NOTE).classes('hint')
        elif is_proxy_used and not check.is_exit_checked:
            ui.label(CHECK_USED_PROXY_TEXT).classes('hint')
        if self.state.manager.is_restart_needed(profile):
            ui.label(CHECK_RESTART_TEXT).classes('hint')
        if check.findings:
            ui.label(CHECK_LIMIT_TEXT).classes('hint')
        self._add_buttons()

    def _show_error(self, error: BaseException):
        """
        Show why the check did not run, an unknown error goes to the log too.
        """
        reason: str = self.formatter.start_error(str(error))
        if not isinstance(error, LAUNCH_ERRORS):
            logger.opt(exception=error).error(
                'Profile not checked',
                profile=self.profile_name,
            )
            reason = UNKNOWN_ERROR_TEXT.format(
                reason=reason.rstrip('.') or type(error).__name__,
            )
        ui.label('The check did not run').classes('dialog-title')
        ui.label(reason)
        self._add_buttons()

    def _show_progress(self, name: str):
        """
        Show that the check runs.
        """
        with ui.element('div').classes('dialog-line'):
            ui.spinner(size='18px')
            ui.label(f'Checking {name}…').classes('dialog-title').props('role=status')
        ui.label(CHECK_TEXT)
        with ui.element('div').classes('dialog-buttons'):
            Buttons.quiet('Cancel', on_click=self.dialog.close)

    async def _run(self):
        """
        Check the profile and show what it found.
        """
        profile: Profile | None = self._find_profile()
        if not profile:
            return

        self.card.clear()
        with self.card:
            self._show_progress(profile.name)
        task: asyncio.Task[ProfileCheck] = asyncio.create_task(
            self.state.manager.check_profile(profile.profile_id),
        )
        self.task = task
        await asyncio.wait([task])
        # Trap: the browser of a closed check ends seconds later, 'self.task' is then the next one.
        if task.cancelled() or task is not self.task:
            return

        error: BaseException | None = task.exception()
        self.card.clear()
        with self.card:
            if error:
                self._show_error(error)
            else:
                self._show_check(profile=profile, check=task.result())

    def _cancel(self):
        """
        Close the browser of a check that still runs.
        """
        self.task.cancel()

    async def show(self, profile_id: str):
        """
        Check a profile in a new dialog.
        """
        self.profile_id = profile_id
        self.profile_name = self.store.get_profile(profile_id).name
        with ui.dialog() as self.dialog:
            self.card = ui.card().props('flat').classes('dialog wide')
        self.dialog.on('hide', self._cancel)
        self.dialog.open()
        await self._run()
