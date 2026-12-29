import dataclasses
import zoneinfo
from collections.abc import Callable, Set
from functools import partial
from pathlib import Path

from nicegui import ui

from antidetect.browser import ChromeSetup, FingerprintConfigError
from antidetect.constants import (
    DEVICE_PRESETS_BY_PLATFORM,
    DEVICE_TABLE,
    LANGUAGE_BY_COUNTRY,
    PROXY_FORMAT_ERROR,
    TEMPLATE_PROFILE_FIELDS,
)
from antidetect.gui.autosave import Autosave
from antidetect.gui.browser_field import BrowserField
from antidetect.gui.check import CheckDialog
from antidetect.gui.color_field import ColorField
from antidetect.gui.constants import (
    ALLOWS_OWN_IP_TITLE,
    DEVICE_PROBLEM_FIELDS,
    FINGERPRINT_CONFIG_HINT,
    FINGERPRINT_CONFIG_PLACEHOLDER,
    FINGERPRINT_PLATFORM_TITLE_BY_NAME,
    IDENTITY_CHANGED_IP_TEXT,
    IDENTITY_CHANGED_TEXT,
    IDENTITY_FIELDS,
    IDENTITY_REFUSED_PREFIX,
    LANGUAGE_FORMAT_ERROR,
    LEAN_HINT,
    LOCATION_PROBLEM_FIELDS,
    MORE_PROBLEM_FIELDS,
    SEED_DEVICE_HINT,
    SEED_HINT,
    SYSTEM_HINT,
    TIMEZONE_FORMAT_ERROR,
    TYPED_PROFILE_FIELDS,
    WEBRTC_TITLE_BY_POLICY,
)
from antidetect.gui.device import DeviceFields
from antidetect.gui.extensions import ExtensionField
from antidetect.gui.fingerprint import FingerprintActions, FingerprintSummarizer
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_titles
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.profile_form import ProfileFormMapper
from antidetect.gui.proxy_field import ProxyField
from antidetect.gui.state import GuiState
from antidetect.gui.sticky_field import SessionStateLine, StickyField
from antidetect.gui.structures import (
    FingerprintSummary,
    FormValues,
    ProfileForm,
)
from antidetect.gui.templates import TemplateField
from antidetect.gui.warm_up_hint import WarmUpHint
from antidetect.gui.widgets import (
    Buttons,
    ConfirmDialog,
    FolderOpener,
    PropertySheet,
    SaveStatus,
    TagsField,
    Toast,
    TypedPicker,
)
from antidetect.store import Store
from antidetect.structures import (
    BrowserKind,
    DevicePreset,
    ExitReport,
    FingerprintPlatform,
    Profile,
    ProfileTemplate,
    StickyState,
    parse_language,
)


