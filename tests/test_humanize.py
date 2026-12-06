import pytest

from antidetect.humanize import HumanizeOptions, _to_impl_params
from antidetect.library import LibraryLaunch


def test_true_turns_every_channel_on():
    """humanize=True: myuri ведёт мышь, клавиатуру и прокрутку, seed — профиля."""
    options = HumanizeOptions(setting=True, seed=2**32 + 5)
    assert options.channels == {'mouse': True, 'keyboard': True, 'scroll': True}
    assert options.seed == 5
    assert options.settings is None


def test_dict_picks_channels_seed_and_settings():
    """Словарь выключает каналы, задаёт свой seed и настройки myuri."""
    options = HumanizeOptions({'scroll': False, 'seed': 7, 'settings': {'typing': {'wpm': 70}}}, seed=1)
    assert options.channels == {'mouse': True, 'keyboard': True, 'scroll': False}
    assert options.seed == 7
    assert options.settings == {'typing': {'wpm': 70}}


@pytest.mark.parametrize('setting', [False, None])
def test_off_settings(setting):
    """False и None оставляют ввод Playwright."""
    assert not HumanizeOptions.is_enabled(setting)


def test_unknown_key_refused():
    """Опечатка в ключе даёт понятную ошибку до запуска."""
    with pytest.raises(ValueError, match='Unknown humanize keys: mose'):
        LibraryLaunch(humanize={'mose': False})


def test_public_arguments_become_impl_arguments():
    """Аргументы публичного метода переходят во внутренний метод patchright."""
    assert _to_impl_params({'click_count': 2, 'no_wait_after': True, 'timeout': None}) == {
        'clickCount': 2,
        'noWaitAfter': True,
    }
