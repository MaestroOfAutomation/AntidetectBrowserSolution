import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta
from functools import partial
from math import ceil

from nicegui import ui
from nicegui.events import GenericEventArguments

from antidetect.ai.structures import TrashedTask
from antidetect.constants import TRASH_DAYS
from antidetect.gui.constants import (
    DELETE_ONE_TEXT,
    DELETE_TEXT,
    ERASE_LIST_TEXT,
    ERASE_RUNS_TEXT,
    ERASE_TASK_TEXT,
    LIST_ROW_PREFIX,
    LOGIN_ROW_PREFIX,
    REFRESH_INTERVAL_S,
    TASK_ROW_PREFIX,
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
    Table of everything deleted with the buttons that bring it back or erase it.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state
        self.manager: ProfileManager = state.manager
        self.formatter: Formatter = Formatter()
        self.other_prefixes: tuple[str, ...] = (
            LOGIN_ROW_PREFIX,
            TASK_ROW_PREFIX,
            LIST_ROW_PREFIX,
        )
        self.seen_version: int = -1
        self.table: ui.table | None = None
        self.hint: ui.label | None = None
        self.restore_button: ui.button | None = None
        self.empty_button: ui.button | None = None

    def _generate_row(
        self,
        trash_id: str,
        kind: str,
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
            'kind': kind,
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

    @staticmethod
    def _generate_task_name(trashed: TrashedTask) -> str:
        """
        Generate the name of a deleted task or of deleted runs: '12 runs of Compare prices'.
        """
        name: str = ' '.join(trashed.name.split())
        if len(name) > 80:
            name = f'{name[:79].rstrip()}…'
        if trashed.has_task:
            return name

        return say('{count} runs of {name}', count=trashed.run_count, name=name)

    def _list_rows(self) -> list[dict[str, object]]:
        """
        Return the rows of everything deleted, the last one first.
        """
        rows: list[dict[str, object]] = [
            self._generate_row(
                trash_id=trashed.trash_id,
                kind=say('Profile'),
                name=trashed.name,
                deleted_at=trashed.deleted_at,
                size_bytes=trashed.size_bytes,
            )
            for trashed in self.manager.trash.list_profiles()
        ]
        rows += [
            self._generate_row(
                trash_id=f'{LOGIN_ROW_PREFIX}{deleted.deleted_id}',
                kind=say('Passkey') if deleted.is_passkey else say('Login'),
                name=self._generate_login_name(deleted),
                deleted_at=deleted.deleted_at,
            )
            for deleted in self._list_logins()
        ]
        rows += [
            self._generate_row(
                trash_id=f'{TASK_ROW_PREFIX}{trashed.trash_id}',
                kind=say('AI task') if trashed.has_task else say('Results'),
                name=self._generate_task_name(trashed),
                deleted_at=trashed.deleted_at,
                size_bytes=trashed.size_bytes,
            )
            for trashed in self.state.ai.trash.list_deleted()
        ]
        rows += [
            self._generate_row(
                trash_id=f'{LIST_ROW_PREFIX}{trashed.trash_id}',
                kind=say('List'),
                name=f'{trashed.name} · {say("{count} lines", count=trashed.line_count)}',
                deleted_at=trashed.deleted_at,
                size_bytes=trashed.size_bytes,
            )
            for trashed in self.state.ai.list_trash.list_deleted()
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
    def _pick_ids(trash_ids: list[str], prefix: str) -> list[str]:
        """
        Return the ids of the rows of one kind: 'login:4f1a' -> '4f1a'.
        """
        return [
            trash_id.removeprefix(prefix)
            for trash_id in trash_ids
            if trash_id.startswith(prefix)
        ]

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

    def _report_tasks(self, restored: list[TrashedTask]):
        """
        Say which tasks and runs are back and whether a task starts by itself again.
        """
        if len(restored) > 1:
            Toast.show(say('Tasks and runs are back.'))
        elif restored and not restored[0].has_task:
            Toast.show(say('The runs are back.'))
        elif restored:
            sentences: list[str] = [
                say('The task {name} is back.', name=self._generate_task_name(restored[0])),
            ]
            if self.state.ai.task_by_id[restored[0].task_id].plan.week_days:
                sentences.append(say('It starts by itself again.'))
            Toast.show(Formatter.sentences(sentences))

    async def _restore_tasks(self, trash_ids: list[str]):
        """
        Bring deleted tasks and runs back.
        """
        restored: list[TrashedTask] = []
        for trash_id in trash_ids:
            try:
                restored.append(await self.state.ai.restore_deleted(trash_id))

            except NotInTrashError:
                continue

            except OSError as error:
                Toast.error(self.formatter.save_error(error))
                continue

        self._report_tasks(restored)

    async def _restore_lists(self, trash_ids: list[str]):
        """
        Bring deleted lists back, one whose name is taken by now gets another one.
        """
        for trash_id in trash_ids:
            try:
                list_name: str = await asyncio.to_thread(
                    self.state.ai.list_trash.restore,
                    trash_id,
                )

            except NotInTrashError:
                continue

            except OSError as error:
                Toast.error(self.formatter.save_error(error))
                continue

            Toast.show(say('{name} is back.', name=list_name))

    async def restore(self, trash_ids: list[str]):
        """
        Bring something deleted back.
        """
        await self._restore_logins(
            self._pick_ids(trash_ids, prefix=LOGIN_ROW_PREFIX),
        )
        await self._restore_tasks(
            self._pick_ids(trash_ids, prefix=TASK_ROW_PREFIX),
        )
        await self._restore_lists(
            self._pick_ids(trash_ids, prefix=LIST_ROW_PREFIX),
        )
        profile_ids: list[str] = [
            trash_id
            for trash_id in trash_ids
            if not trash_id.startswith(self.other_prefixes)
        ]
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
        login_ids: list[str] = self._pick_ids(
            trash_ids=[row['trash_id'] for row in self.table.rows],
            prefix=LOGIN_ROW_PREFIX,
        )
        if login_ids:
            await self._erase_logins(login_ids)
        await self._delete(self.state.ai.trash.delete_all)
        await self._delete(self.state.ai.list_trash.delete_all)
        await self._delete(self.manager.trash.delete_all)

    def _confirm_delete(self, trash_id: str, name: str):
        """
        Ask before something is deleted for good.
        """
        login_ids: list[str] = self._pick_ids(
            trash_ids=[trash_id],
            prefix=LOGIN_ROW_PREFIX,
        )
        task_ids: list[str] = self._pick_ids(
            trash_ids=[trash_id],
            prefix=TASK_ROW_PREFIX,
        )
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
        elif task_ids:
            has_task: bool = any(
                trashed.has_task
                for trashed in self.state.ai.trash.list_deleted()
                if trashed.trash_id in task_ids
            )
            text = say(ERASE_TASK_TEXT) if has_task else say(ERASE_RUNS_TEXT)
            on_confirm = partial(
                self._delete,
                partial(self.state.ai.trash.remove, task_ids[0]),
            )
        elif trash_id.startswith(LIST_ROW_PREFIX):
            text = say(ERASE_LIST_TEXT)
            on_confirm = partial(
                self._delete,
                partial(
                    self.state.ai.list_trash.remove,
                    trash_id.removeprefix(LIST_ROW_PREFIX),
                ),
            )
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
        has_profiles_only: bool = not any(
            row['trash_id'].startswith(self.other_prefixes)
            for row in self.table.rows
        )
        ConfirmDialog.show(
            title=(
                say('Delete {count} profiles forever?', count=len(self.table.rows))
                if has_profiles_only
                else say('Empty the trash?')
            ),
            text=say(DELETE_TEXT) if has_profiles_only else say(ERASE_ALL_TEXT),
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
                Buttons.close(dialog.close)
            ui.timer(REFRESH_INTERVAL_S, self._show_rows)
        dialog.on('hide', dialog.delete)
        dialog.open()
