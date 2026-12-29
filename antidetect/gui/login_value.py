import re
from collections.abc import Callable
from functools import partial

from nicegui import ui
from nicegui.events import ValueChangeEventArguments

from antidetect.ai.login_values import LoginValues
from antidetect.ai.structures import AiTask, ValueKind, ValueSource
from antidetect.ai.value_book import ValueBook
from antidetect.gui.constants import CODE_NAME_PATTERN, SHARED_DOMAIN_PATTERN
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished, say_titles
from antidetect.gui.login_form import LoginForm
from antidetect.gui.login_texts import (
    LOGIN_VALUE_CODE_HINT,
    LOGIN_VALUE_FEW_TEXT,
    LOGIN_VALUE_HINT,
    LOGIN_VALUE_MANY_HINT,
    LOGIN_VALUE_PART_TITLES,
)
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons, PropertySheet
from antidetect.login_vault import VAULT_ERRORS
from antidetect.logins import LoginBook
from antidetect.structures import SiteLogin, TypedPart


class LoginValueFields:
    """
    Choice of the accounts that a task may use for a value.
    """

    def __init__(
        self,
        state: GuiState,
        list_row_ids: Callable[[], list[str]],
        on_change: Callable[[], object],
    ):
        self.state: GuiState = state
        self.book: LoginBook = state.manager.logins
        self.list_row_ids: Callable[[], list[str]] = list_row_ids
        self.on_change: Callable[[], object] = on_change
        self.task: AiTask = AiTask()
        self.offered_names: set[str] = set()
        self.box: ui.element | None = None

    def _list_logins(self) -> list[SiteLogin]:
        """
        Return the accounts, none while they are closed.
        """
        try:
            return self.book.list_logins()

        except VAULT_ERRORS:
            return []

    @staticmethod
    def _find_site_name(site: str) -> str:
        """
        Return the name that people call a site: 'shop.com.au' -> 'shop', 'x.com' -> 'x.com'.
        """
        labels: list[str] = site.split('.')[:-1]
        if len(labels) > 1 and re.fullmatch(SHARED_DOMAIN_PATTERN, labels[-1]):
            labels.pop()
        name: str = labels[-1] if labels else site

        return name if len(name) > 1 else site

    def _is_about(self, login: SiteLogin) -> bool:
        """
        Check if the task names the site of an account: 'Open GitHub and star the repository'.
        """
        name: str = self._find_site_name(login.site)
        words: str = '|'.join(map(re.escape, (login.site, name)))

        return bool(
            re.search(rf'(?<![\w-])(?:{words})(?![\w-])', self.task.prompt, re.IGNORECASE),
        )

    def _share(self, name: str, login_ids: list[str]):
        """
        Give the accounts of a value to the others too, a login goes with its own password.
        """
        old_ids: list[str] = self.task.source_by_name[name].login_ids
        for other_name, source in self.task.source_by_name.items():
            is_shared: bool = (
                source.has_logins
                and source.login_ids in ([], old_ids)
            )
            if other_name == name or is_shared:
                self.task.source_by_name[other_name] = source.model_copy(
                    update={'login_ids': login_ids},
                )

    def fit(self, name: str):
        """
        Choose the part and the accounts of a value that comes from Logins from now on.
        """
        source: ValueSource = self.task.source_by_name[name]
        known_ids: list[str] = next(
            (
                other.login_ids
                for other_name, other in self.task.source_by_name.items()
                if other_name != name and other.has_logins and other.login_ids
            ),
            [],
        )
        part: TypedPart = LoginValues.determine_part(source)
        if source.kind is ValueKind.LOGIN:
            is_secret: bool = ValueBook.is_secret_name(name)
            part = TypedPart.PASSWORD if is_secret else TypedPart.LOGIN
        site_ids: list[str] = [
            login.login_id
            for login in self._list_logins()
            if login.has_part(part) and self._is_about(login)
        ]
        self.task.source_by_name[name] = source.model_copy(
            update={
                'login_ids': source.login_ids or known_ids or site_ids,
                'login_part': part,
            },
        )

    def offer_codes(self):
        """
        Take {code} from the 2FA key of the site that the task names.
        """
        has_number: bool = any(
            source.kind in (ValueKind.NUMBER, ValueKind.CODE)
            for source in self.task.source_by_name.values()
        )
        for name in ValueBook.list_names(self.task.prompt):
            source: ValueSource = self.task.source_by_name.get(name, ValueSource())
            is_free: bool = (
                name not in self.offered_names
                and source == ValueSource()
                and not any(
                    texts.get(name)
                    for texts in self.task.text_by_name_by_profile.values()
                )
            )
            if has_number or not is_free or not re.fullmatch(
                CODE_NAME_PATTERN, name, re.IGNORECASE,
            ):
                continue

            has_key: bool = any(
                login.two_factor and self._is_about(login)
                for login in self._list_logins()
            )
            if has_key:
                self.offered_names.add(name)
                self.task.source_by_name[name] = ValueSource(
                    kind=ValueKind.TWO_FACTOR,
                )
                self.fit(name)

    def _pick_logins(self, name: str, event: ValueChangeEventArguments):
        """
        Remember the accounts that the task may use.
        """
        self._share(name=name, login_ids=list(event.value or []))
        self.on_change()

    def _pick_part(self, name: str, event: ValueChangeEventArguments):
        """
        Remember which part of the account a value is.
        """
        source: ValueSource = self.task.source_by_name[name]
        self.task.source_by_name[name] = source.model_copy(
            update={'login_part': TypedPart(event.value)},
        )

    def _add_login(self, name: str):
        """
        Show the form of a new account and take the account into the task.
        """
        # Trap: NiceGUI deletes a 'ui.dialog' together with the fields that are drawn again.
        with self.box.parent_slot:
            LoginForm(
                state=self.state,
                on_saved=partial(self._take_saved, name),
            ).show()

    def _take_saved(self, name: str, login: SiteLogin):
        """
        Give a new account to the task.
        """
        self.state.mark_changed()
        login_ids: list[str] = self.task.source_by_name[name].login_ids
        self._share(name=name, login_ids=[*login_ids, login.login_id])
        self.on_change()

    def _add_hint(self, source: ValueSource, chosen_count: int):
        """
        Add how the runs share the accounts, or that there are too few.
        """
        run_count: int = len(self.list_row_ids())
        if 1 < chosen_count < run_count:
            ui.label(
                say(
                    LOGIN_VALUE_FEW_TEXT,
                    login_count=chosen_count,
                    run_count=run_count,
                ),
            ).classes('hint bad')
        elif chosen_count > 1:
            ui.label(say(LOGIN_VALUE_MANY_HINT)).classes('hint')
        elif source.kind is ValueKind.TWO_FACTOR:
            ui.label(say(LOGIN_VALUE_CODE_HINT)).classes('hint')
        else:
            ui.label(say(LOGIN_VALUE_HINT)).classes('hint')

    def generate_state(self) -> tuple[object, ...]:
        """
        Return what the fields depend on.
        """
        return (
            [login.login_id for login in self._list_logins()],
            [source.login_ids for source in self.task.source_by_name.values()],
        )

    def add(self, name: str):
        """
        Add the choice of the accounts and of their part.
        """
        source: ValueSource = self.task.source_by_name[name]
        part: TypedPart = LoginValues.determine_part(source)
        try:
            logins: list[SiteLogin] = self.book.list_logins()

        except VAULT_ERRORS as error:
            ui.label(say_finished(str(error))).classes('hint bad')
            return

        title_by_id: dict[str, str] = {
            login.login_id: Formatter.login_title(login)
            for login in logins
            if login.has_part(part) or login.login_id in source.login_ids
        }
        chosen_ids: list[str] = [
            login_id
            for login_id in source.login_ids
            if login_id in title_by_id
        ]
        if title_by_id:
            with ui.element('div').classes('typed-line'):
                login_select: ui.select = ui.select(
                    title_by_id,
                    value=chosen_ids,
                    multiple=True,
                    with_input=True,
                    on_change=partial(self._pick_logins, name),
                )
                login_select.props('outlined dense options-dense use-chips')
                PropertySheet.name_control(
                    control=login_select,
                    title=say('Logins for {name}', name=name),
                )
                if source.kind is ValueKind.LOGIN:
                    part_select: ui.select = ui.select(
                        say_titles(LOGIN_VALUE_PART_TITLES),
                        value=source.login_part.value,
                        on_change=partial(self._pick_part, name),
                    )
                    part_select.props('outlined dense options-dense')
                    PropertySheet.name_control(
                        control=part_select,
                        title=say('Part of the login for {name}', name=name),
                    )
        if not chosen_ids:
            with ui.element('div').classes('sheet-line'):
                ui.label(
                    say('Choose the logins of this task.')
                    if title_by_id
                    else say('No logins yet.'),
                ).classes('hint bad')
                Buttons.link(say('Add a login…'), on_click=partial(self._add_login, name))
            return

        self._add_hint(source=source, chosen_count=len(chosen_ids))
