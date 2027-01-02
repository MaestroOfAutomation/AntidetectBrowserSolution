import dataclasses
from collections.abc import Awaitable, Callable, Set
from functools import partial

from nicegui import ui

from antidetect.ai.structures import AiRun
from antidetect.constants import PROXY_FORMAT_ERROR, TEMPLATE_PROFILE_FIELDS
from antidetect.gui.constants import (
    DEVICE_PROBLEM_FIELDS,
    LOCATION_PROBLEM_FIELDS,
    MORE_PROBLEM_FIELDS,
)
from antidetect.gui.language import say
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.profile_page import ProfilePage
from antidetect.gui.state import GuiState
from antidetect.gui.structures import FingerprintSummary
from antidetect.gui.templates import TemplateField
from antidetect.gui.warm_up_hint import WarmUpHint
from antidetect.gui.widgets import Buttons, ConfirmDialog, PropertySheet, Toast
from antidetect.structures import Profile, ProfileTemplate


class ProfileEditor(ProfilePage):
    """
    Page of a saved profile, or the side panel of a new one.
    """

    def __init__(
        self,
        state: GuiState,
        starter: ProfileStarter,
        on_created: Callable[[str], None],
        run_action: Callable[[str, str], Awaitable[None]] | None = None,
        open_run: Callable[[AiRun], None] | None = None,
    ):
        super().__init__(
            state=state,
            starter=starter,
            run_action=run_action,
            open_run=open_run,
        )
        self.on_created: Callable[[str], None] = on_created
        self.warm_up_hint: WarmUpHint = WarmUpHint(
            state=state,
            starter=starter,
        )
        self.shown_summary: FingerprintSummary | None = None
        self.is_followed: bool = False
        self.timer: ui.timer | None = None
        self.dialog: ui.dialog | None = None

    @property
    def opened_id(self) -> str:
        """
        Return the id of the profile on the open page or in the open panel, empty without one.
        """
        is_panel_open: bool = bool(self.dialog and self.dialog.value)

        return self.profile.profile_id if self.page_box or is_panel_open else ''

    def _take_template(self):
        """
        Put the settings of the chosen template into the form, without one those of a new profile.
        """
        chosen: ProfileTemplate | None = self.template_field.chosen
        fresh: Profile = Profile(
            name='',
            browser=self.state.determine_default_browser(),
        )
        settings: dict[str, object] = fresh.model_dump(
            include=TEMPLATE_PROFILE_FIELDS,
        )
        if chosen:
            settings = self.template_field.templates.generate_settings(chosen)
        self.form.fingerprint_platform = settings.pop('fingerprint_platform') or ''
        self.profile = self._generate_form_profile().model_copy(update=settings)
        self._load(set(settings))

    def _open_problems(self, names: Set[str]):
        """
        Open what has the fields that are not saved.
        """
        if not self.is_draft:
            super()._open_problems(names)
            return

        if names & DEVICE_PROBLEM_FIELDS:
            PropertySheet.open_sheet(
                button=self.device_toggle,
                sheet=self.device_sheet,
            )
        if names & LOCATION_PROBLEM_FIELDS:
            PropertySheet.open_sheet(
                button=self.location_toggle,
                sheet=self.location_sheet,
            )
        if names & MORE_PROBLEM_FIELDS:
            self.more_expansion.open()

    def _show_summary(self):
        """
        Show what sites see of a new profile after a change of the form or of the proxies.
        """
        shown_key: tuple[object, ...] = (
            *dataclasses.astuple(self.form),
            self.state.version,
        )
        if shown_key == self.shown_key:
            return

        self.shown_key = shown_key
        draft: Profile = self._generate_form_profile()
        self.state.draft_by_profile[draft.profile_id] = draft
        has_device: bool = self._refresh_fields()
        self.renew_button.set_visibility(self.platform_row.visible)
        self.device_toggle.set_visibility(has_device)
        if not has_device:
            self.device_sheet.set_visibility(False)
        summary: FingerprintSummary = self.summarizer.summarize(draft)
        if summary == self.shown_summary:
            return

        self.shown_summary = summary
        self.summary_box.clear()
        with self.summary_box:
            with ui.element('div').classes('facts'):
                for line in summary.lines:
                    ui.label(line.title).classes('fact-label')
                    ui.label(line.value).classes(f'fact-value {line.tone}')
            for note in summary.notes:
                ui.label(note.text).classes(f'hint {note.tone}')

    def _finish(self):
        """
        Close the page or the panel.
        """
        self.timer.deactivate()
        self.state.forget_form(self.autosave)
        self.state.draft_by_profile.pop(self.profile.profile_id, None)
        if self.page_box:
            self._leave_page()
        if self.dialog:
            self.dialog.close()

    def _refresh(self):
        """
        Take outside changes, save what is due and show the state of the form.
        """
        if self.is_draft:
            self._show_problems()
            self._draw_free_device()
            self._show_summary()
            return

        if self.profile.profile_id not in self.store.profile_by_id:
            self._finish()
            if not self.is_deleting:
                with self.host:
                    Toast.show(say('{name} was deleted.', name=self.profile.name))
            return

        self._merge_outside_changes()
        self.autosave.save_if_due()
        self._show_problems()
        self._show_page()

    def _forget_tab(self):
        """
        Save the last edits of a closed tab.
        """
        self.state.forget_form(self.autosave)

    def _close_panel(self):
        """
        Close the panel of a new profile, ask first when something in it is filled in.
        """
        self.tags_field.take_typed()
        self._take_picked()
        is_typed: bool = bool(self.proxy_field.typed_text)
        if (
            dataclasses.astuple(self.form) == self.opened_form
            and not is_typed
        ):
            self._finish()
            return

        ConfirmDialog.show(
            title=say('Discard this profile?'),
            text='',
            button_title=say('Discard'),
            on_confirm=self._finish,
            cancel_title=say('Keep editing'),
        )

    def _go_back(self):
        """
        Show the list again with the focus on the row of the profile.
        """
        self._finish()
        with self.host:
            # Trap: Chrome gives no focus to an element that is not drawn yet.
            ui.run_javascript(
                'setTimeout(() => document.querySelector('
                f'\'[data-profile="{self.profile.profile_id}"]\')?.focus(), 100)',
            )

    def _close(self):
        """
        Close the page or the panel, ask first when something in it is not saved.
        """
        if self.is_draft:
            self._close_panel()
            return

        problem: str = '' if self._save_all() else say(PROXY_FORMAT_ERROR)
        self._show_problems()
        problem = self.autosave.problem or problem
        if not problem:
            self._go_back()
            return

        with self.host:
            ConfirmDialog.show(
                title=say('One change is not saved'),
                text=problem,
                button_title=say('Close without it'),
                on_confirm=self._go_back,
                cancel_title=say('Keep editing'),
                is_danger=False,
            )

    async def _clone(self):
        """
        Clone the profile and show the new one in the table.
        """
        await self._run('clone')
        self._finish()

    async def _delete(self):
        """
        Move the profile into the trash, a notice there brings it back.
        """
        self.is_deleting = True
        await self._run('delete')

    async def _create(self, is_started: bool):
        """
        Save the new profile and start it when it is asked.
        """
        if not self._save_all():
            return

        problems: dict[str, str] = self.mapper.read().problems
        if problems:
            self._show_problems()
            self._open_problems(problems.keys())
            return

        profile: Profile = self.store.save_profile(
            self.mapper.generate_profile(self.profile),
        )
        self._finish()
        self.state.mark_changed()
        self.on_created(profile.profile_id)
        if is_started:
            await self.starter.start(profile.profile_id)
        else:
            self.warm_up_hint.show([profile.profile_id])

    def _add_general_section(self):
        """
        Add the template, the name, the color, the tags and the notes.
        """
        with ui.element('div').classes('sheet'):
            self.template_field = TemplateField(
                state=self.state,
                on_change=self._take_template,
                is_described=False,
            )
            self.template_field.render(is_hidden_without_any=True)
            with PropertySheet.add_row(say('Name')):
                self._add_name_field()
                self.name_input.props('autofocus')
                self.name_input.on('focus', js_handler='(event) => event.target.select()')
            with PropertySheet.add_row(say('Color')):
                self._add_color_field()
            with PropertySheet.add_row(say('Tags')):
                self.tags_field.render()
            with PropertySheet.add_row(say('Notes')):
                self._add_notes_field()

    def _add_summary_section(self):
        """
        Add what sites see with the fields that change it.
        """
        with ui.element('div').classes('sheet'):
            with ui.element('div').classes('sheet-title'):
                ui.label(say('What sites see')).classes('section-title')
                self.renew_button = Buttons.link(
                    say('New fingerprint'),
                    on_click=self._draw_fingerprint,
                )
            self.summary_box = ui.element('div').classes('w-full')
            with ui.element('div').classes('sheet-line toggles') as toggles:
                pass
            self._add_device_rows()
            with ui.element('div').classes('sheet') as self.location_sheet:
                self._add_clock_rows()
                self._add_place_rows()
            with toggles:
                self.device_toggle = PropertySheet.add_toggle(
                    title=say('Change device'),
                    sheet=self.device_sheet,
                )
                self.location_toggle = PropertySheet.add_toggle(
                    title=say('Change location and WebRTC'),
                    sheet=self.location_sheet,
                )

    def _add_more_section(self):
        """
        Add the rare settings, collapsed.
        """
        self.more_expansion = ui.expansion(say('More settings')).classes('w-full')
        self.more_expansion.props('dense expand-icon=sym_o_expand_more header-class=section-title')
        with self.more_expansion, ui.element('div').classes('sheet'):
            with PropertySheet.add_row(say('Start pages')):
                self._add_start_pages()
            with PropertySheet.add_row(say('Window size')):
                self._add_window_fields(say('Fixed'))
            with PropertySheet.add_row(say('Extensions')):
                self._add_extension_field()
            with PropertySheet.add_row(say('Automation')):
                self._add_port_switch()
            with PropertySheet.add_row(say('Memory')):
                self._add_memory_switch()
            self._add_fingerprint_rows()

    def _add_panel(self):
        """
        Add the fields of a new profile with the buttons that create it.
        """
        with ui.element('div').classes('panel-header'):
            ui.label(say('New profile')).classes('page-title cut col')
            Buttons.icon(icon='close', label=say('Close'), on_click=self._close)
        with ui.element('div').classes('panel-body'):
            self._add_general_section()
            with ui.element('div').classes('sheet'), PropertySheet.add_row(say('Proxy')):
                self._add_proxy_field(on_restart=self._restart)
            with ui.element('div').classes('sheet'):
                self._add_browser_rows()
            self._add_summary_section()
            self._add_more_section()
        with ui.element('div').classes('panel-footer'):
            Buttons.primary(
                say('Create and start'),
                on_click=partial(self._create, is_started=True),
            )
            Buttons.default(say('Create'), on_click=partial(self._create, is_started=False))

    def _show_panel(self):
        """
        Show the panel of the new profile.
        """
        self.shown_summary = None
        if not self.dialog:
            self.dialog = ui.dialog().props('position=right full-height persistent')
            self.dialog.on('shake', self._close)
        self.dialog.clear()
        with self.dialog, ui.card().props('flat').classes('panel') as card:
            self._add_panel()
            card.on('keydown.ctrl.enter', partial(self._create, is_started=True))
            card.on('keydown.meta.enter', partial(self._create, is_started=True))
            self.timer = ui.timer(0.25, self._refresh)
        self._refresh()
        self.dialog.open()

    def _show_saved_profile(self, opened_fields: Set[str]):
        """
        Show the page of the saved profile.
        """
        self._add_page()
        with self.page_box:
            self.timer = ui.timer(0.25, self._refresh)
        self.state.autosaves.append(self.autosave)
        self._open_refused_keys()
        self._open_problems(opened_fields)
        self._refresh()

    def show(
        self,
        profile_id: str | None,
        opened_fields: Set[str] = frozenset(),
    ):
        """
        Show the page of a profile, or the panel of a new one without an id.
        """
        if self.page_box:
            self._save_all()
            self._finish()
        profile: Profile = Profile(
            name=self.store.generate_name('Profile'),
            browser=self.state.determine_default_browser(),
            color=self.store.draw_color(),
        )
        if profile_id in self.state.draft_by_profile:
            profile = self.state.draft_by_profile[profile_id]
        elif profile_id:
            profile = self.store.get_profile(profile_id)
        else:
            profile = self.store.complete_fingerprint(profile)
        self._open_form(profile)
        if not self.is_followed:
            self.is_followed = True
            ui.context.client.on_delete(self._forget_tab)
        if self.is_draft:
            self._show_panel()
        else:
            self._show_saved_profile(opened_fields)

    def open_again(self, profile_id: str):
        """
        Show the profile that was open before the page loaded again, a deleted one is gone.
        """
        if (
            profile_id in self.state.draft_by_profile
            or profile_id in self.store.profile_by_id
        ):
            self.show(profile_id)

    def show_list(self):
        """
        Go back from the page of a profile to the list.
        """
        if self.page_box:
            self._close()

    def render(self):
        """
        Remember the page whose list the profiles cover.
        """
        self.host = ui.context.slot.parent