class ProfileEditor:
    """
    Side panel of a profile that saves its changes by itself, or of a new profile.
    """

    def __init__(
        self,
        state: GuiState,
        starter: ProfileStarter,
        on_created: Callable[[str], None],
    ):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.starter: ProfileStarter = starter
        self.on_created: Callable[[str], None] = on_created
        self.formatter: Formatter = Formatter()
        self.summarizer: FingerprintSummarizer = FingerprintSummarizer(
            state.manager,
        )
        self.actions: FingerprintActions = FingerprintActions(state)
        self.warm_up_hint: WarmUpHint = WarmUpHint(
            state=state,
            starter=starter,
        )
        self.check_dialog: CheckDialog = CheckDialog(
            state=state,
            open_editor=lambda _, names: self._open_problems(names),
        )
        self.dialog: ui.dialog | None = None
        self.typed_pickers: list[TypedPicker] = []
        self._open_form(Profile(name=''))

    @property
    def opened_id(self) -> str:
        """
        Return the id of the profile in the open panel, empty without one.
        """
        return self.profile.profile_id if self.dialog and self.dialog.value else ''

    def _write(self, changes: dict[str, object]) -> dict[str, object]:
        """
        Save changed fields of the profile and return the values before.
        """
        stored: Profile = self.store.get_profile(self.profile.profile_id)
        old_values: dict[str, object] = {
            name: getattr(stored, name)
            for name in changes
        }
        self.profile = self.store.update_profile(
            profile_id=stored.profile_id,
            changes=changes,
        )
        if self.store.has_browser_data(stored):
            if not self.old_identity:
                self.old_login = (stored.sticky_key, stored.proxy_port)
            for name in IDENTITY_FIELDS & old_values.keys():
                self.old_identity.setdefault(name, old_values[name])
        self.state.forget_problem(stored.profile_id)
        self.state.mark_changed()

        return old_values

    def _list_timezones(self) -> list[str]:
        """
        Return the time zones to pick from with the one of the form.
        """
        timezones: list[str] = sorted(zoneinfo.available_timezones())
        # Trap: ui.select turns a value missing from its options, 'US/Pacific-New', into None.
        if self.form.timezone and self.form.timezone not in timezones:
            timezones.append(self.form.timezone)

        return timezones

    def _list_languages(self) -> list[str]:
        """
        Return the languages to pick from with the one of the form: 'fr-CA'.
        """
        languages: set[str] = set(LANGUAGE_BY_COUNTRY.values())
        if self.form.language:
            languages.add(self.form.language)

        return sorted(languages)

    def _add_language(self, text: str) -> bool:
        """
        Put a typed language into the form and the picker: 'fr_ca' -> 'fr-CA', False for a word.
        """
        language: str | None = parse_language(text)
        if not language:
            return False

        self.form.language = language
        self.language_select.set_options(
            self._list_languages(),
            value=self.form.language,
        )

        return True

    def _load(self, names: set[str]):
        """
        Put saved fields of the profile into the form and its pickers.
        """
        self.mapper.load(profile=self.profile, names=names)
        self.timezone_select.set_options(
            self._list_timezones(),
            value=self.form.timezone,
        )
        self.language_select.set_options(
            self._list_languages(),
            value=self.form.language,
        )
        self.proxy_field.refresh()
        self.browser_field.refresh()
        self.color_field.refresh()

    def _determine_place(self) -> tuple[object, ...]:
        """
        Return the OS and the exit of the form, a device is free or taken there.
        """
        return (
            self.form.fingerprint_platform,
            self.form.proxy_id or None,
            self.form.sticky_session,
        )

    def _open_form(self, profile: Profile):
        """
        Make the form of a profile with its own autosave.
        """
        self.profile: Profile = profile
        self.is_draft: bool = profile.profile_id not in self.store.profile_by_id
        self.form: ProfileForm = ProfileForm()
        self.mapper: ProfileFormMapper = ProfileFormMapper(
            store=self.store,
            form=self.form,
        )
        self.mapper.profile_id = profile.profile_id
        self.mapper.load(profile)
        self.autosave: Autosave = Autosave(
            read=self.mapper.read,
            write=self._write,
            load=self._load,
            typed_fields=TYPED_PROFILE_FIELDS,
            take_typed=self._take_typed,
        )
        self.autosave.accept()
        self.save_status: SaveStatus = SaveStatus(self.autosave)
        self.tags_field: TagsField = TagsField(self.form)
        self.old_identity: dict[str, object] = {}
        self.old_login: tuple[str, int | None] = ('', None)
        self.opened_form: tuple[object, ...] = dataclasses.astuple(self.form)
        self.shown_key: tuple[object, ...] | None = None
        self.shown_summary: FingerprintSummary | None = None
        self.seed_by_place: dict[tuple[object, ...], int] = {}
        self.drawn_seed: int | None = profile.seed if self.is_draft else None
        if self.is_draft:
            self.seed_by_place[self._determine_place()] = profile.seed

    def _generate_form_profile(self) -> Profile:
        """
        Generate the profile that the form describes now.
        """
        return self.mapper.generate_profile(self.profile)

    def _take_session(self, profile_id: str, changes: dict[str, object]):
        """
        Take what a check found about the session of a profile, a saved one has it already.
        """
        if self.is_draft and self.profile.profile_id == profile_id:
            self.profile = self.profile.model_copy(update=changes)
            self._load({'sticky_session', 'replaces_session'} & changes.keys())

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

    def _merge_outside_changes(self):
        """
        Take the fields that another tab, a script or a start changed, except the edited ones.
        """
        stored: Profile = self.store.get_profile(self.profile.profile_id)
        if stored is self.profile:
            return

        self.profile = stored
        form_values: FormValues = self.mapper.read()
        changed_names: set[str] = {
            name
            for name, value in self.autosave.saved.items()
            if self.mapper.get_kept_value(profile=stored, name=name) != value
            and form_values.values.get(name) == value
        }
        if changed_names:
            self._load(changed_names)
            self.autosave.accept(changed_names)

    def _show_problems(self):
        """
        Show the reasons under the fields that are not saved.
        """
        problems: dict[str, str] = self.mapper.read().problems
        self.name_input.error = problems.get('name')
        self.seed_input.error = problems.get('seed')
        self.window_label.set_text(problems.get('window', ''))
        self.config_input.error = problems.get('fingerprint_config')

    def _open_problems(self, names: Set[str]):
        """
        Open the sections with the fields that are not saved.
        """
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

    def _open_refused_keys(self):
        """
        Open the section with the fingerprint keys when abs refused them at the last start.
        """
        problem: str = self.state.find_problem(self.profile.profile_id)
        if problem.startswith(IDENTITY_REFUSED_PREFIX):
            self.more_expansion.open()

    def _show_old_ip(self):
        """
        Offer a new IP under a new fingerprint while the profile still has the old one.
        """
        is_ip_old: bool = (
            (self.profile.sticky_key, self.profile.proxy_port) == self.old_login
            and self.profile.profile_id not in self.state.renewing_profile_ids
            and self.state.manager.sticky.describe(self.profile).state
            is StickyState.ACTIVE
        )
        self.identity_label.set_text(
            say(IDENTITY_CHANGED_IP_TEXT)
            if is_ip_old
            else say(IDENTITY_CHANGED_TEXT),
        )
        self.new_ip_button.set_visibility(is_ip_old)

    def _show_state(self):
        """
        Show whether the profile is saved and runs, and why its last start failed.
        """
        profile_id: str = self.profile.profile_id
        self.title_label.set_text(self.profile.name)
        is_restart_needed: bool = self.state.manager.is_restart_needed(
            self.profile,
        )
        old_identity: dict[str, object] = {
            name: value
            for name, value in self.old_identity.items()
            if getattr(self.profile, name) != value
        }
        last_step: dict[str, object] = (
            self.autosave.steps[-1] if self.autosave.steps else {}
        )
        self.save_status.show(
            saved_text=say('Saved. Applies after a restart.')
            if is_restart_needed
            else say('Saved'),
            has_other_undo=bool(old_identity)
            and last_step.keys() <= IDENTITY_FIELDS,
        )
        self.restart_button.set_visibility(is_restart_needed)
        is_busy: bool = self.state.is_busy(profile_id)
        is_stopping: bool = self.state.is_stopping(profile_id)
        is_running: bool = (
            is_stopping or self.state.manager.is_running(profile_id)
        )
        self.start_button.set_visibility(not is_busy and not is_running)
        self.stop_button.set_visibility(is_busy or is_running)
        stop_title: str = say('Cancel') if is_busy else say('Stop')
        self.stop_button.set_text(say('Stopping') if is_stopping else stop_title)
        self.stop_button.set_enabled(not is_stopping)
        reason: str = self.formatter.start_error(
            self.state.find_problem(profile_id),
        )
        self.reason_label.set_text(reason)
        self.reason_label.set_visibility(bool(reason))
        news: ExitReport | None = self.state.find_exit_news(self.profile)
        is_old_shown: bool = is_restart_needed or bool(
            news and news.needs_restart,
        )
        self.summary_title.set_text(
            say('What sites see after a restart')
            if is_old_shown
            else say('What sites see'),
        )
        self.identity_bar.set_visibility(bool(old_identity))
        if old_identity:
            self._show_old_ip()
        self.reset_button.set_enabled(
            self.store.has_saved_data(self.profile),
        )
        self.renew_button.set_text(
            say('New fingerprint…')
            if self.store.has_browser_data(self.profile)
            else say('New fingerprint'),
        )

    def _can_choose_own(self) -> bool:
        """
        Check if the abs in use can show another Mac or PC than this one for the profile.
        """
        if self.mapper.device_fields.is_own_linux():
            return ChromeSetup(self.store.settings).is_identity_native(
                self._generate_form_profile(),
            )

        if self.mapper.device_fields.is_own_pc():
            return ChromeSetup(self.store.settings).is_pc_replaceable(
                self._generate_form_profile(),
            )

        if not self.mapper.device_fields.is_own_mac():
            return False

        mac: DevicePreset = DEVICE_PRESETS_BY_PLATFORM[
            FingerprintPlatform.MACOS
        ][0]
        profile: Profile = self._generate_form_profile().model_copy(
            update={'device': mac.name, 'device_table': DEVICE_TABLE},
        )

        return ChromeSetup(self.store.settings).is_other_mac(profile)

    def _draw_free_device(self):
        """
        Draw the device of a new profile for another OS or exit, a chosen one stays.
        """
        place: tuple[object, ...] = self._determine_place()
        if (
            self.form.seed != self.drawn_seed
            or self.form.seed == self.seed_by_place.get(place)
        ):
            return

        profile: Profile = self._generate_form_profile()
        is_chosen: bool = (
            bool(profile.device)
            and not self.store.catalog.is_pc_drawn(profile)
        )
        if is_chosen or profile.fingerprint_config:
            return

        if place not in self.seed_by_place:
            self.seed_by_place[place] = self.store.draw_seed(
                profile.model_copy(update={'device': None}),
            )
        self.drawn_seed = self.form.seed = self.seed_by_place[place]
        self.mapper.device_fields.refresh()

    def _show_summary(self):
        """
        Show what sites see after a change of the form or of the proxies.
        """
        shown_key: tuple[object, ...] = (
            *dataclasses.astuple(self.form),
            self.state.version,
        )
        if shown_key == self.shown_key:
            return

        self.shown_key = shown_key
        if self.is_draft:
            draft: Profile = self._generate_form_profile()
            self.state.draft_by_profile[draft.profile_id] = draft
        is_abs: bool = self.form.browser is BrowserKind.ABS
        is_other: bool = DeviceFields.is_other_platform(
            self.form.fingerprint_platform,
        )
        self.platform_row.set_visibility(is_abs)
        self.platform_hint.set_visibility(is_other)
        self.renew_button.set_visibility(is_abs)
        is_device_shown: bool = is_abs and (is_other or self._can_choose_own())
        self.device_toggle.set_visibility(is_device_shown)
        if not is_device_shown:
            self.device_sheet.set_visibility(False)
        self.seed_row.set_visibility(is_abs)
        has_noise: bool = ChromeSetup(self.store.settings).has_canvas_noise(
            self._generate_form_profile(),
        )
        self.seed_label.set_text(
            say(SEED_HINT) if has_noise else say(SEED_DEVICE_HINT),
        )
        self.config_row.set_visibility(is_abs)
        self.proxy_field.refresh()
        self.sticky_field.refresh()
        self.browser_field.refresh()
        self.extension_field.refresh()
        summary: FingerprintSummary = self.summarizer.summarize(
            self._generate_form_profile(),
        )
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
        Close the panel.
        """
        self.timer.deactivate()
        self.state.forget_form(self.autosave)
        self.state.draft_by_profile.pop(self.profile.profile_id, None)
        self.dialog.close()

    def _refresh(self):
        """
        Take outside changes, save what is due and show the state of the form.
        """
        if not self.is_draft:
            if self.profile.profile_id not in self.store.profile_by_id:
                self._finish()
                Toast.show(say('{name} was deleted.', name=self.profile.name))
                return

            self._merge_outside_changes()
            self.autosave.save_if_due()
            self._show_state()
        self._show_problems()
        self._draw_free_device()
        self._show_summary()

    def _save(self):
        """
        Save the last edits now.
        """
        if (
            self.is_draft
            or self.profile.profile_id not in self.store.profile_by_id
        ):
            return

        self.autosave.flush()

    def _take_picked(self):
        """
        Take the texts that are typed into the pickers of the device and the location.
        """
        self.mapper.device_fields.take_typed()
        for picker in self.typed_pickers:
            picker.take_typed()

    def _take_typed(self) -> bool:
        """
        Take a tag, a choice and a proxy without Enter, False when the text is not a proxy.
        """
        self.tags_field.take_typed()
        self._take_picked()

        return self.proxy_field.take_typed()

    def _save_all(self) -> bool:
        """
        Save the last edits with the typed texts, False when one of them is not a proxy.
        """
        is_typed_taken: bool = self._take_typed()
        self._save()

        return is_typed_taken

    def _forget_tab(self):
        """
        Save the last edits of a closed tab.
        """
        self.state.forget_form(self.autosave)

    def _close(self):
        """
        Close the panel, ask first when something in it is not saved.
        """
        if self.is_draft:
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
            return

        problem: str = '' if self._save_all() else say(PROXY_FORMAT_ERROR)
        self._show_problems()
        problem = self.autosave.problem or problem
        if not problem:
            self._finish()
            return

        ConfirmDialog.show(
            title=say('One change is not saved'),
            text=problem,
            button_title=say('Close without it'),
            on_confirm=self._finish,
            cancel_title=say('Keep editing'),
            is_danger=False,
        )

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

    async def _start(self):
        """
        Save the last edits and start the profile.
        """
        if not self._save_all():
            return

        await self.starter.start(self.profile.profile_id)
        self._open_refused_keys()

    async def _stop(self):
        """
        Close the browser of the profile, or cancel its start.
        """
        await self.starter.stop(self.profile.profile_id)

    async def _restart(self):
        """
        Save the last edits and start the running profile again.
        """
        if not self._save_all():
            return

        await self.starter.restart(self.profile.profile_id)
        self._open_refused_keys()

    def _renew_fingerprint(self):
        """
        Draw a new seed with its device and drop the device keys, for a profile with browser data
        ask first.
        """
        if self.store.has_browser_data(self.profile):
            self._save()
            self.actions.show_renew([self.profile.profile_id])
            return

        try:
            config = self.mapper.parse_config_text(self.form.fingerprint_config)

        except FingerprintConfigError:
            # The field keeps the text with the mistake: '{"fonts"'.
            config = None
        profile: Profile = self._generate_form_profile()
        changes: dict[str, object] = self.store.generate_fingerprint_changes(
            profile=profile.model_copy(
                update={'fingerprint_config': config or {}},
            ),
            seed=self.store.draw_seed(profile),
        )
        if config is not None:
            self.form.fingerprint_config = self.mapper.generate_config_text(
                changes['fingerprint_config'],
            )
        self.form.seed = changes['seed']
        self.form.device_table = changes['device_table']
        self.form.device = changes['device'] or ''
        self.mapper.device_fields.refresh()
        if self.is_draft:
            self.seed_by_place = {self._determine_place(): self.form.seed}
            self.drawn_seed = self.form.seed
        self._save()

    async def _check(self):
        """
        Save the last edits and check what a page sees of the profile.
        """
        self._save()
        await self.check_dialog.show(self.profile.profile_id)

    def _undo_identity(self):
        """
        Bring every field of the fingerprint back to its value before the panel opened.
        """
        self._save()
        self.autosave.restore(self.old_identity)
        self.old_identity = {}

    def _ask_reset(self):
        """
        Ask before deleting the browser data of the profile.
        """
        self.actions.show_reset(
            profile_ids=[self.profile.profile_id],
            on_done=self.old_identity.clear,
        )

    def _add_general_section(self):
        """
        Add name, tags and notes.
        """
        with ui.element('div').classes('sheet'):
            if self.is_draft:
                self.template_field = TemplateField(
                    state=self.state,
                    on_change=self._take_template,
                    is_described=False,
                )
                self.template_field.render(is_hidden_without_any=True)
            with PropertySheet.add_row(say('Name')):
                self.name_input = ui.input().bind_value(self.form, 'name')
                PropertySheet.name_control(control=self.name_input, title=say('Name'))
                self.name_input.on('blur', self._save)
                self.name_input.on('keydown.enter', self._save)
                if self.is_draft:
                    self.name_input.props('autofocus')
                    self.name_input.on('focus', js_handler='(event) => event.target.select()')
            with PropertySheet.add_row(say('Color')):
                self.color_field = ColorField(
                    form=self.form,
                    profile=self.profile,
                )
                self.color_field.render()
            with PropertySheet.add_row(say('Tags')):
                self.tags_field.render()
            with PropertySheet.add_row(say('Notes')):
                notes_input: ui.textarea = ui.textarea().bind_value(self.form, 'notes')
                notes_input.props('autogrow rows=1').on('blur', self._save)
                PropertySheet.name_control(control=notes_input, title=say('Notes'))

    def _is_own_ip_asked(self, proxy_id: str) -> bool:
        """
        Check if the profile stays closed until the person allows it the IP of the computer.
        """
        return self.state.manager.store.settings.never_own_ip and not proxy_id

    def _add_proxy_section(self):
        """
        Add the proxy with the paste field and its last check.
        """
        with ui.element('div').classes('sheet'), PropertySheet.add_row(say('Proxy')):
            self.proxy_field = ProxyField(state=self.state, form=self.form)
            state_line: SessionStateLine = SessionStateLine(
                state=self.state,
                get_profile=self._generate_form_profile,
                on_try=self._save,
                on_change=self._take_session,
            )
            self.proxy_field.state_line = state_line
            self.proxy_field.render()
            self.sticky_field = StickyField(
                state=self.state,
                form=self.form,
                state_line=state_line,
                on_restart=self._restart,
            )
            self.sticky_field.render()
            own_ip_switch: ui.switch = ui.switch(say(ALLOWS_OWN_IP_TITLE))
            own_ip_switch.bind_value(self.form, 'allows_own_ip').props('dense')
            own_ip_switch.bind_visibility_from(
                target_object=self.form,
                target_name='proxy_id',
                backward=self._is_own_ip_asked,
            )

    def _add_browser_section(self):
        """
        Add the browser and the system that abs shows.
        """
        with ui.element('div').classes('sheet'):
            with PropertySheet.add_row(say('Browser')):
                self.browser_field = BrowserField(
                    state=self.state,
                    form=self.form,
                )
                self.browser_field.render()
            with PropertySheet.add_row(say('System')) as self.platform_row:
                platform_select: ui.select = ui.select(
                    DeviceFields.list_system_titles(
                        titles=say_titles(FINGERPRINT_PLATFORM_TITLE_BY_NAME),
                        current=self.form.fingerprint_platform,
                    ),
                )
                platform_select.bind_value(self.form, 'fingerprint_platform')
                platform_select.on_value_change(
                    self.mapper.device_fields.refresh,
                )
                PropertySheet.name_control(control=platform_select, title=say('System'))
                self.platform_hint = ui.label(say(SYSTEM_HINT)).classes('hint')

    def _add_location_fields(self):
        """
        Add the time zone, the language, the geolocation and WebRTC.
        """
        with PropertySheet.add_row(say('Time zone')):
            self.timezone_select = ui.select(
                self._list_timezones(),
                with_input=True,
                clearable=True,
            )
            self.timezone_select.bind_value(self.form, 'timezone')
            self.timezone_select.props['placeholder'] = say('From the proxy')
            PropertySheet.name_control(control=self.timezone_select, title=say('Time zone'))
        with PropertySheet.add_row(say('Language')):
            self.language_select = ui.select(
                self._list_languages(),
                with_input=True,
                clearable=True,
            )
            self.language_select.bind_value(self.form, 'language')
            self.language_select.props['placeholder'] = say('From the proxy')
            PropertySheet.name_control(control=self.language_select, title=say('Language'))
        self.typed_pickers = [
            TypedPicker(
                select=self.timezone_select,
                form=self.form,
                field_name='timezone',
                wrong_text=say(TIMEZONE_FORMAT_ERROR),
            ),
            TypedPicker(
                select=self.language_select,
                form=self.form,
                field_name='language',
                wrong_text=say(LANGUAGE_FORMAT_ERROR),
                add_value=self._add_language,
            ),
        ]
        with PropertySheet.add_row(say('Geolocation')):
            geolocation_switch: ui.switch = ui.switch(say('Follows the proxy')).props(
                'dense',
            )
            geolocation_switch.bind_value(self.form, 'geolocation')
        with PropertySheet.add_row('WebRTC'):
            webrtc_select: ui.select = ui.select(
                say_titles(WEBRTC_TITLE_BY_POLICY),
            )
            webrtc_select.bind_value(self.form, 'webrtc')
            PropertySheet.name_control(control=webrtc_select, title='WebRTC')

    def _add_identity_bar(self):
        """
        Add the warning about old cookies under a new fingerprint.
        """
        with ui.element('div').classes('notice-bar') as self.identity_bar:
            self.identity_label = ui.label(say(IDENTITY_CHANGED_TEXT))
            Buttons.link(say('Undo'), on_click=self._undo_identity)
            self.new_ip_button = Buttons.link(
                say('New IP'),
                on_click=self.sticky_field.renew,
            )
            Buttons.link(say('Reset browser data…'), on_click=self._ask_reset)
        self.identity_bar.set_visibility(False)

    def _add_summary_section(self):
        """
        Add what sites see with the fields that change it.
        """
        with ui.element('div').classes('sheet'):
            with ui.element('div').classes('sheet-title'):
                self.summary_title = ui.label(say('What sites see')).classes(
                    'section-title',
                )
                with ui.element('div').classes('sheet-line toggles'):
                    if not self.is_draft:
                        Buttons.link(say('Check profile…'), on_click=self._check)
                    self.renew_button = Buttons.link(
                        say('New fingerprint'),
                        on_click=self._renew_fingerprint,
                    )
            self.summary_box = ui.element('div').classes('w-full')
            self._add_identity_bar()
            with ui.element('div').classes('sheet-line toggles') as toggles:
                pass
            with ui.element('div').classes('sheet') as self.device_sheet:
                self.mapper.device_fields.add()
            with ui.element('div').classes('sheet') as self.location_sheet:
                self._add_location_fields()
            with toggles:
                self.device_toggle = PropertySheet.add_toggle(
                    title=say('Change device'),
                    sheet=self.device_sheet,
                )
                self.location_toggle = PropertySheet.add_toggle(
                    title=say('Change location and WebRTC'),
                    sheet=self.location_sheet,
                )

    def _add_window_row(self):
        """
        Add the window size.
        """
        with PropertySheet.add_row(say('Window size')):
            ui.switch(say('Fixed')).bind_value(self.form, 'custom_window').props('dense')
            with ui.element('div').classes('sheet-line') as size_line:
                width_input: ui.number = ui.number(format='%d').classes('w-24')
                width_input.bind_value(self.form, 'window_width')
                PropertySheet.name_control(control=width_input, title=say('Window width'))
                ui.label('×').classes('muted')
                height_input: ui.number = ui.number(format='%d').classes('w-24')
                height_input.bind_value(self.form, 'window_height')
                PropertySheet.name_control(control=height_input, title=say('Window height'))
            size_line.bind_visibility_from(self.form, 'custom_window')
            self.window_label = ui.label().classes('hint bad')

    def _add_fingerprint_rows(self):
        """
        Add the number and the keys of the fingerprint.
        """
        with PropertySheet.add_row(say('Fingerprint number')) as self.seed_row:
            self.seed_input = ui.number(format='%d').bind_value(self.form, 'seed')
            self.seed_input.on_value_change(self.mapper.device_fields.refresh)
            self.seed_input.on('blur', self._save)
            PropertySheet.name_control(
                control=self.seed_input,
                title=say('Fingerprint number'),
            )
            self.seed_label = ui.label().classes('hint')
        with PropertySheet.add_row(say('Fingerprint keys')) as self.config_row:
            self.config_input = ui.textarea(
                placeholder=FINGERPRINT_CONFIG_PLACEHOLDER,
            )
            self.config_input.bind_value(self.form, 'fingerprint_config')
            self.config_input.props('autogrow rows=1').classes('mono')
            self.config_input.on('blur', self._save)
            PropertySheet.name_control(
                control=self.config_input,
                title=say('Fingerprint keys'),
            )
            ui.label(say(FINGERPRINT_CONFIG_HINT)).classes('hint')

    def _add_profile_facts(self):
        """
        Add the id, the folder and the date of a saved profile and the reset of its data.
        """
        data_path: Path = self.store.determine_browser_path(self.profile)
        with PropertySheet.add_row('Id'), ui.element('div').classes('sheet-line'):
            ui.label(self.profile.profile_id).classes('mono')
            copy_button: ui.button = Buttons.link(say('Copy'))
            copy_button.props['data-copy'] = self.profile.profile_id
        with (
            PropertySheet.add_row(say('Data folder')),
            ui.element('div').classes('sheet-line'),
        ):
            ui.label(str(data_path)).classes('mono path')
            if self.state.is_local:
                Buttons.link(
                    say('verb|Open'),
                    on_click=partial(FolderOpener.open_folder, data_path),
                )
        with PropertySheet.add_row(say('Created')):
            created: str = self.formatter.full_date(self.profile.created_at)
            if self.profile.legacy:
                created = say('{date}, converted from version 1.x', date=created)
            ui.label(created)
        self.reset_button = Buttons.quiet(
            say('Reset browser data…'),
            on_click=self._ask_reset,
        )
        self.reset_button.classes('bad self-start -ml-2')

    def _add_more_section(self):
        """
        Add the rare settings, collapsed.
        """
        self.more_expansion = ui.expansion(say('More settings')).classes('w-full')
        self.more_expansion.props('dense expand-icon=sym_o_expand_more header-class=section-title')
        with self.more_expansion, ui.element('div').classes('sheet'):
            with PropertySheet.add_row(say('Start pages')):
                start_pages: ui.textarea = ui.textarea(placeholder='https://example.com')
                start_pages.bind_value(self.form, 'start_urls')
                start_pages.props('autogrow rows=1').on('blur', self._save)
                PropertySheet.name_control(control=start_pages, title=say('Start pages'))
                ui.label(
                    say('One per line, opened when there are no saved tabs.'),
                ).classes('hint')
            self._add_window_row()
            with PropertySheet.add_row(say('Extensions')):
                self.extension_field = ExtensionField(
                    state=self.state,
                    form=self.form,
                    generate_profile=self._generate_form_profile,
                )
                self.extension_field.render()
            with PropertySheet.add_row(say('Automation')):
                ui.switch(say('Open a CDP port for Playwright and Puppeteer')).bind_value(
                    self.form,
                    'cdp',
                ).props('dense')
            with PropertySheet.add_row(say('Memory')):
                ui.switch(say('Save memory')).bind_value(self.form, 'lean').props('dense')
                ui.label(say(LEAN_HINT)).classes('hint')
            self._add_fingerprint_rows()
            if not self.is_draft:
                self._add_profile_facts()

    def _add_header(self):
        """
        Add the name with the state of the form, the start and the close buttons.
        """
        with ui.element('div').classes('panel-header'):
            with ui.element('div').classes('cut col'):
                title: str = say('New profile') if self.is_draft else self.profile.name
                self.title_label = ui.label(title).classes('page-title cut')
                if not self.is_draft:
                    with ui.element('div').classes('sheet-line hint'):
                        self.save_status.render()
                        self.restart_button = Buttons.link(
                            say('Restart'),
                            on_click=self._restart,
                        )
                        Buttons.disable_hidden(self.restart_button)
            if not self.is_draft:
                self.start_button = Buttons.primary(
                    say('Start'),
                    on_click=self._start,
                    icon='play_arrow',
                )
                Buttons.disable_hidden(self.start_button)
                self.stop_button = Buttons.default(say('Stop'), on_click=self._stop)
                self.stop_button.classes('btn-stopping')
            Buttons.icon(icon='close', label=say('Close'), on_click=self._close)

    def _add_footer(self):
        """
        Add the buttons that create the profile.
        """
        with ui.element('div').classes('panel-footer'):
            Buttons.primary(
                say('Create and start'),
                on_click=partial(self._create, is_started=True),
            )
            Buttons.default(say('Create'), on_click=partial(self._create, is_started=False))

    def show(
        self,
        profile_id: str | None,
        opened_fields: Set[str] = frozenset(),
    ):
        """
        Show the panel of a profile, or of a new one without an id.
        """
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
        if not self.dialog:
            self.dialog = ui.dialog().props('position=right full-height persistent')
            self.dialog.on('shake', self._close)
            ui.context.client.on_delete(self._forget_tab)
        self.dialog.clear()
        with self.dialog, ui.card().props('flat').classes('panel') as card:
            self._add_header()
            with ui.element('div').classes('panel-body'):
                if not self.is_draft:
                    self.reason_label = ui.label().classes('bad')
                self._add_general_section()
                self._add_proxy_section()
                self._add_browser_section()
                self._add_summary_section()
                self._add_more_section()
            if self.is_draft:
                self._add_footer()
                card.on('keydown.ctrl.enter', partial(self._create, is_started=True))
                card.on('keydown.meta.enter', partial(self._create, is_started=True))
            self.timer = ui.timer(0.25, self._refresh)
        if not self.is_draft:
            self.state.autosaves.append(self.autosave)
            self._open_refused_keys()
            self._open_problems(opened_fields)
        self._refresh()
        self.dialog.open()

    def open_again(self, profile_id: str):
        """
        Show the panel that was open before the page loaded again, a deleted profile has none.
        """
        if (
            profile_id in self.state.draft_by_profile
            or profile_id in self.store.profile_by_id
        ):
            self.show(profile_id)
