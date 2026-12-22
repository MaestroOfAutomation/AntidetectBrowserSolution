import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from antidetect.constants import ROOT_PATH

pytestmark = pytest.mark.skipif(
    not (ROOT_PATH / 'run.bat').exists(),
    reason='the Docker image has no start scripts',
)

# Отвечает на проверку версии кодом выхода, 'python3 -m venv venv' делает окружение без Python.
FAKE_PYTHON = """\
#!/bin/sh
echo "{name} $1 $2" >> "{log_path}"
case "$1" in
    -c) exit {check_code} ;;
esac
if [ "$2" = venv ]; then
    mkdir -p venv/bin && : > venv/bin/activate
fi
"""


@pytest.mark.parametrize('offset', [108, 116])
def test_old_bat_reads_on_in_colons(offset: int):
    """cmd.exe дочитывает run.bat с байта, на котором остановился run.bat 1.x: там строка двоеточий, а не команда."""
    script = (ROOT_PATH / 'run.bat').read_bytes()
    assert script.isascii()
    for line_end in (b'\n', b'\r\n'):
        rest_of_line = script.replace(b'\r\n', b'\n').replace(b'\n', line_end)[offset:].split(b'\n')[0]
        assert set(rest_of_line.strip()) == {ord(':')}


@pytest.mark.skipif(sys.platform == 'win32', reason='run.sh is for Linux and macOS')
@pytest.mark.parametrize(
    ('outer_check_code', 'command'),
    [
        (1, 'python3.13'),
        (0, 'python3'),
    ],
)
def test_new_venv_gets_python_that_stays(tmp_path: Path, outer_check_code: int, command: str):
    """run.sh 1.x включил старое окружение: новое создаёт Python снаружи, а не тот, что удалят вместе со старым."""
    log_path = tmp_path / 'calls'
    shutil.copy(ROOT_PATH / 'run.sh', tmp_path)
    venv_path = tmp_path / 'venv'
    bin_path = tmp_path / 'bin'
    for folder, name, check_code in (
        (venv_path / 'bin', 'python3', 0),
        (bin_path, 'python3', outer_check_code),
        (bin_path, 'python3.13', 0),
        (bin_path, 'python', 0),
    ):
        folder.mkdir(parents=True, exist_ok=True)
        label = 'old python3' if folder != bin_path else name
        text = FAKE_PYTHON.format(name=label, log_path=log_path, check_code=check_code)
        (folder / name).write_text(text, encoding='utf-8')
        (folder / name).chmod(0o755)
    (venv_path / 'installed').touch()
    subprocess.run(
        ['bash', str(tmp_path / 'run.sh'), 'list'],
        env={
            'HOME': str(tmp_path),
            'NO_UPDATE': '1',
            'PATH': os.pathsep.join([str(venv_path / 'bin'), str(bin_path), '/usr/bin', '/bin']),
            'VIRTUAL_ENV': str(venv_path),
        },
        check=True,
        capture_output=True,
    )
    calls = log_path.read_text(encoding='utf-8').splitlines()
    assert f'{command} -m venv' in calls
    assert not any(call.startswith('old') for call in calls)
    assert calls[-1] == 'python main.py list'


@pytest.mark.skipif(sys.platform == 'win32', reason='install.sh is for Linux and macOS')
@pytest.mark.parametrize(
    ('system', 'sysctl', 'python'),
    [
        ('Darwin', 'echo 1', 'cpython-3.13-macos-aarch64-none'),
        # Мак с процессором Intel не знает ключа hw.optional.arm64.
        ('Darwin', 'exit 1', '3.13'),
        ('Linux', 'exit 1', '3.13'),
    ],
)
def test_installer_asks_for_native_python(tmp_path: Path, system: str, sysctl: str, python: str):
    """На '3.13' uv даёт и Python для Intel, что остался от старого Мака, и Google Chrome идёт через Rosetta."""
    log_path = tmp_path / 'calls'
    script_by_program = {
        'uname': f'echo {system}',
        'sysctl': sysctl,
        'uv': f'echo "$*" >> "{log_path}"',
        'antidetect': 'echo "chrome ready"',
    }
    for program, script in script_by_program.items():
        (tmp_path / program).write_text(f'#!/bin/sh\n{script}\n', encoding='utf-8')
        (tmp_path / program).chmod(0o755)
    subprocess.run(
        ['sh', str(ROOT_PATH / 'install.sh')],
        env={'PATH': os.pathsep.join([str(tmp_path), '/usr/bin', '/bin'])},
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    install_call = next(
        call
        for call in log_path.read_text(encoding='utf-8').splitlines()
        if call.startswith('tool install')
    )
    assert f' --python {python} ' in install_call
