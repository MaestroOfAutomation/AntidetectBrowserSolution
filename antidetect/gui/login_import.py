import asyncio
import shutil
from collections import Counter
from collections.abc import Callable
from functools import partial
from pathlib import Path

from nicegui import ui
from nicegui.events import UploadEventArguments

from antidetect.ai.text_decoder import TextDecoder
from antidetect.constants import SEALED_FILE_SUFFIX, SETTINGS_FILE_TEXT
from antidetect.gui.constants import FILE_PICK_HANDLER
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.login_texts import (
    CHANGE_TITLES,
    IMPORT_FILES_HINT,
    IMPORT_LEFT_TEXT,
    IMPORT_LINES_PLACEHOLDER,
    IMPORT_LINES_TEXT,
    IMPORT_NOTHING_ERROR,
    IMPORT_PARTS_TEXT,
    IMPORT_PROFILES_ERROR,
    LOGIN_COLUMN_TITLES,
    LOGIN_FILE_SIZE_LIMIT,
    PICTURE_PASTE_HANDLER,
)
from antidetect.gui.moved_profiles import TransferDialog
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons, FileDrop, PropertySheet, Toast
from antidetect.login_files import LoginReader
from antidetect.login_vault import VAULT_ERRORS, LoginVaultError
from antidetect.logins import LoginBook
from antidetect.qr_codes import QrCodeError, QrReader
from antidetect.sealed_file import SealedReader
from antidetect.structures import (
    LoginChange,
    LoginColumn,
    LoginTable,
    ParsedLogin,
    SiteLogin,
    TakenLogins,
    TwoFactorBatch,
)
from antidetect.two_factor import TwoFactorError


