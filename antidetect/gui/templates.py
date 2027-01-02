import asyncio
import dataclasses
from collections.abc import Awaitable, Callable
from functools import partial

from nicegui import Client, background_tasks, ui

from antidetect.gui.constants import (
    BROWSER_TITLE_BY_KIND,
    FINGERPRINT_PLATFORM_TITLE_BY_NAME,
    NO_TEMPLATES_TEXT,
    PROFILE_COUNT_ERROR,
    TEMPLATE_TEXT,
)
from antidetect.gui.device import DeviceFields
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.proxy_field import ProxyActions
from antidetect.gui.proxy_list import ProxyListField
from antidetect.gui.state import GuiState
from antidetect.gui.structures import SeveralProfilesForm
from antidetect.gui.widgets import Buttons, PropertySheet, Toast
from antidetect.profile_templates import ProfileTemplates
from antidetect.store import (
    DuplicateNameError,
    ProfileNotFoundError,
    ProxyNotFoundError,
    ProxyPortsTakenError,
    Store,
)
from antidetect.structures import (
    BrowserKind,
    FingerprintPlatform,
    Profile,
    ProfileTemplate,
)


class ProfileCount:
    """
    Number of new profiles in a form.
    """

    @staticmethod
    def find_problem(count: float | None) -> str | None:
        """
        Return what is wrong with the number of new profiles.
        """
        is_right: bool = bool(count) and 1 <= count <= 500 and count % 1 == 0

        return None if is_right else say(PROFILE_COUNT_ERROR)

    @classmethod
    def add_input(cls) -> ui.number:
        """
        Add the field of the number.
        """
        # Trap: with 'min' and 'max' NiceGUI turns 900 into 500 without a word.
        count_input: ui.number = ui.number(validation=cls.find_problem)
        PropertySheet.name_control(control=count_input, title=say('How many'))

        return count_input


class TemplateField:
    """
    Select of a template, the same one in every form that makes profiles.
    """

    def __init__(
        self,
        state: GuiState,
        on_change: Callable[[], None] | None = None,
        can_delete: bool = False,
        is_described: bool = True,
    ):
        self.on_change: Callable[[], None] | None = on_change
        self.can_delete: bool = can_delete
        self.is_described: bool = is_described
        self.templates: ProfileTemplates = ProfileTemplates(state.manager.store)
        self.chosen: ProfileTemplate | None = None
        self.select: ui.select | None = None
        self.hint: ui.label | None = None
        self.delete_button: ui.button | None = None

    @staticmethod
    def describe(template: ProfileTemplate, extension_count: int) -> str:
        """
        Describe the settings of a template: 'ABS, Windows, tags: shop, 2 extensions'.
        """
        parts: list[str] = [BROWSER_TITLE_BY_KIND[template.browser]]
        platform: FingerprintPlatform | None = template.fingerprint_platform
        if template.browser is BrowserKind.ABS and platform:
            parts.append(say(FINGERPRINT_PLATFORM_TITLE_BY_NAME[platform]))
        if template.tags:
            parts.append(
                say('tags: {tags}', tags=Formatter.join(template.tags)),
            )
        if extension_count:
            parts.append(say('{count} extensions', count=extension_count))
        if template.start_urls:
            parts.append(
                say('{count} start pages', count=len(template.start_urls)),
            )
        parts.extend(filter(None, (template.timezone, template.language)))
        if template.window_width and template.window_height:
            parts.append(f'{template.window_width}×{template.window_height}')

        return Formatter.join(parts)

    def _show_chosen(self):
        """
        Show what the chosen template has.
        """
        text: str = ''
        if self.chosen:
            text = self.describe(
                template=self.chosen,
                extension_count=self.templates.count_extensions(self.chosen),
            )
        elif len(self.select.options) == 1:
            text = say(NO_TEMPLATES_TEXT)
        self.hint.set_text(text)
        self.delete_button.set_visibility(self.can_delete and bool(self.chosen))

    def _choose(self, name: str):
        """
        Take the template with this name, an empty name is no template.
        """
        self.chosen = self.templates.find_template(name) if name else None
        self._show_chosen()
        if self.on_change:
            self.on_change()

    def refresh(self):
        """
        Show the saved templates again.
        """
        names: list[str] = [
            template.name
            for template in self.templates.list_templates()
        ]
        chosen_name: str = self.chosen.name if self.chosen else ''
        self.select.set_options(
            {'': say('No template'), **{name: name for name in names}},
            value=chosen_name if chosen_name in names else '',
        )
        self._show_chosen()

    def _bring_back(self, template: ProfileTemplate):
        """
        Save a deleted template again and choose it.
        """
        self.templates.save(template)
        if not self.select.is_deleted:
            self.chosen = template
            self.refresh()

    def _delete(self):
        """
        Delete the chosen template with a way back.
        """
        template: ProfileTemplate = self.chosen
        self.templates.delete(template.name)
        self.refresh()
        Toast.show_undo(
            text=say('The template {name} is deleted.', name=template.name),
            on_undo=partial(self._bring_back, template),
        )

    def render(self, is_hidden_without_any: bool = False):
        """
        Add the row of the template, it can stay out of a form while there is none.
        """
        with PropertySheet.add_row(say('Template')) as row:
            with ui.element('div').classes('sheet-line'):
                self.select = ui.select(
                    {'': say('No template')},
                    value='',
                    on_change=lambda event: self._choose(event.value),
                ).classes('col')
                PropertySheet.name_control(control=self.select, title=say('Template'))
                self.delete_button = Buttons.icon(
                    icon='delete',
                    label=say('Delete the template'),
                    on_click=self._delete,
                )
            self.hint = ui.label().classes('hint')
            self.hint.set_visibility(self.is_described)
        self.refresh()
        if is_hidden_without_any:
            row.set_visibility(len(self.select.options) > 1)


