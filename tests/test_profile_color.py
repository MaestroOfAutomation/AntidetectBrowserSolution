"""Цвет профиля: какой достаётся новому и какой видят у прежнего."""
import json
from pathlib import Path

import pytest

from antidetect.constants import PROFILE_COLORS
from antidetect.profile_color import ProfileColors
from antidetect.store import Store
from antidetect.structures import Profile


def test_new_profiles_differ(store: Store):
    """Первые профили все разного цвета, следующий круг берёт цвета снова по одному."""
    colors = [store.save_profile(Profile(name=f'Shop {index}')).color for index in range(12)]
    assert colors == [*PROFILE_COLORS, *list(PROFILE_COLORS)[:2]]


@pytest.mark.parametrize('color', ['none', 'red'])
def test_chosen_color_stays(store: Store, color: str):
    """Выбранный цвет и «без цвета» сохраняются как есть."""
    profile = store.save_profile(Profile(name='Shop', color=color))
    assert store.get_profile(profile.profile_id).color == color
    assert ProfileColors().determine_hex(profile) == PROFILE_COLORS.get(color, '')


def test_old_profile_has_steady_color(store: Store, tmp_path: Path):
    """У профиля прежней версии поля нет: цвет всегда один и тот же, и его файл никто не переписывает."""
    profile = store.save_profile(Profile(name='Shop'))
    profile_file = tmp_path / 'profiles' / profile.profile_id / 'profile.json'
    record = json.loads(profile_file.read_text(encoding='utf-8'))
    del record['color']
    profile_file.write_text(json.dumps(record), encoding='utf-8')
    old_text = profile_file.read_text(encoding='utf-8')
    names: list[str] = []
    for _ in range(2):
        store.load()
        names.append(ProfileColors().determine_name(store.get_profile(profile.profile_id)))
    assert store.get_profile(profile.profile_id).color is None
    assert names[0] == names[1]
    assert names[0] in PROFILE_COLORS
    assert profile_file.read_text(encoding='utf-8') == old_text


def test_unknown_color_is_replaced():
    """Цвет, которого эта версия не знает, не ломает окно."""
    assert ProfileColors().determine_name(Profile(name='Shop', color='#123456')) in PROFILE_COLORS
