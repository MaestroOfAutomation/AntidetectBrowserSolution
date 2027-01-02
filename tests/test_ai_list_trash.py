"""Корзина списков: возврат, занятое имя, срок и удаление навсегда."""
from datetime import timedelta
from pathlib import Path

import pytest

from antidetect.ai.list_trash import ListTrash
from antidetect.ai.value_lists import ValueLists
from antidetect.store import Store
from antidetect.trash import NotInTrashError

LINES = ['ann@mail.example:Kq7-pass', 'bob@mail.example:Zt2-pass']


@pytest.fixture
def trash(store: Store) -> ListTrash:
    """Корзина рядом с одним списком."""
    lists = ValueLists(store.data_path / 'ai' / 'lists')
    lists.save('emails', LINES)

    return ListTrash(store=store, lists=lists)


def test_list_comes_back_whole(trash: ListTrash):
    """Удалённого списка нет среди других, а вернулся он с теми же строками."""
    trash_id = trash.put('emails')
    assert trash.lists.list_names() == []
    [trashed] = trash.list_deleted()
    assert (trashed.trash_id, trashed.name, trashed.line_count) == (trash_id, 'emails', 2)
    assert trash.restore(trash_id) == 'emails'
    assert (trash.lists.read('emails'), trash.list_deleted()) == (LINES, [])
    with pytest.raises(NotInTrashError):
        trash.restore(trash_id)


def test_new_list_of_same_name_stays(trash: ListTrash):
    """Список завели заново: прежний возвращается рядом, строки не смешиваются."""
    trash_id = trash.put('emails')
    trash.lists.save('emails', ['eve@mail.example'])
    assert trash.restore(trash_id) == 'emails 2'
    assert (trash.lists.read('emails'), trash.lists.read('emails 2')) == (['eve@mail.example'], LINES)


def test_letters_of_other_computer_survive(trash: ListTrash):
    """Файл, который программа не читает, уходит в корзину и возвращается байт в байт."""
    path = trash.lists.folder / 'mails.txt'
    path.write_bytes(b'\xff\xfe\xfd')
    trash.restore(trash.put('mails'))
    assert path.read_bytes() == b'\xff\xfe\xfd'


def test_busy_file_stays(trash: ListTrash, monkeypatch: pytest.MonkeyPatch):
    """Windows держит файл списка: он остаётся на месте, в корзине пусто."""
    def refuse(path: Path, target: Path):
        raise PermissionError('Access is denied')

    with monkeypatch.context() as patch:
        patch.setattr(Path, 'rename', refuse)
        with pytest.raises(PermissionError):
            trash.put('emails')
    assert (trash.lists.read('emails'), trash.list_deleted()) == (LINES, [])


def test_old_lists_go_for_good(trash: ListTrash):
    """Через тридцать дней списка нет и в корзине, свежий ещё ждёт."""
    trash.put('emails')
    trash.lists.save('cities', ['Oslo'])
    trash.put('cities')
    assert trash.clean() == 0
    trash.keep_time = timedelta()
    assert trash.clean() == 2
    assert list(trash.path.iterdir()) == []


def test_forever_leaves_nothing(trash: ListTrash):
    """«Empty trash» стирает и файлы: в них почта и пароли."""
    trash.put('emails')
    trash.delete_all()
    assert list(trash.path.iterdir()) == []