class SaveTemplateDialog:
    """
    Dialog that keeps the settings of a profile for new ones.
    """

    def __init__(self, state: GuiState, open_several: Callable[[str], None]):
        self.open_several: Callable[[str], None] = open_several
        self.templates: ProfileTemplates = ProfileTemplates(state.manager.store)

    def _save(self, profile: Profile, name_input: ui.input, dialog: ui.dialog):
        """
        Save the template and offer the first profiles from it.
        """
        name: str = name_input.value.strip()
        if not name:
            return

        try:
            self.templates.save(
                self.templates.generate_template(name=name, profile=profile),
            )

        except OSError as error:
            Toast.error(Formatter.save_error(error))
            return

        dialog.close()
        Toast.show_button(
            text=say('The template {name} is saved.', name=name),
            button_title=say('New profiles…'),
            on_click=partial(self.open_several, name),
            timeout_ms=15000,
        )

    def _show_button(self, name_input: ui.input, save_button: ui.button):
        """
        Say on the button if a template with this name goes.
        """
        name: str = name_input.value.strip()
        is_taken: bool = bool(name) and bool(self.templates.find_template(name))
        save_button.set_text(say('Replace') if is_taken else say('Save'))
        save_button.set_enabled(bool(name))

    def show(self, profile: Profile):
        """
        Ask for the name of the template.
        """
        template: ProfileTemplate = self.templates.generate_template(
            name=profile.name,
            profile=profile,
        )
        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog'):
            ui.label(say('Save as a template')).classes('dialog-title')
            name_input: ui.input = ui.input(value=profile.name).classes('w-full')
            name_input.props('autofocus maxlength=100')
            name_input.on('focus', js_handler='(event) => event.target.select()')
            PropertySheet.name_control(control=name_input, title=say('Name'))
            ui.label(
                TemplateField.describe(
                    template=template,
                    extension_count=self.templates.count_extensions(template),
                ),
            )
            ui.label(say(TEMPLATE_TEXT)).classes('hint')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=dialog.close)
                save = partial(
                    self._save,
                    profile=profile,
                    name_input=name_input,
                    dialog=dialog,
                )
                save_button: ui.button = Buttons.primary(say('Save'), on_click=save)
        name_input.on('keydown.enter', save)
        show_button = partial(
            self._show_button,
            name_input=name_input,
            save_button=save_button,
        )
        name_input.on_value_change(lambda: show_button())
        show_button()
        dialog.on('hide', dialog.delete)
        dialog.open()


