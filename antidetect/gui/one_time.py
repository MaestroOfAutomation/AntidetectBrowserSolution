import asyncio
from collections.abc import Callable
from functools import partial

from nicegui import ui

from antidetect.gui.constants import ONE_TIME_PROXY_LOST_TEXT, ONE_TIME_TEXT
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.proxy_field import ProxyField
from antidetect.gui.state import GuiState
from antidetect.gui.structures import ProfileForm
from antidetect.gui.templates import TemplateField
from antidetect.gui.widgets import Buttons, PropertySheet, Toast
from antidetect.own_ip import OwnIpForbiddenError
from antidetect.profile_templates import ProfileTemplates
from antidetect.store import Store
from antidetect.structures import (
    OneTimeChoice,
    Profile,
    ProfileTemplate,
    ProxyEntry,
)


class OneTimeProfile:
    """
    Button that opens a browser which vanishes with its profile after it closes.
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
        self.button: ui.button | None = None

    def _is_proxy_lost(self) -> bool:
        """
        Check if the proxy of the last time is deleted.
        """
        choice: OneTimeChoice | None = self.store.settings.one_time

        return bool(
            choice
            and choice.proxy_id
            and choice.proxy_id not in self.store.proxy_by_id,
        )

    def _generate_draft(self, choice: OneTimeChoice) -> Profile:
        """
        Generate the profile of a choice without a device.
        """
        templates: ProfileTemplates = ProfileTemplates(self.store)
        template: ProfileTemplate | None = templates.find_template(
            choice.template,
        )
        draft: Profile = Profile(
            name='',
            browser=self.state.determine_default_browser(),
        )
        if template:
            draft = templates.generate_profile(template=template, name='')
        changes: dict[str, object] = {
            'proxy_id': choice.proxy_id,
            'throwaway': True,
        }
        if choice.proxy_id:
            changes |= self.state.manager.sticky.determine_switches(
                profile=draft.model_copy(update=changes),
                keep_one_ip=True,
            )

        return draft.model_copy(update=changes)

    def _find_choice(self) -> OneTimeChoice | None:
        """
        Return the proxy and the template of the last time, None while a person has to choose.
        """
        choice: OneTimeChoice | None = self.store.settings.one_time
        if not choice and not self.store.proxy_by_id:
            choice = OneTimeChoice()
        if not choice or self._is_proxy_lost():
            return None

        draft: Profile = self._generate_draft(choice)
        if self.state.manager.own_ip.is_forbidden(draft):
            return None

        return choice

    async def _create(self, choice: OneTimeChoice) -> Profile:
        """
        Create the profile of a choice with a device of its own.
        """
        draft: Profile = self._generate_draft(choice)
        seed: int = await asyncio.to_thread(self.store.draw_seed, draft)
        name: str = self.store.generate_name(base='One-time', first_index=1)

        return self.store.save_profile(
            draft.model_copy(update={'name': name, 'seed': seed}),
        )

    async def _open(self, choice: OneTimeChoice):
        """
        Create the profile and start it, a double click makes one.
        """
        self.button.set_enabled(False)
        try:
            profile: Profile = await self._create(choice)
            self.state.mark_changed()
            self.on_created(profile.profile_id)
            await self.starter.start(profile.profile_id)

        except OSError as error:
            Toast.error(Formatter.save_error(error))

        finally:
            self.button.set_enabled(True)

    def refresh(self):
        """
        Say on the button where the next profile goes out.
        """
        choice: OneTimeChoice | None = self._find_choice()
        title: str = say('A clean browser that vanishes when you close it')
        entry: ProxyEntry | None = None
        if choice and choice.proxy_id:
            entry = self.store.get_proxy(choice.proxy_id)
        if entry:
            title = say(
                'A clean browser that vanishes when you close it, through {proxy}',
                proxy=entry.label or self.store.parse_proxy(entry).masked,
            )
        elif choice:
            title = say(
                'A clean browser that vanishes when you close it, with your own IP',
            )
        if self.button.props.get('title') != title:
            self.button.props['title'] = title

    async def _take_choice(
        self,
        form: ProfileForm,
        proxy_field: ProxyField,
        template_field: TemplateField,
        dialog: ui.dialog,
    ):
        """
        Remember the choice of the dialog for the next click and open the profile.
        """
        if not proxy_field.take_typed():
            return

        template: ProfileTemplate | None = template_field.chosen
        choice: OneTimeChoice = OneTimeChoice(
            proxy_id=form.proxy_id or None,
            template=template.name if template else '',
        )
        try:
            self.state.manager.own_ip.raise_if_forbidden(
                self._generate_draft(choice),
            )

        except OwnIpForbiddenError as error:
            Toast.error(Formatter.sentence(say_finished(str(error))))
            return

        self.store.update_settings({'one_time': choice})
        dialog.close()
        self.refresh()
        await self._open(choice)

    def show(self):
        """
        Ask for the proxy and the template.
        """
        choice: OneTimeChoice = self.store.settings.one_time or OneTimeChoice()
        is_proxy_lost: bool = self._is_proxy_lost()
        form: ProfileForm = ProfileForm(
            browser=self.state.determine_default_browser(),
            proxy_id='' if is_proxy_lost else choice.proxy_id or '',
        )
        proxy_field: ProxyField = ProxyField(state=self.state, form=form)
        template_field: TemplateField = TemplateField(state=self.state)
        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog'):
            ui.label(say('One-time profile')).classes('dialog-title')
            ui.label(say(ONE_TIME_TEXT))
            if is_proxy_lost:
                ui.label(say(ONE_TIME_PROXY_LOST_TEXT)).classes('warn')
            with ui.element('div').classes('sheet'):
                with PropertySheet.add_row(say('Proxy')):
                    proxy_field.render()
                template_field.render(is_hidden_without_any=True)
            if choice.template in template_field.select.options:
                template_field.select.set_value(choice.template)
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=dialog.close)
                Buttons.primary(
                    say('Start'),
                    on_click=partial(
                        self._take_choice,
                        form=form,
                        proxy_field=proxy_field,
                        template_field=template_field,
                        dialog=dialog,
                    ),
                )
        dialog.on('hide', dialog.delete)
        dialog.open()

    async def start(self):
        """
        Open a profile as the last time, or ask for the proxy at the first time.
        """
        choice: OneTimeChoice | None = self._find_choice()
        if not choice:
            self.show()
            return

        await self._open(choice)

    def render(self):
        """
        Add the button with the choice beside it.
        """
        with ui.element('div').classes('split-button'):
            self.button = Buttons.default(
                say('One-time'),
                on_click=self.start,
                icon='hourglass_empty',
            )
            self.button.props['aria-label'] = say('One-time profile')
            Buttons.icon(
                icon='expand_more',
                label=say('Proxy of the one-time profile'),
                on_click=self.show,
            )
        self.refresh()