class LoginImport:
    """
    Import of accounts from pasted lines, a table, a QR code or a file of another computer.
    """

    def __init__(self, state: GuiState, on_change: Callable[[], object]):
        self.state: GuiState = state
        self.on_change: Callable[[], object] = on_change
        self.book: LoginBook = state.manager.logins
        self.reader: LoginReader = LoginReader()
        self.qr_reader: QrReader = QrReader()
        self.folder: Path = TransferDialog.determine_folder(state.manager)
        self.logins: list[SiteLogin] = []
        self.keys: TwoFactorBatch = TwoFactorBatch(keys=[])
        self.site_input_by_index: dict[int, ui.input] = {}
        self.table: LoginTable = LoginTable(rows=[], columns={})
        self.preview_limit: int = 100
        self.sample_count: int = 3
        self.dialog: ui.dialog | None = None
        self.card: ui.card | None = None
        self.upload: ui.upload | None = None
        self.text_input: ui.textarea | None = None
        self.password_input: ui.input | None = None

    def _finish(self):
        """
        Delete the dialog and the file of another computer.
        """
        shutil.rmtree(self.folder, ignore_errors=True)
        self.dialog.delete()

    def _describe(self, login: SiteLogin) -> str:
        """
        Describe what comes with an account: 'password, 2FA key'.
        """
        parts: list[str] = []
        if login.password:
            parts.append(say('password'))
        if login.two_factor:
            parts.append(say('message|2FA key'))
        if login.backup_codes:
            parts.append(say('backup codes'))

        return Formatter.join(parts)

    def _save(self):
        """
        Add the accounts of the preview.
        """
        rows: list[SiteLogin] = []
        for index, login in enumerate(self.logins):
            site_input: ui.input | None = self.site_input_by_index.get(index)
            if not site_input:
                rows.append(login)
                continue

            site_input.error = None
            if not site_input.value:
                continue

            try:
                site: str = self.book.parse_site(site_input.value)

            except LoginVaultError as error:
                site_input.error = say_finished(str(error))
                return

            rows.append(login.model_copy(update={'site': site}))
        try:
            changes: list[LoginChange] = self.book.compare(rows)
            self.book.take_table(rows)

        except VAULT_ERRORS as error:
            Toast.error(say_finished(Formatter.save_error(error)))
            return

        self.dialog.close()
        self.on_change()
        count_by_change: Counter[LoginChange] = Counter(changes)
        Toast.show(
            say(
                'Added {added_count}, changed {changed_count}.',
                added_count=count_by_change[LoginChange.NEW],
                changed_count=count_by_change[LoginChange.CHANGED],
            ),
        )

    def _add_row(self, index: int, login: SiteLogin, change: LoginChange):
        """
        Add an account of the preview, a key without a site gets a field for it.
        """
        with ui.element('div').classes('import-line'):
            if login.site:
                ui.label(login.site).classes('cut')
            else:
                name: str = login.two_factor.site or login.login
                site_input: ui.input = ui.input(
                    placeholder=say('Site of {name}', name=name) if name else 'shop.example',
                )
                site_input.without_auto_validation()
                site_input.props('outlined dense autocomplete=off').classes('w-full')
                site_input.props['aria-label'] = say('Site of {name}', name=name)
                self.site_input_by_index[index] = site_input
            ui.label(login.login).classes('cut')
            ui.label(self._describe(login)).classes('hint cut')
            ui.label(say(CHANGE_TITLES[change])).classes(
                'hint ok' if change is LoginChange.NEW else 'hint',
            )

    def _show_preview(self, problems: list[ParsedLogin]):
        """
        Show what the import changes before it does.
        """
        try:
            changes: list[LoginChange] = self.book.compare(self.logins)

        except VAULT_ERRORS as error:
            Toast.error(say_finished(Formatter.save_error(error)))
            return

        self.site_input_by_index = {}
        self.card.clear()
        with self.card:
            ui.label(
                say('Import {count} logins', count=len(self.logins)),
            ).classes('dialog-title')
            if self.keys.part_count > 1:
                ui.label(
                    say(
                        IMPORT_PARTS_TEXT,
                        number=self.keys.part_index + 1,
                        count=self.keys.part_count,
                    ),
                )
            with ui.element('div').classes('import-lines'):
                rows = list(enumerate(zip(self.logins, changes, strict=True)))
                # A key without a site waits for the person, however long the list is.
                rows.sort(key=lambda row: bool(row[1][0].site))
                for index, (login, change) in rows[:self.preview_limit]:
                    self._add_row(index=index, login=login, change=change)
            if len(self.logins) > self.preview_limit:
                ui.label(
                    say('And {count} more', count=len(self.logins) - self.preview_limit),
                ).classes('hint')
            if self.keys.left_count:
                ui.label(say(IMPORT_LEFT_TEXT, count=self.keys.left_count)).classes('hint')
            for parsed in problems[:5]:
                reason: str = say_finished(parsed.problem)
                ui.label(
                    say('Line {number}: {reason}', number=parsed.number, reason=reason),
                ).classes('bad path')
            if len(problems) > 5:
                ui.label(
                    say('And {count} lines more do not fit.', count=len(problems) - 5),
                ).classes('bad')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Back'), on_click=self._show_question)
                if self.table.rows and not self.table.has_header:
                    Buttons.quiet(say('Change the columns…'), on_click=self._show_columns)
                button: ui.button = Buttons.primary(say('Import'), on_click=self._save)
                button.set_enabled(bool(self.logins))

    def _take_rows(self, parsed: list[ParsedLogin]):
        """
        Take the accounts of lines, one question gives a site to all that have none.
        """
        if any(row.login and not row.login.site for row in parsed):
            self._ask_site(parsed)
            return

        self.keys = TwoFactorBatch(keys=[])
        self.logins = [row.login for row in parsed if row.login]
        self._show_preview(problems=[row for row in parsed if not row.login])

    def _take_site(self, parsed: list[ParsedLogin], site_input: ui.input):
        """
        Give the typed site to the accounts without one.
        """
        site_input.error = None
        try:
            rows: list[ParsedLogin] = self.reader.add_site(
                parsed=parsed,
                address=site_input.value or '',
            )

        except LoginVaultError as error:
            site_input.error = say_finished(str(error))
            return

        self._take_rows(rows)

    def _ask_site(self, parsed: list[ParsedLogin]):
        """
        Ask which site the accounts are for.
        """
        self.card.clear()
        with self.card:
            ui.label(say('Which site are these logins for?')).classes('dialog-title')
            count: int = sum(
                bool(row.login and not row.login.site)
                for row in parsed
            )
            ui.label(say('{count} logins come without a site.', count=count)).classes('hint')
            site_input: ui.input = ui.input(placeholder='shop.example')
            site_input.without_auto_validation()
            site_input.props('outlined dense autofocus autocomplete=off').classes('w-full')
            PropertySheet.name_control(site_input, say('Site'))
            on_done: Callable[[], None] = partial(
                self._take_site,
                parsed=parsed,
                site_input=site_input,
            )
            site_input.on('keydown.enter', on_done)
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Back'), on_click=self._show_question)
                Buttons.primary(say('Continue'), on_click=on_done)

    def _take_columns(self, selects: list[ui.select]):
        """
        Read the table with the columns that the person has named.
        """
        columns: dict[LoginColumn, list[int]] = {}
        for index, select in enumerate(selects):
            if select.value:
                columns.setdefault(LoginColumn(select.value), []).append(index)
        self._take_rows(
            self.reader.parse_table(self.table._replace(columns=columns)),
        )

    def _show_columns(self):
        """
        Ask what is in each column of an unusual table.
        """
        titles: dict[str, str] = {'': say('Leave out')} | {
            column.value: say(title)
            for column, title in LOGIN_COLUMN_TITLES.items()
        }
        guessed: list[LoginColumn | None] = self.reader.guess_columns(self.table)
        selects: list[ui.select] = []
        self.card.clear()
        with self.card:
            ui.label(say('What is in these columns?')).classes('dialog-title')
            with ui.element('div').classes('import-columns'):
                for index, column in enumerate(guessed):
                    samples: list[str] = [
                        cells[index]
                        for _, cells in self.table.rows[:self.sample_count]
                        if index < len(cells) and cells[index]
                    ]
                    ui.label(', '.join(dict.fromkeys(samples))).classes('cut')
                    select: ui.select = ui.select(titles, value=column or '')
                    select.props('outlined dense options-dense')
                    PropertySheet.name_control(
                        select,
                        say('Column {number}', number=index + 1),
                    )
                    selects.append(select)
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Back'), on_click=self._show_question)
                Buttons.primary(
                    say('Continue'),
                    on_click=partial(self._take_columns, selects),
                )

    def _read_keys(self, links: list[str]):
        """
        Take the accounts of QR codes, each key is one.
        """
        batches: list[TwoFactorBatch] = [
            self.reader.maker.parse(link)
            for link in links
        ]
        self.keys = batches[-1]._replace(
            keys=[key for batch in batches for key in batch.keys],
            left_count=sum(batch.left_count for batch in batches),
        )
        self.logins = [
            SiteLogin(
                site=self.reader.maker.find_site(key.site),
                login=key.account,
                two_factor=key,
            )
            for key in self.keys.keys
        ]
        self._show_preview(problems=[])

    def _read_text(self, text: str):
        """
        Take the accounts of lines or of the links of QR codes.
        """
        lines: list[str] = [
            line.strip()
            for line in text.splitlines()
            if line.strip()
        ]
        is_links: bool = bool(lines) and all(
            line.casefold().startswith(('otpauth://', 'otpauth-migration://'))
            for line in lines
        )
        try:
            if is_links:
                self._read_keys(lines)
                return

        except TwoFactorError as error:
            self.text_input.error = say_finished(str(error))
            return

        self.table = self.reader.read_table(text)
        if not self.table.rows:
            self.text_input.error = say(IMPORT_NOTHING_ERROR)
            return

        if self.reader.is_clear(self.table):
            self._take_rows(self.reader.parse_table(self.table))
            return

        self._show_columns()

    async def _import_file(self, path: Path):
        """
        Take the logins of another computer with their password.
        """
        self.password_input.error = None
        try:
            taken: TakenLogins = await asyncio.to_thread(
                self.book.import_file,
                path=path,
                password=self.password_input.value or '',
            )

        except VAULT_ERRORS as error:
            self.password_input.error = say_finished(
                Formatter.save_error(error),
            )
            return

        self.dialog.close()
        self.on_change()
        Toast.show(
            say(
                'Added {added_count}, united {united_count} with those here.',
                added_count=taken.added_count,
                united_count=taken.united_count,
            ),
        )

    def _ask_password(self, path: Path):
        """
        Ask for the password of a file with logins.
        """
        self.card.clear()
        with self.card:
            ui.label(say('Import logins')).classes('dialog-title')
            with ui.element('div').classes('sheet'):
                self.password_input = TransferDialog.add_password(
                    title=say('Password'),
                    on_enter=partial(self._import_file, path),
                )
            self.password_input.props('autofocus')
            ui.label(say('It is the password that the export asked for.')).classes('hint')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Back'), on_click=self._show_question)
                Buttons.primary(say('Import'), on_click=partial(self._import_file, path))

    async def _take_file(self, event: UploadEventArguments):
        """
        Take a chosen or dropped file, its contents say what it is.
        """
        self.upload.reset()
        self.text_input.error = None
        content: bytes = await event.file.read()
        if SealedReader.has_settings(content):
            self.text_input.error = say(SETTINGS_FILE_TEXT)
            return

        if event.file.name.casefold().endswith(SEALED_FILE_SUFFIX):
            self.text_input.error = say(IMPORT_PROFILES_ERROR)
            return

        if (event.file.content_type or '').startswith('image/'):
            try:
                links: list[str] = await asyncio.to_thread(
                    self.qr_reader.list_links,
                    content,
                )
                self._read_keys(links or [self.qr_reader.read(content)])

            except (QrCodeError, TwoFactorError) as error:
                self.text_input.error = say_finished(str(error))
            return

        text: str | None = TextDecoder.decode(content)
        if text is None:
            self.text_input.error = say('This file is not a text: export a CSV file.')
            return

        if text.lstrip().startswith('{'):
            path: Path = self.folder / 'logins.json'
            try:
                self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
                path.write_bytes(content)
                self.book.vault.read_file(path)

            except VAULT_ERRORS as error:
                self.text_input.error = say_finished(
                    Formatter.save_error(error),
                )
                return

            self._ask_password(path)
            return

        self._read_text(text)

    def _show_question(self):
        """
        Show the field for lines and the choice of a file.
        """
        self.card.clear()
        with self.card:
            ui.label(say('Import logins')).classes('dialog-title')
            ui.label(say(IMPORT_LINES_TEXT))
            self.text_input = ui.textarea(
                placeholder=say(IMPORT_LINES_PLACEHOLDER),
            )
            self.text_input.without_auto_validation()
            self.text_input.props('outlined dense autofocus autocomplete=off spellcheck=false')
            self.text_input.classes('w-full import-text')
            PropertySheet.name_control(self.text_input, say('Lines with logins'))
            upload_id: str = str(self.upload.id)
            self.text_input.on(
                'paste',
                js_handler=PICTURE_PASTE_HANDLER.replace('UPLOAD_ID', upload_id),
            )
            ui.label(say(IMPORT_FILES_HINT)).classes('hint')
            with ui.element('div').classes('dialog-buttons'):
                Buttons.default(say('Choose a file…')).on(
                    'click',
                    js_handler=FILE_PICK_HANDLER.replace('UPLOAD_ID', upload_id),
                )
                ui.element('div').classes('space')
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)
                Buttons.primary(
                    say('Continue'),
                    on_click=lambda: self._read_text(self.text_input.value or ''),
                )

    def show(self):
        """
        Ask for the logins.
        """
        with ui.dialog() as self.dialog:
            self.card = ui.card().props('flat').classes('dialog wide')
            self.upload = ui.upload(
                max_file_size=LOGIN_FILE_SIZE_LIMIT,
                on_upload=self._take_file,
                on_rejected=lambda: Toast.error(say('The file is over 20 MB.')),
                auto_upload=True,
            ).classes('hidden')
        FileDrop.attach(
            dialog=self.dialog,
            upload=self.upload,
            on_folder=lambda: Toast.error(say('This is a folder: choose a file.')),
        )
        self._show_question()
        self.dialog.on('hide', self._finish)
        self.dialog.open()
