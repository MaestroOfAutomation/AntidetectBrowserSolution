import json
from typing import ClassVar

from pydantic import JsonValue

from antidetect.constants import (
    AXES_TABLE,
    FONTS_SALT,
    HIDDEN_WEBGL_EXTENSIONS_OF_WINDOWS,
    OFFICE_FONTS_PERCENT,
    THAI_FONTS_PERCENT,
    WEBGL_PARAMETERS_OF_WINDOWS,
    WINDOWS_IDENTITY_PATH,
)
from antidetect.device import DeviceCatalog
from antidetect.structures import Profile, WindowsVoices


class WindowsIdentity:
    """
    Fonts, voices, device names and WebGL limits of Chrome on Windows for the identity file of abs.
    """
    tables: ClassVar[dict[str, JsonValue]] = json.loads(
        WINDOWS_IDENTITY_PATH.read_text(encoding='utf-8'),
    )

    def __init__(self):
        self.voices: list[WindowsVoices] = [
            WindowsVoices(*record)
            for record in self.tables['voices']
        ]

    def _find_voices(self, language: str) -> WindowsVoices | None:
        """
        Find the voices of a language: its own, else those of another country, de-AT -> de-DE.
        """
        for voices in self.voices:
            if voices.lang.lower() == language.lower():
                return voices

        prefix: str = language.split('-', maxsplit=1)[0].lower()
        for voices in self.voices:
            if voices.lang.split('-')[0] == prefix:
                return voices

        return None

    def generate_voices(self, language: str) -> list[JsonValue]:
        """
        Generate the voices of Windows with a display language, the default one first.
        """
        english: WindowsVoices = self.voices[0]
        display: WindowsVoices = self._find_voices(language) or english
        groups: list[WindowsVoices] = [english]
        if display is not english:
            groups = sorted([english, display])

        voices: list[JsonValue] = [
            {
                'name': f'Microsoft {name} - {group.language}',
                'lang': group.lang,
                'default': group is display and name == group.names[0],
            }
            for group in groups
            for name in group.names
        ]
        # Chrome on Windows sorts the voices by language, then the default one changes places with
        # the first one: Irina, Mark, Zira, David, Pavel.
        default_index: int = [voice['default'] for voice in voices].index(True)
        voices[0], voices[default_index] = voices[default_index], voices[0]

        return voices

    def _find_audio_names(self, language: str) -> dict[str, str]:
        """
        Find the words of a display language of Windows for sound devices, empty for an unknown one.
        """
        names_by_language: dict[str, dict[str, str]] = self.tables['audio_names']
        tag: str = language.lower()
        prefix: str = tag.split('-', maxsplit=1)[0]

        return names_by_language.get(tag) or names_by_language.get(prefix, {})

    def _translate_audio_name(self, name: str, language: str) -> str:
        """
        Translate the name of a sound device: 'Speakers (Realtek(R) Audio)' -> 'Lautsprecher
        (Realtek(R) Audio)'.
        """
        name_by_english: dict[str, str] = self._find_audio_names(language)
        if not name_by_english:
            return name

        endpoint, adapter = name.removesuffix(')').split(' (', maxsplit=1)
        # Workaround: the table has no translation of 'Speakers/Headphones', it becomes 'Speakers'.
        endpoint = name_by_english[endpoint.split('/', maxsplit=1)[0]]
        adapter = name_by_english.get(adapter, adapter)
        # Korean Windows writes no space: '스피커(Realtek(R) Audio)'.
        if language.lower().startswith('ko'):
            return f'{endpoint}({adapter})'

        return f'{endpoint} ({adapter})'

    def translate_media_names(
        self,
        media_names: dict[str, JsonValue],
        language: str,
    ) -> dict[str, JsonValue]:
        """
        Translate the names of the microphone and speakers, a camera brings its own name.
        """
        translated_names: dict[str, JsonValue] = dict(media_names)
        for kind in ('audioinput', 'audiooutput'):
            translated_names[kind] = [
                self._translate_audio_name(name=name, language=language)
                for name in media_names[kind]
            ]

        return translated_names

    def generate_fonts(
        self,
        profile: Profile,
        version: str | None,
    ) -> dict[str, JsonValue]:
        """
        Generate the font families of Windows, those of Microsoft Office on a share of the PCs.
        """
        aliases: dict[str, JsonValue] = dict(self.tables['font_aliases'])
        # Windows 10 is '10.0.0', Windows 11 starts at '13.0.0'.
        if version != '10.0.0':
            aliases |= self.tables['font_windows_11_aliases']
        # Windows 11 24H2 is '19.0.0', an update of January 2025 brought SimSun-ExtG to it.
        if version == '19.0.0':
            aliases |= self.tables['font_windows_11_24h2_aliases']
        if profile.device_table >= AXES_TABLE:
            point: int = DeviceCatalog.draw_percent(
                seed=profile.seed,
                salt=FONTS_SALT,
            )
            if point < OFFICE_FONTS_PERCENT:
                aliases |= self.tables['font_office_aliases']
            if point < THAI_FONTS_PERCENT:
                aliases |= self.tables['font_thai_aliases']

        return {'fonts': self.tables['font_families'], 'font_aliases': aliases}

    @staticmethod
    def generate_webgl() -> dict[str, JsonValue]:
        """
        Generate the WebGL limits and the extensions that ANGLE on D3D11 does not have.
        """
        return {
            'webgl_parameters': WEBGL_PARAMETERS_OF_WINDOWS,
            'webgl_extensions': [f'-{name}' for name in HIDDEN_WEBGL_EXTENSIONS_OF_WINDOWS],
        }
