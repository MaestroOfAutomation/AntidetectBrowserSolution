"""Место ключа от доступов: связка ключей системы, а где её нет, файл хозяина."""
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from antidetect.structures import ComputerSlot, KeyPlace
from antidetect.vault_keys import ComputerKeys, Dpapi, Keychain, KeyFile, SecretService
from tests.conftest import FakeKeychain

KEY = bytes(range(32))


class StubTool:
    """Программа системы, которая хранит секреты: помнит, что ей передали."""

    def __init__(self):
        self.kept = ''
        self.arguments: list[str] = []

    def run(self, command: list[str], **options: object) -> subprocess.CompletedProcess:
        """Запоминает секрет из stdin или отдаёт его."""
        self.arguments += command
        if options.get('input'):
            self.kept = str(options['input']).split()[-1]

        return subprocess.CompletedProcess(args=command, returncode=0, stdout=f'{self.kept}\n')


@pytest.mark.parametrize('holder', [Keychain(), SecretService()])
def test_key_is_not_in_arguments(monkeypatch: pytest.MonkeyPatch, holder: Keychain | SecretService):
    """Аргументы программы видны всем на компьютере, поэтому ключ идёт через stdin."""
    tool = StubTool()
    monkeypatch.setattr(subprocess, 'run', tool.run)
    assert holder.load(vault_id='one', sealed_key=holder.save(vault_id='one', key=KEY)) == KEY
    assert KEY.hex() not in ' '.join(tool.arguments)


@pytest.mark.skipif(sys.platform != 'win32', reason='DPAPI есть только в Windows')
def test_dpapi_opens_only_its_vault():
    """Windows открывает ключ тому же пользователю и только для того же хранилища."""
    sealed_key = Dpapi().save(vault_id='one', key=KEY)
    assert KEY.hex() not in sealed_key
    assert Dpapi().load(vault_id='one', sealed_key=sealed_key) == KEY
    with pytest.raises(OSError):
        Dpapi().load(vault_id='two', sealed_key=sealed_key)


def test_key_file_belongs_to_owner(tmp_path: Path):
    """Файл с ключом читает только хозяин, у каждого хранилища он свой, и новый прежнего не затирает."""
    key_file = KeyFile(tmp_path)
    key_file.save(vault_id='one', key=KEY)
    with pytest.raises(FileNotFoundError):
        key_file.load(vault_id='two', sealed_key='')
    key_file.save(vault_id='two', key=KEY[::-1])
    assert [key_file.load(vault_id=vault_id, sealed_key='') for vault_id in ('one', 'two')] == [KEY, KEY[::-1]]
    assert sorted(path.name for path in tmp_path.iterdir()) == ['one.key', 'two.key']
    if sys.platform != 'win32':
        assert {stat.S_IMODE(path.stat().st_mode) for path in tmp_path.iterdir()} == {0o600}


@pytest.mark.parametrize(('is_broken', 'can_use_file', 'place'), [
    (False, True, KeyPlace.KEYCHAIN), (True, True, KeyPlace.FILE), (True, False, None),
])
def test_safest_place_that_works(tmp_path: Path, keychain: FakeKeychain, is_broken: bool, can_use_file: bool, place: KeyPlace | None):
    """Связка ключей не отвечает: ключ в файле, а если файл нельзя, места нет, и об этом известно сразу."""
    keychain.is_broken = is_broken
    keys = ComputerKeys(tmp_path)
    slot = keys.save(vault_id='one', key=KEY, can_use_file=can_use_file)
    assert (slot.place if slot else None) is place
    if slot:
        assert keys.load(vault_id='one', slots=[slot]) == [KEY]


def test_keychain_that_lies_is_not_trusted(tmp_path: Path, keychain: FakeKeychain, monkeypatch: pytest.MonkeyPatch):
    """'security -i' кончается успехом и с закрытой связкой: ключ, который не отдали назад, считается не сохранённым."""
    monkeypatch.setattr(keychain, 'save', lambda **_: '')
    assert ComputerKeys(tmp_path).save(vault_id='one', key=KEY, can_use_file=True).place is KeyPlace.FILE


def test_folder_from_other_computer_has_no_key(tmp_path: Path, keychain: FakeKeychain):
    """Запись о связке ключей другого компьютера ошибкой не считается, ключа здесь просто нет."""
    assert keychain.key_by_id == {}
    assert ComputerKeys(tmp_path).load(vault_id='one', slots=[ComputerSlot(place=KeyPlace.KEYCHAIN)]) == []
