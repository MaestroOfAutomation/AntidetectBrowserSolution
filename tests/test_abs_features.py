"""Что умеет установленная ABS, она говорит сама."""
import subprocess
from pathlib import Path

import pytest

from antidetect.abs_features import AbsFeatures
from antidetect.browser import ChromeSetup
from antidetect.structures import Settings


@pytest.mark.parametrize(('version', 'answer', 'names'), [
    ('160.0.8195.85', '{"version": "160.0.8195.85", "features": ["passkey_store"]}', {'passkey_store'}),
    ('160.0.8195.85', '{"version": "160.0.8195.85", "devices": []}', set()),
    ('160.0.8195.85', 'Chromium 160.0.8195.85', set()),
    ('160.0.8195.85', '', set()),
    ('159.0.8154.113', None, set()),
    ('', None, set()),
])
def test_features_of_abs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: str, answer: str | None, names: set[str]):
    """Старую ABS не спрашиваем: на Windows она открыла бы окно, а сборка без списка ничего не умеет."""
    abs_path = tmp_path / 'abs'
    abs_path.write_text('', encoding='utf-8')
    commands: list[list[str]] = []

    def run(command: list[str], **_: object) -> subprocess.CompletedProcess:
        """Ответ ABS."""
        commands.append(command)

        return subprocess.CompletedProcess(args=command, returncode=0, stdout=answer)

    monkeypatch.setattr(subprocess, 'run', run)
    monkeypatch.setattr(ChromeSetup, 'find_browser_version', lambda *_: version)
    monkeypatch.setattr(ChromeSetup, 'find_abs_path', lambda _: str(abs_path))
    features = AbsFeatures(Settings())
    assert [features.list_names() for _ in range(2)] == [names, names]
    assert len(commands) == (0 if answer is None else 1 if answer.startswith('{') else 2)
