import asyncio
from collections.abc import Callable
from datetime import timedelta
from functools import partial
from math import ceil

from nicegui import ui
from nicegui.events import GenericEventArguments

from antidetect.constants import TRASH_DAYS
from antidetect.gui.constants import (
    DELETE_ONE_TEXT,
    DELETE_TEXT,
    REFRESH_INTERVAL_S,
    TRASH_COLUMNS,
    TRASH_EMPTY_TEXT,
    TRASH_TEXT,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.slots import TRASH_ACTIONS_SLOT
from antidetect.gui.state import GuiState
from antidetect.gui.widgets import Buttons, ConfirmDialog, Toast
from antidetect.manager import ProfileManager, ProfileOpenElsewhereError
from antidetect.structures import RestoredProfile, TrashedProfile, utc_now
from antidetect.trash import DamagedProfileError, NotInTrashError


class TrashDialog:
    """
    Table of the deleted profiles with the buttons that bring them back or delete them for good.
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

    def _generate_row(self, trashed: TrashedProfile) -> dict[str, object]:
        """
        Generate the row of a deleted profile.
        """
        time_left: timedelta = trashed.expires_at - utc_now()
        size: str = ''
        if trashed.size_bytes is not None:
            size = self.formatter.size(trashed.size_bytes)

        return {
            'trash_id': trashed.trash_id,
            'name': trashed.name,
            'deleted': self.formatter.ago(trashed.deleted_at),
            'left': say('{count} days', count=max(1, ceil(time_left / timedelta(days=1)))),
            'size': size,
            'restore_title': say('Restore'),
            'delete_title': say('Delete forever'),
        }

    async def _show_rows(self):
        """
        Show the deleted profiles after each change of them.
        """
        if self.state.version == self.seen_version:
            return

        self.seen_version = self.state.version
        trashed_profiles: list[TrashedProfile] = await asyncio.to_thread(
            self.manager.trash.list_profiles,
        )
        self.table.update_rows(list(map(self._generate_row, trashed_profiles)))
        self.table.set_visibility(bool(trashed_profiles))
        self.empty_button.set_visibility(bool(trashed_profiles))
        self.restore_button.set_visibility(len(trashed_profiles) > 1)
        self.hint.set_text(
            say(TRASH_TEXT, days=TRASH_DAYS)
            if trashed_profiles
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

    async def restore(self, trash_ids: list[str]):
        """
        Bring deleted profiles back.
        """
        restored_profiles: list[RestoredProfile] = []
        for trash_id in trash_ids:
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
        Bring every deleted profile back.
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
        Delete profiles of the trash for good.
        """
        self.table.props('loading')
        try:
            await asyncio.to_thread(delete)

        except NotInTrashError:
            pass

        except OSError as error:
            Toast.error(say_finished(self.formatter.save_error(error)))

        finally:
            self.table.props(remove='loading')
            self.state.mark_changed()

    def _confirm_delete(self, trash_id: str, name: str):
        """
        Ask before a profile is deleted for good.
        """
        ConfirmDialog.show(
            title=say('Delete {name} forever?', name=name),
            text=say(DELETE_ONE_TEXT),
            button_title=say('Delete forever'),
            on_confirm=partial(
                self._delete,
                partial(self.manager.trash.delete, trash_id),
            ),
        )

    def _confirm_empty(self):
        """
        Ask before every profile of the trash is deleted for good.
        """
        ConfirmDialog.show(
            title=say('Delete {count} profiles forever?', count=len(self.table.rows)),
            text=say(DELETE_TEXT),
            button_title=say('Delete forever'),
            on_confirm=partial(self._delete, self.manager.trash.delete_all),
        )

    def _add_table(self):
        """
        Add the table of the deleted profiles.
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

    async def _handle_restore(self, event: GenericEventArguments):
        """
        Bring the profile of a row back.
        """
        await self.restore([event.args['trash_id']])

    def _handle_delete(self, event: GenericEventArguments):
        """
        Ask about the profile of a row.
        """
        self._confirm_delete(
            trash_id=event.args['trash_id'],
            name=event.args['name'],
        )

    def show(self):
        """
        Show the deleted profiles.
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
