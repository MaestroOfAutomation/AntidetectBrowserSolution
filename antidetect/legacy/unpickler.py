import pickle

from antidetect.constants import LEGACY_MODULE_PREFIXES, LEGACY_SAFE_GLOBALS


class LegacyObject:
    """
    Stand-in for a class of the 1.x pickle that keeps only its fields.
    """

    def __init__(self, *args: object):
        self.args: tuple[object, ...] = args

    def __setstate__(self, state: dict | tuple):
        # Dataclasses with __slots__ pickle as (None, {'field': value}).
        if isinstance(state, tuple):
            state = next((part for part in state if isinstance(part, dict)), {})
        self.__dict__.update(state)


class LegacyUnpickler(pickle.Unpickler):
    """
    Reader of the 1.x profiles.pkl without browserforge and profile_manager installed.
    """

    def find_class(self, module: str, name: str) -> type:
        """
        Return LegacyObject for 1.x classes and refuse globals outside the safe list.
        """
        if module.startswith(LEGACY_MODULE_PREFIXES):
            return LegacyObject

        if (module, name) in LEGACY_SAFE_GLOBALS:
            return super().find_class(module, name)

        raise pickle.UnpicklingError(
            f'Refusing to load {module}.{name} from profiles.pkl',
        )