class SeveralProfilesDialog:
    """
    Dialog that makes many profiles at once, with a template or without one.
    """

    def __init__(
        self,
        state: GuiState,
        on_created: Callable[[str], None],
        open_proxies: Callable[[list[str]], None],
        check_proxies: Callable[[list[str]], Awaitable[None]] | None = None,
    ):
        self.state: GuiState = state
        self.store: Store = state.manager.store
        self.on_created: Callable[[str], None] = on_created
        self.open_proxies: Callable[[list[str]], None] = open_proxies
        self.check_proxies: Callable[[list[str]], Awaitable[None]] | None = (
            check_proxies
        )
        self.proxy_actions: ProxyActions = ProxyActions(state)
        self.form: SeveralProfilesForm = SeveralProfilesForm()
        self.proxy_list: ProxyListField | None = None
        self.template_field: TemplateField = TemplateField(
            state=state,
            on_change=self._take_template,
            can_delete=True,
        )
        self.browser_label: ui.label | None = None
        self.browser_hint: ui.label | None = None
        self.create_button: ui.button | None = None

    def _generate_draft(self, name: str) -> Profile:
        """
        Generate a profile of the form without a device.
        """
        template: ProfileTemplate | None = self.template_field.chosen
        if template:
            return self.template_field.templates.generate_profile(
                template=template,
                name=name,
            )

        return Profile(
            name=name,
            browser=self.state.determine_default_browser(),
        )

    def _show_browser(self):
        """
        Name the browser of the new profiles and the device that sites see in it.
        """
        browser: BrowserKind = self._generate_draft(self.form.name).browser
        self.browser_label.set_text(BROWSER_TITLE_BY_KIND[browser])
        self.browser_hint.set_text(
            say('Each profile gets a device of its own.')
            if browser is BrowserKind.ABS
            else DeviceFields.generate_browser_hint(browser),
        )

    def _take_template(self):
        """
        Name the new profiles after the chosen template until a person writes a name.
        """
        chosen: ProfileTemplate | None = self.template_field.chosen
        if self.form.name == self.form.offered_name:
            self.form.name = chosen.name if chosen else 'Profile'
            self.form.offered_name = self.form.name
        self._show_browser()

    def _show_button(self):
        """
        Say on the button how many profiles it makes.
        """
        is_right: bool = not ProfileCount.find_problem(self.form.profile_count)
        count: int = int(self.form.profile_count) if is_right else 0
        self.proxy_list.show(count)
        self.create_button.set_enabled(
            is_right and self.proxy_list.is_ready(count),
        )
        if is_right:
            self.create_button.set_text(
                say('Create {count} profiles', count=count),
            )

    async def _create_profile(self, base: str, proxy_id: str | None) -> Profile:
        """
        Create a profile with a free device and its proxy.
        """
        draft: Profile = self._generate_draft(base)
        if proxy_id:
            draft = draft.model_copy(update={'proxy_id': proxy_id})
            switches: dict[str, bool] = (
                self.state.manager.sticky.determine_switches(
                    profile=draft,
                    keep_one_ip=self.proxy_list.preview.is_kept,
                )
            )
            draft = draft.model_copy(update=switches)
        seed: int = await asyncio.to_thread(self.store.draw_seed, draft)
        changes: dict[str, object] = {
            'name': self.store.generate_name(base=base, first_index=1),
            'seed': seed,
        }

        return self.store.save_profile(draft.model_copy(update=changes))

    def _check_new_proxies(self, client: Client):
        """
        Check the pasted proxies in the background, those that the app has checked stay.
        """
        proxy_ids: list[str] = [
            entry.proxy_id
            for entry in self.proxy_list.saved_entries
            if not entry.check
        ]
        if self.check_proxies and proxy_ids:
            background_tasks.create(
                self.check_proxies(proxy_ids),
                context=client,
            )

    def _give_exits(
        self,
        proxy_by_profile: dict[str, str],
        client: Client,
    ) -> str:
        """
        Give the profiles their ports and sessions, return what went wrong.
        """
        try:
            self.state.families.assign(
                proxy_by_profile=proxy_by_profile,
                keep_one_ip=self.proxy_list.preview.is_kept,
            )

        except (
            ProfileNotFoundError,
            ProxyNotFoundError,
            ProxyPortsTakenError,
        ) as error:
            return say_finished(str(error))

        self.proxy_actions.try_sessions(
            profile_ids=list(proxy_by_profile),
            client=client,
        )

        return ''

    async def _create(self, dialog: ui.dialog, sheet: ui.element):
        """
        Create the profiles, each one with a free device, a closed dialog stops it.
        """
        if not self.create_button.enabled:
            return

        self.create_button.set_enabled(False)
        sheet.props('inert')
        form: SeveralProfilesForm = dataclasses.replace(self.form)
        base: str = form.name.strip() or 'Profile'
        count: int = int(form.profile_count)
        profile_ids: list[str] = []
        proxy_by_profile: dict[str, str] = {}
        problem: str = ''
        proxy_ids: list[str] = self.proxy_list.save(count)
        for index in range(count):
            if not dialog.value:
                break

            self.create_button.set_text(
                say('Created {number} of {total}…', number=index, total=count),
            )
            proxy_id: str | None = (
                proxy_ids[index]
                if index < len(proxy_ids)
                else None
            )
            try:
                profile: Profile = await self._create_profile(
                    base=base,
                    proxy_id=proxy_id,
                )

            except (DuplicateNameError, ProxyNotFoundError, OSError) as error:
                problem = Formatter.save_error(error)
                break

            profile_ids.append(profile.profile_id)
            if proxy_id:
                proxy_by_profile[profile.profile_id] = proxy_id
        if proxy_by_profile:
            exits_problem: str = self._give_exits(
                proxy_by_profile=proxy_by_profile,
                client=dialog.client,
            )
            problem = problem or exits_problem
        self._check_new_proxies(dialog.client)
        self.state.mark_changed()
        if dialog.is_deleted:
            return

        dialog.close()
        if problem:
            Toast.error(problem)
        if not profile_ids:
            return

        self.on_created(profile_ids[0])
        if proxy_by_profile:
            Toast.show(say('Created {count} profiles.', count=len(profile_ids)))
            return

        Toast.show_button(
            text=say(
                '{count} profiles are added. They have no proxy yet.',
                count=len(profile_ids),
            ),
            button_title=say('Choose a proxy…'),
            on_click=partial(self.open_proxies, profile_ids),
            timeout_ms=15000,
        )

    def show(self, template_name: str = ''):
        """
        Ask for the template, the name, the number and the proxies.
        """
        self.form = SeveralProfilesForm()
        self.proxy_list = ProxyListField(
            state=self.state,
            form=self.form,
            on_change=self._show_button,
        )
        self.template_field.chosen = None
        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog'):
            ui.label(say('Several new profiles')).classes('dialog-title')
            with ui.element('div').classes('sheet') as sheet:
                self.template_field.render()
                with PropertySheet.add_row(say('Name')):
                    name_input: ui.input = ui.input().bind_value(self.form, 'name')
                    PropertySheet.name_control(control=name_input, title=say('Name'))
                    ui.label(say('A number is added to each one.')).classes('hint')
                with PropertySheet.add_row(say('How many')):
                    count_input: ui.number = ProfileCount.add_input()
                    count_input.bind_value(self.form, 'profile_count')
                with PropertySheet.add_row(say('Browser')):
                    self.browser_label = ui.label().classes('path')
                    self.browser_hint = ui.label().classes('hint')
                self.proxy_list.render()
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=dialog.close)
                self.create_button = Buttons.primary(
                    say('Create'),
                    on_click=partial(self._create, dialog=dialog, sheet=sheet),
                )
        count_input.on_value_change(self._show_button)
        self._show_button()
        self._show_browser()
        if template_name in self.template_field.select.options:
            self.template_field.select.set_value(template_name)
        dialog.on('hide', dialog.delete)
        dialog.open()
