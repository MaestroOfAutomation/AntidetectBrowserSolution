import dataclasses
import json

from pydantic import JsonValue

from antidetect.browser import ChromeSetup, FingerprintConfigError
from antidetect.gui.constants import (
    DEVICE_PROBLEM_FIELDS,
    FORM_FIELDS_BY_PROFILE_FIELD,
)
from antidetect.gui.device import DeviceFields
from antidetect.gui.language import say, say_finished
from antidetect.gui.structures import FormValues, ProfileForm
from antidetect.store import Store
from antidetect.structures import BrowserKind, Profile


class ProfileFormMapper:
    """
    Conversion between a profile and the form of its editor.
    """

    def __init__(self, store: Store, form: ProfileForm):
        self.store: Store = store
        self.form: ProfileForm = form
        self.device_fields: DeviceFields = DeviceFields(form)
        self.profile_id: str = ''

    @staticmethod
    def generate_config_text(fingerprint_config: dict[str, JsonValue]) -> str:
        """
        Generate the JSON of identity keys, empty without any.
        """
        if not fingerprint_config:
            return ''

        return json.dumps(fingerprint_config, indent=2)

    @staticmethod
    def parse_config_text(text: str) -> dict[str, JsonValue]:
        """
        Parse the identity keys of the form: '{"fonts": "all"}' -> {'fonts': 'all'}.
        """
        if not text.strip():
            return {}

        try:
            config: JsonValue = json.loads(text)

        except json.JSONDecodeError as error:
            raise FingerprintConfigError(
                f'This is not JSON: line {error.lineno}, column {error.colno}.',
            ) from error

        if not isinstance(config, dict):
            raise FingerprintConfigError('Write the keys as an object: {"fonts": "all"}.')

        return ChromeSetup.parse_fingerprint_config(config)

    def generate_form(self, profile: Profile) -> ProfileForm:
        """
        Generate the form of a profile.
        """
        form: ProfileForm = ProfileForm(
            name=profile.name,
            browser=profile.browser,
            proxy_id=profile.proxy_id or '',
            tags=list(profile.tags),
            notes=profile.notes,
            color=profile.color,
            start_urls='\n'.join(profile.start_urls),
            timezone=profile.timezone,
            language=profile.language,
            geolocation=profile.geolocation,
            webrtc=profile.webrtc,
            allows_own_ip=profile.allows_own_ip,
            sticky_session=profile.sticky_session,
            replaces_session=profile.replaces_session,
            seed=profile.seed,
            device_table=profile.device_table,
            fingerprint_platform=profile.fingerprint_platform or '',
            custom_window=bool(profile.window_width and profile.window_height),
            window_width=profile.window_width or 1440,
            window_height=profile.window_height or 900,
            extensions=profile.extensions,
            extension_names=profile.extension_names,
            extensions_left_out=profile.extensions_left_out,
            cdp=profile.cdp,
            lean=profile.lean,
        )
        other_keys: dict[str, JsonValue] = DeviceFields(form).load(profile)
        form.fingerprint_config = self.generate_config_text(other_keys)

        return form

    def load(self, profile: Profile, names: set[str] | None = None):
        """
        Put fields of a profile into the form, all of them without names.
        """
        profile_form: ProfileForm = self.generate_form(profile)
        form_names: set[str] = set()
        if names is None:
            form_names.update(
                form_field.name
                for form_field in dataclasses.fields(ProfileForm)
            )
        for name in names or ():
            form_names.update(FORM_FIELDS_BY_PROFILE_FIELD.get(name, (name,)))
        for form_name in form_names:
            setattr(self.form, form_name, getattr(profile_form, form_name))
        if 'device' in form_names:
            self.device_fields.show_loaded()

    @staticmethod
    def get_kept_value(profile: Profile, name: str) -> object:
        """
        Return a field of a profile as its form reads it back.
        """
        if name == 'device':
            return DeviceFields.determine_kept_device(profile)

        return getattr(profile, name)

    def find_name_problem(self) -> str:
        """
        Return why the name of the form cannot be saved.
        """
        name: str = self.form.name.strip()
        if not name:
            return say('Give the profile a name.')

        namesake: Profile | None = self.store.find_profile(name)
        if namesake and namesake.profile_id != self.profile_id:
            return say('This name is taken.')

        return ''

    def find_config_problem(self) -> str:
        """
        Return why the fingerprint keys of the form cannot be saved.
        """
        try:
            self.parse_config_text(self.form.fingerprint_config)

        except FingerprintConfigError as error:
            return say_finished(str(error))

        return ''

    def find_seed_problem(self) -> str:
        """
        Return why the fingerprint number of the form cannot be saved.
        """
        if self.form.seed and 1 <= int(self.form.seed) <= 2 ** 32 - 1:
            return ''

        return say('Write a number from 1 to 4294967295.')

    def find_window_problem(self) -> str:
        """
        Return why the window size of the form cannot be saved.
        """
        if not self.form.custom_window:
            return ''

        sizes: list[float | None] = [
            self.form.window_width,
            self.form.window_height,
        ]
        if all(200 <= (size or 0) <= 10000 for size in sizes):
            return ''

        return say('Set a width and a height from 200 to 10000.')

    def _generate_identity(self, config_problem: str) -> dict[str, object]:
        """
        Generate the fields of the fingerprint from the form.
        """
        identity: dict[str, object] = {
            'device_table': self.form.device_table,
            'fingerprint_platform': self.form.fingerprint_platform or None,
            'device': self.device_fields.generate_device_name(),
        }
        if not config_problem:
            identity['fingerprint_config'] = self.device_fields.generate_config(
                self.parse_config_text(self.form.fingerprint_config),
            )

        return identity

    def read(self) -> FormValues:
        """
        Read the valid profile fields of the form and the reasons why the others are not.
        """
        form: ProfileForm = self.form
        problems: dict[str, str] = {}
        name_problem: str = self.find_name_problem()
        config_problem: str = self.find_config_problem()
        seed_problem: str = self.find_seed_problem()
        window_problem: str = self.find_window_problem()
        start_urls: list[str] = [
            line.strip()
            for line in form.start_urls.splitlines()
            if line.strip()
        ]
        values: dict[str, object] = {
            'browser': form.browser,
            'proxy_id': form.proxy_id or None,
            'tags': list(form.tags),
            'notes': form.notes.strip(),
            'color': form.color,
            'start_urls': start_urls,
            'timezone': form.timezone or None,
            'language': form.language or None,
            'geolocation': form.geolocation,
            'webrtc': form.webrtc,
            'allows_own_ip': form.allows_own_ip,
            'sticky_session': form.sticky_session,
            'replaces_session': form.replaces_session,
            'extensions': form.extensions,
            'extension_names': form.extension_names,
            'extensions_left_out': form.extensions_left_out,
            'cdp': form.cdp,
            'lean': form.lean,
            **self._generate_identity(config_problem),
        }
        if name_problem:
            problems['name'] = name_problem
        else:
            values['name'] = form.name.strip()
        if seed_problem:
            problems['seed'] = seed_problem
        else:
            values['seed'] = int(form.seed)
        if window_problem:
            problems['window'] = window_problem
        else:
            values['window_width'] = int(form.window_width) if form.custom_window else None
            values['window_height'] = int(form.window_height) if form.custom_window else None
        if config_problem:
            problems['fingerprint_config'] = config_problem
        problems.update(form.problem_by_field)
        # Only abs has the fields of the fingerprint: Chrome cannot fix a mistake in them.
        hidden_names: set[str] = set()
        if form.browser is not BrowserKind.ABS:
            hidden_names = {'seed', 'fingerprint_config', *DEVICE_PROBLEM_FIELDS}
        elif not self.device_fields.determine_platform():
            hidden_names.update(DEVICE_PROBLEM_FIELDS)
        shown_problems: dict[str, str] = {
            name: problem
            for name, problem in problems.items()
            if name not in hidden_names
        }

        return FormValues(values=values, problems=shown_problems)

    def generate_profile(self, base: Profile) -> Profile:
        """
        Generate the profile that the form describes, wrong fields as in the base profile.
        """
        return Profile.model_validate(base.model_dump() | self.read().values)
