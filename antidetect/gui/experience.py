from functools import partial

from nicegui import ui

from antidetect.ai.service import AiService
from antidetect.ai.structures import SiteNotes
from antidetect.gui.constants import EXPERIENCE_TEXT, RULES_HINT, RULES_PLACEHOLDER
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons, PropertySheet
from antidetect.store import Store


class ExperienceView:
    """
    What all tasks share: the rules of the person and the notes about sites.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.service: AiService = state.ai
        self.store: Store = state.manager.store
        self.formatter: Formatter = Formatter()
        self.seen_rules: str = self.store.settings.ai_rules
        self.shown_texts: dict[str, str] = {}
        self.box_by_host: dict[str, ui.element] = {}
        self.rules_input: ui.textarea | None = None
        self.empty_label: ui.label | None = None
        self.sites_box: ui.element | None = None

    def _save_rules(self, text: str | None):
        """
        Save the rules for all tasks.
        """
        # NiceGUI reports a text of 'set_value()' like a typed one: the rules of another tab too.
        if text == self.seen_rules:
            return

        self.store.update_settings({'ai_rules': text or ''})
        self.seen_rules = self.store.settings.ai_rules
        self.service.mark_changed()

    def _show_rules(self):
        """
        Show the rules that another tab or an import has changed.
        """
        rules: str = self.store.settings.ai_rules
        if rules != self.seen_rules:
            self.seen_rules = rules
            self.rules_input.set_value(rules)

    def _list_texts(self) -> dict[str, str]:
        """
        Return the notes of each site.
        """
        return {
            host: notes.text
            for host, notes in self.service.sites.notes_by_host.items()
        }

    def _save_notes(self, host: str, text: str | None):
        """
        Save the notes that the person has changed.
        """
        self.service.correct_site_notes(host=host, text=text or '')
        # The field that the person types in stays as it is.
        self.shown_texts[host] = self.service.sites.find_text(host)

    def _delete(self, host: str):
        """
        Forget what the AI knows about a site.
        """
        self.service.correct_site_notes(host=host, text='')
        self.box_by_host.pop(host).delete()
        self.refresh()

    def _add_site(self, notes: SiteNotes):
        """
        Add the notes about a site, the sites go by their names.
        """
        with self.sites_box, ui.element('div').classes('site-notes') as site_box:
            with ui.element('div').classes('sheet-line'):
                ui.label(notes.host).classes('name cut')
                ui.label(self.formatter.ago(notes.updated_at)).classes('hint')
                ui.element('div').classes('space')
                Buttons.icon(
                    icon='delete',
                    label=say('Forget {host}', host=notes.host),
                    on_click=partial(self._delete, notes.host),
                )
            notes_input: ui.textarea = ui.textarea(value=notes.text)
            notes_input.props('outlined dense autogrow').classes('w-full')
            PropertySheet.name_control(
                notes_input,
                say('Notes about {host}', host=notes.host),
            )
            self.state.typed_saves.follow(
                control=notes_input,
                save=partial(self._save_notes, notes.host),
            )
        self.box_by_host[notes.host] = site_box
        site_box.move(target_index=sorted(self.box_by_host).index(notes.host))

    def refresh(self):
        """
        Show again the sites that a run or another tab has changed, no other one.
        """
        self.state.typed_saves.flush()
        self._show_rules()
        texts: dict[str, str] = self._list_texts()
        for host in texts.keys() | self.shown_texts.keys():
            if texts.get(host, '') == self.shown_texts.get(host, ''):
                continue

            if host in self.box_by_host:
                self.box_by_host.pop(host).delete()
            if host in texts:
                self._add_site(self.service.sites.notes_by_host[host])
        self.shown_texts = texts
        self.empty_label.set_visibility(not self.box_by_host)

    def render(self):
        """
        Add the rules and the notes to the current container.
        """
        with ui.element('div').classes('task-form wide'):
            PropertySheet.add_title(say('Rules for all tasks'))
            self.rules_input = ui.textarea(
                value=self.seen_rules,
                placeholder=say(RULES_PLACEHOLDER),
            )
            self.rules_input.props('outlined dense autogrow').classes('w-full')
            PropertySheet.name_control(self.rules_input, say('Rules for all tasks'))
            self.state.typed_saves.follow(
                control=self.rules_input,
                save=self._save_rules,
            )
            ui.label(say(RULES_HINT)).classes('hint')
            PropertySheet.add_title(say('What the AI knows about sites'))
            ui.label(say(EXPERIENCE_TEXT)).classes('hint')
            self.empty_label = ui.label(
                say('Nothing yet: the AI writes here after its runs.'),
            )
            self.empty_label.classes('muted')
            self.sites_box = ui.element('div').classes('site-list')
        self.refresh()
