from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from antidetect.constants import TEMPLATE_PROFILE_FIELDS, TEMPLATES_FILE
from antidetect.extensions import ExtensionCatalog
from antidetect.store import Store
from antidetect.structures import Profile, ProfileTemplate


class ProfileTemplates:
    """
    Named settings that new profiles take, in templates.json of the data folder.
    """

    def __init__(self, store: Store):
        self.store: Store = store
        self.path: Path = store.data_path / TEMPLATES_FILE
        self.adapter: TypeAdapter[list[ProfileTemplate]] = TypeAdapter(
            list[ProfileTemplate],
        )

    def list_templates(self) -> list[ProfileTemplate]:
        """
        Return the templates by name, a file that does not parse is set aside.
        """
        try:
            templates: list[ProfileTemplate] = self.adapter.validate_json(
                self.path.read_bytes(),
            )

        except FileNotFoundError:
            return []

        except ValidationError:
            self.store.set_aside(self.path)
            return []

        return sorted(templates, key=lambda template: template.name.casefold())

    def find_template(self, name: str) -> ProfileTemplate | None:
        """
        Return the template with this name in any case, None without one.
        """
        wanted: str = name.strip().casefold()
        for template in self.list_templates():
            if template.name.casefold() == wanted:
                return template

        return None

    @staticmethod
    def generate_template(name: str, profile: Profile) -> ProfileTemplate:
        """
        Generate a template with the settings of a profile.
        """
        return ProfileTemplate.model_validate(
            profile.model_dump(include=TEMPLATE_PROFILE_FIELDS) | {'name': name},
        )

    def _replace(self, name: str, template: ProfileTemplate | None):
        """
        Save the templates with another one in place of this name, None deletes it.
        """
        with self.store.lock_templates():
            templates: list[ProfileTemplate] = [
                other
                for other in self.list_templates()
                if other.name.casefold() != name.casefold()
            ]
            if template:
                templates.append(template)
            self.store.write_atomic(
                path=self.path,
                text=self.adapter.dump_json(templates, indent=2).decode(),
            )

    def save(self, template: ProfileTemplate):
        """
        Save a template, one with the same name goes.
        """
        self._replace(name=template.name, template=template)

    def delete(self, name: str):
        """
        Delete a template, the profiles made from it stay as they are.
        """
        self._replace(name=name, template=None)

    def generate_settings(self, template: ProfileTemplate) -> dict[str, object]:
        """
        Generate the profile fields of a template without the extensions that are deleted.
        """
        settings: dict[str, object] = template.model_dump(
            include=TEMPLATE_PROFILE_FIELDS,
        )
        if template.extensions and template.extension_names is not None:
            known_names: set[str] = {
                path.name
                for path in self.store.list_extension_folders()
            }
            settings |= ExtensionCatalog.generate_changes([
                name
                for name in template.extension_names
                if name in known_names
            ])

        return settings

    def generate_profile(self, template: ProfileTemplate, name: str) -> Profile:
        """
        Generate a new profile with the settings of a template, the store draws its device.
        """
        return Profile.model_validate(
            self.generate_settings(template) | {'name': name},
        )
