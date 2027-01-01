import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta
from functools import partial
from math import ceil

from nicegui import ui
from nicegui.events import GenericEventArguments

from antidetect.constants import TRASH_DAYS
from antidetect.gui.constants import (
    DELETE_ONE_TEXT,
    DELETE_TEXT,
    LOGIN_ROW_PREFIX,
    REFRESH_INTERVAL_S,
    TRASH_COLUMNS,
    TRASH_EMPTY_TEXT,
    TRASH_TEXT,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.login_texts import (
    CLOSED_COPIES_TEXT,
    ERASE_ALL_TEXT,
    ERASE_LOGIN_TEXT,
    ERASE_PASSKEY_TEXT,
)
from antidetect.gui.slots import TRASH_ACTIONS_SLOT
from antidetect.gui.state import GuiState
from antidetect.gui.table_columns import TableColumns
from antidetect.gui.widgets import Buttons, ConfirmDialog, Toast
from antidetect.login_vault import VAULT_ERRORS
from antidetect.logins import LoginNotFoundError
from antidetect.manager import ProfileManager, ProfileOpenElsewhereError
from antidetect.structures import DeletedLogin, RestoredProfile, utc_now
from antidetect.trash import DamagedProfileError, NotInTrashError


class TrashDialog:
    """
    Table of deleted profiles and logins with the buttons that bring them back or erase them.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.manager: ProfileManager = state.manager
        self.formatter: Formatter = Formatter()
        self.seen_version: int = -1
        self.table: ui.table | None = None
        self.hint: ui.label | None = None
        self.restore_button: ui.button | None = None
        self.empty_button: ui.button | None = None

    def _generate_row(
        self,
        trash_id: str,
        name: str,
        deleted_at: datetime,
        size_bytes: int | None = None,
    ) -> dict[str, object]:
        """
        Generate the row of something deleted.
        """
        expires_at: datetime = deleted_at + timedelta(days=TRASH_DAYS)
        time_left: timedelta = expires_at - utc_now()

        return {
            'trash_id': trash_id,
            'name': name,
            'deleted': self.formatter.ago(deleted_at),
            'deleted_at': deleted_at.timestamp(),
            'left': say('{count} days', count=max(1, ceil(time_left / timedelta(days=1)))),
            'size': '' if size_bytes is None else self.formatter.size(size_bytes),
            'restore_title': say('Restore'),
            'delete_title': say('Delete forever'),
        }

    @staticmethod
    def _generate_login_name(deleted: DeletedLogin) -> str:
        """
        Generate the name of a deleted login or passkey.
        """
        if deleted.is_passkey:
            return say('Passkey for {site}', site=Formatter.login_title(deleted.login))

        return Formatter.login_title(deleted.login)

    def _list_logins(self) -> list[DeletedLogin]:
        """
        Return the deleted logins, none while nobody can open them.
        """
        try:
            return self.manager.login_trash.list_deleted()

        except VAULT_ERRORS:
            return []

    def _list_rows(self) -> list[dict[str, object]]:
        """
        Return the rows of the deleted profiles and logins, the last one first.
        """
        rows: list[dict[str, object]] = [
            self._generate_row(
                trash_id=trashed.trash_id,
                name=trashed.name,
                deleted_at=trashed.deleted_at,
                size_bytes=trashed.size_bytes,
            )
            for trashed in self.manager.trash.list_profiles()
        ]
        rows += [
            self._generate_row(
                trash_id=f'{LOGIN_ROW_PREFIX}{deleted.deleted_id}',
                name=self._generate_login_name(deleted),
                deleted_at=deleted.deleted_at,
            )
            for deleted in self._list_logins()
        ]

        return sorted(rows, key=lambda row: row['deleted_at'], reverse=True)

    async def _show_rows(self):
        """
        Show what is deleted after each change of it.
        """
        if self.state.version == self.seen_version:
            return

        self.seen_version = self.state.version
        rows: list[dict[str, object]] = await asyncio.to_thread(
            self._list_rows,
        )
        self.table.update_rows(rows)
        self.table.set_visibility(bool(rows))
        self.empty_button.set_visibility(bool(rows))
        self.restore_button.set_visibility(len(rows) > 1)
        self.hint.set_text(
            say(TRASH_TEXT, days=TRASH_DAYS)
            if rows
            else say(TRASH_EMPTY_TEXT, days=TRASH_DAYS),
        )

    def _report_restored(self, restored_profiles: list[RestoredProfile]):
        """
        Say which profiles are back and what they could not keep.
        """
        if not restored_profiles:
            return

        is_single: bool = len(restored_profiles) == 1
        text: str = say('{count} profiles are back.', count=len(restored_profiles))
        if is_single:
            text = say('{name} is back.', name=restored_profiles[0].profile.name)
        changes: list[str] = [
            say_finished(change)
            if is_single
            else f'{restored.profile.name}: {say_finished(change)}'
            for restored in restored_profiles
            for change in restored.changes
        ]
        if not changes:
            Toast.show(text)
            return

        lines: list[str] = [text, *changes[:5]]
        if len(changes) > 5:
            lines.append(say('and {count} more', count=len(changes) - 5))
        Toast.show_until_closed('\n'.join(lines))

    @staticmethod
    def _split_ids(trash_ids: list[str]) -> tuple[list[str], list[str]]:
        """
        Split the ids of rows into those of profiles and those of logins.
        """
        login_ids: list[str] = [
            trash_id.removeprefix(LOGIN_ROW_PREFIX)
            for trash_id in trash_ids
            if trash_id.startswith(LOGIN_ROW_PREFIX)
        ]
        profile_ids: list[str] = [
            trash_id
            for trash_id in trash_ids
            if not trash_id.startswith(LOGIN_ROW_PREFIX)
        ]

        return profile_ids, login_ids

    async def _restore_logins(self, deleted_ids: list[str]):
        """
        Bring deleted logins back.
        """
        names: list[str] = []
        for deleted_id in deleted_ids:
            try:
                deleted: DeletedLogin = await asyncio.to_thread(
                    self.manager.login_trash.restore,
                    deleted_id,
                )

            except LoginNotFoundError:
                continue

            except VAULT_ERRORS as error:
                Toast.error(say_finished(self.formatter.save_error(error)))
                break

            names.append(self._generate_login_name(deleted))
        if len(names) == 1:
            Toast.show(say('{name} is back.', name=names[0]))
        elif names:
            Toast.show(say('{count} logins are back.', count=len(names)))

    async def restore(self, trash_ids: list[str]):
        """
        Bring deleted profiles and logins back.
        """
        profile_ids, login_ids = self._split_ids(trash_ids)
        await self._restore_logins(login_ids)
        restored_profiles: list[RestoredProfile] = []
        for trash_id in profile_ids:
            try:
                restored_profiles.append(
                    await self.manager.restore_profile(trash_id),
                )

            except NotInTrashError:
                continue

            except (DamagedProfileError, ProfileOpenElsewhereError) as error:
                Toast.error(say_finished(str(error)))
                continue

            except OSError as error:
                Toast.error(say_finished(self.formatter.save_error(error)))
                continue

        self.state.mark_changed()
        self._report_restored(restored_profiles)

    async def _restore_all(self):
        """
        Bring everything back.
        """
        self.restore_button.disable()
        self.table.props('loading')
        try:
            await self.restore([row['trash_id'] for row in self.table.rows])

        finally:
            self.table.props(remove='loading')
            self.restore_button.enable()

    async def _delete(self, delete: Callable[[], object]):
        """
        Delete something in the trash for good.
        """
        self.table.props('loading')
        try:
            await asyncio.to_thread(delete)

        except NotInTrashError:
            pass

        except VAULT_ERRORS as error:
            Toast.error(say_finished(self.formatter.save_error(error)))

        finally:
            self.table.props(remove='loading')
            self.state.mark_changed()

    async def _erase_logins(self, deleted_ids: list[str]):
        """
        Delete logins for good and say when old copies can still have them.
        """
        try:
            closed_count: int = await asyncio.to_thread(
                self.manager.login_trash.erase,
                deleted_ids,
            )

        except VAULT_ERRORS as error:
            Toast.error(say_finished(self.formatter.save_error(error)))
            return

        finally:
            self.state.mark_changed()

        if closed_count:
            Toast.show_until_closed(say(CLOSED_COPIES_TEXT, count=closed_count))

    async def _empty(self):
        """
        Delete everything in the trash for good.
        """
        _, login_ids = self._split_ids([row['trash_id'] for row in self.table.rows])
        if login_ids:
            await self._erase_logins(login_ids)
        await self._delete(self.manager.trash.delete_all)

    def _confirm_delete(self, trash_id: str, name: str):
        """
        Ask before a profile or a login is deleted for good.
        """
        _, login_ids = self._split_ids([trash_id])
        text: str = say(DELETE_ONE_TEXT)
        on_confirm: Callable[[], object] = partial(
            self._delete,
            partial(self.manager.trash.delete, trash_id),
        )
        if login_ids:
            is_passkey: bool = any(
                deleted.is_passkey
                for deleted in self._list_logins()
                if deleted.deleted_id in login_ids
            )
            text = (
                say(ERASE_PASSKEY_TEXT)
                if is_passkey
                else say(ERASE_LOGIN_TEXT)
            )
            on_confirm = partial(self._erase_logins, login_ids)
        ConfirmDialog.show(
            title=say('Delete {name} forever?', name=name),
            text=text,
            button_title=say('Delete forever'),
            on_confirm=on_confirm,
        )

    def _confirm_empty(self):
        """
        Ask before everything in the trash is deleted for good.
        """
        _, login_ids = self._split_ids([row['trash_id'] for row in self.table.rows])
        ConfirmDialog.show(
            title=(
                say('Empty the trash?')
                if login_ids
                else say('Delete {count} profiles forever?', count=len(self.table.rows))
            ),
            text=say(ERASE_ALL_TEXT) if login_ids else say(DELETE_TEXT),
            button_title=say('Delete forever'),
            on_confirm=self._empty,
        )

    def _add_table(self):
        """
        Add the table of what is deleted.
        """
        self.table = ui.table(
            columns=[
                {**column, 'label': say(column['label'])}
                for column in TRASH_COLUMNS
            ],
            rows=[],
            row_key='trash_id',
            pagination={'rowsPerPage': 0},
        )
        self.table.props('flat hide-bottom').classes('events')
        self.table.add_slot('body-cell-actions', TRASH_ACTIONS_SLOT)
        self.table.on('restore', self._handle_restore)
        self.table.on('delete', self._handle_delete)
        TableColumns('trash').attach(self.table)

    async def _handle_restore(self, event: GenericEventArguments):
        """
        Bring what a row shows back.
        """
        await self.restore([event.args['trash_id']])

    def _handle_delete(self, event: GenericEventArguments):
        """
        Ask about what a row shows.
        """
        self._confirm_delete(
            trash_id=event.args['trash_id'],
            name=event.args['name'],
        )

    def show(self):
        """
        Show what is deleted.
        """
        self.seen_version = -1
        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog trash'):
            ui.label(say('Trash')).classes('dialog-title')
            self.hint = ui.label()
            self._add_table()
            with ui.element('div').classes('dialog-buttons'):
                self.restore_button = Buttons.default(
                    say('Restore all'),
                    on_click=self._restore_all,
                )
                self.empty_button = Buttons.quiet(
                    say('Empty trash…'),
                    on_click=self._confirm_empty,
                )
                ui.element('div').classes('space')
                Buttons.primary(say('Close'), on_click=dialog.close)
            ui.timer(REFRESH_INTERVAL_S, self._show_rows)
        dialog.on('hide', dialog.delete)
        dialog.open()
