import re
from datetime import datetime, time
from html import escape
from itertools import groupby
from operator import attrgetter, itemgetter
from urllib.parse import urljoin

from nicegui import ui

from antidetect import __version__
from antidetect.gui.changelog import Changelog
from antidetect.gui.constants import (
    CHANGELOG_INLINE_PATTERN,
    CHANGELOG_LOOK_BY_TITLE,
    CHANGELOG_PAGE_URL,
    CHANGELOG_SENTENCE_PATTERN,
    CHANGELOG_TITLE,
    RELEASES_URL,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import LANGUAGE, say, say_finished
from antidetect.gui.state import GuiState
from antidetect.gui.structures import ChangelogNote, ChangelogRelease
from antidetect.gui.widgets import Buttons


class ChangeWriter:
    """
    HTML of the changes of a version, a tag in their text stays text.
    """

    def __init__(self):
        self.main_count: int = 3
        self.headline_count: int = 5

    @staticmethod
    def _determine_url(address: str) -> str:
        """
        Return the https address of a link: 'docs/api.md' -> 'https://github.com/…/docs/api.md'.
        """
        try:
            url: str = urljoin(CHANGELOG_PAGE_URL, address)

        except ValueError:
            return ''

        return url if url.startswith('https://') else ''

    def _write_link(self, title_html: str, address: str) -> str:
        """
        Write a link that opens outside, one without https is text and a picture is a link.
        """
        url: str = escape(self._determine_url(address))
        if not url:
            return title_html

        # Trap: pywebview opens only a link with '_blank' in the browser of the user.
        attributes: str = f'title="{url}" target="_blank" rel="noopener noreferrer"'

        return f'<a href="{url}" {attributes}>{title_html or say("Picture")}</a>'

    def _write_part(self, part: re.Match[str], inner_html: str) -> str:
        """
        Write a piece of code, a bold or italic phrase or a link around what is inside.
        """
        if part['code']:
            return f'<code>{escape(part["code"].strip())}</code>'

        if part['bold']:
            return f'<strong>{inner_html}</strong>'

        if part['italic']:
            return f'<em>{inner_html}</em>'

        return self._write_link(title_html=inner_html, address=part['address'])

    def write_text(self, text: str) -> str:
        """
        Write a line of Markdown: 'Press **Check**' -> 'Press <strong>Check</strong>'.
        """
        pieces: list[str] = []
        end: int = 0
        for part in CHANGELOG_INLINE_PATTERN.finditer(text):
            inner_text: str = part['bold'] or part['italic'] or part['title'] or ''
            pieces.append(escape(text[end:part.start()]))
            pieces.append(self._write_part(
                part=part,
                inner_html=self.write_text(inner_text),
            ))
            end = part.end()
        pieces.append(escape(text[end:]))

        return ''.join(pieces)

    @staticmethod
    def _split_sentence(text: str) -> tuple[str, str]:
        """
        Split the first sentence off: 'A phrase. The rest.' -> ('A phrase.', ' The rest.').
        """
        for end_match in CHANGELOG_SENTENCE_PATTERN.finditer(text):
            sentence: str = text[:end_match.end()]
            is_whole: bool = not (sentence.count('**') % 2 or sentence.count('`') % 2)
            if is_whole:
                return sentence, text[end_match.end():]

        return text, ''

    @staticmethod
    def _find_headline(text: str) -> str:
        """
        Return the phrase that a change opens with in bold, '' for the name of a button there.
        """
        part: re.Match[str] | None = CHANGELOG_INLINE_PATTERN.match(text)
        phrase: str = (part['bold'] or '') if part else ''
        is_headline: bool = phrase.endswith('.') or phrase.count(' ') > 2

        return phrase if is_headline else ''

    def _shorten(self, text: str) -> str:
        """
        Shorten a change to its headline or first sentence, without the full stop.
        """
        phrase: str = self._find_headline(text) or self._split_sentence(text)[0]

        return phrase.removesuffix('.')

    def _write_change(self, text: str) -> str:
        """
        Write a change with its first sentence apart from the details.
        """
        sentence, details = self._split_sentence(text)

        return f'<li><span>{self.write_text(sentence)}</span>{self.write_text(details)}</li>'

    def _write_notes(self, notes: list[ChangelogNote]) -> str:
        """
        Write lists of the changes and the lines of text between them.
        """
        blocks: list[str] = []
        for is_change, group in groupby(notes, key=attrgetter('is_change')):
            if is_change:
                lines: str = ''.join(self._write_change(note.text) for note in group)
                blocks.append(f'<ul>{lines}</ul>')
            else:
                blocks += [f'<p>{self.write_text(note.text)}</p>' for note in group]

        return ''.join(blocks)

    @staticmethod
    def _write_section(title: str, notes_html: str) -> str:
        """
        Write notes beside the title of their section.
        """
        if not title:
            return notes_html

        look: str = CHANGELOG_LOOK_BY_TITLE.get(title, '')

        return (
            f'<div class="change-section"><h3 class="{look}">{escape(title)}</h3>'
            f'<div>{notes_html}</div></div>'
        )

    def write_all(self, release: ChangelogRelease) -> str:
        """
        Write every change of a version.
        """
        return ''.join(
            self._write_section(
                title=section.title,
                notes_html=self._write_notes(section.notes),
            )
            for section in release.sections
        )

    def _pick_main(self, release: ChangelogRelease) -> list[tuple[str, str]]:
        """
        Pick the changes with a headline, or the first ones, with the titles of their sections.
        """
        changes: list[tuple[str, str]] = [
            (section.title, note.text)
            for section in release.sections
            for note in section.notes
            if note.is_change
        ]
        main: list[tuple[str, str]] = [
            change
            for change in changes
            if self._find_headline(change[1])
        ][:self.headline_count]
        others: list[tuple[str, str]] = [
            change
            for change in changes
            if change not in main
        ]
        main += others[:max(0, self.main_count - len(main))]

        return sorted(main, key=changes.index)

    def write_main(self, release: ChangelogRelease) -> str:
        """
        Write the main changes of a version in a phrase each, below its introduction.
        """
        introduction: list[ChangelogNote] = [
            note
            for section in release.sections
            for note in section.notes
            if not (section.title or note.is_change)
        ]
        blocks: list[str] = [self._write_notes(introduction)]
        main: list[tuple[str, str]] = self._pick_main(release)
        for title, changes in groupby(main, key=itemgetter(0)):
            lines: str = ''.join(
                f'<li><span>{self.write_text(self._shorten(text))}</span></li>'
                for _, text in changes
            )
            blocks.append(self._write_section(
                title=title,
                notes_html=f'<ul>{lines}</ul>',
            ))

        return ''.join(blocks)


class ReleaseEntry:
    """
    Version with its main changes, a button shows all of them.
    """

    def __init__(self, release: ChangelogRelease, open_versions: set[str]):
        self.release: ChangelogRelease = release
        self.open_versions: set[str] = open_versions
        self.writer: ChangeWriter = ChangeWriter()
        self.is_short: bool = release.change_count <= self.writer.main_count
        self.section: ui.element | None = None
        self.text_box: ui.html | None = None
        self.button: ui.button | None = None

    def _show_changes(self):
        """
        Show every change of an open version, only the main ones of another.
        """
        is_open: bool = self.release.version in self.open_versions
        if self.button:
            self.button.props['aria-expanded'] = 'true' if is_open else 'false'
            self.button.classes(
                add='expanded' if is_open else '',
                remove='expanded',
            )
        self.text_box.set_content(
            self.writer.write_all(self.release)
            if is_open or self.is_short
            else self.writer.write_main(self.release),
        )

    def _toggle(self):
        """
        Open or close the version, the list goes back to the top of a closed one.
        """
        self.open_versions ^= {self.release.version}
        self._show_changes()
        if self.release.version not in self.open_versions:
            self.section.run_method('scrollIntoView', {'block': 'nearest'})

    def _add_head(self):
        """
        Add the version, its day and the button.
        """
        version: str = self.release.version
        with ui.element('div').classes('release-head'):
            title_label: ui.label = ui.label(version).classes('release-version')
            title_label.props('role=heading aria-level=2')
            if self.release.released_on:
                midnight: datetime = datetime.combine(
                    self.release.released_on,
                    time(),
                )
                ui.label(Formatter.day(midnight)).classes('hint')
            if version == __version__:
                ui.label(say('Installed')).classes('tag')
            if not self.is_short:
                title: str = say('All {count} changes', count=self.release.change_count)
                self.button = Buttons.link(title, on_click=self._toggle)
                self.button.props('icon=sym_o_chevron_right').classes('btn-toggle')
                self.button.props['aria-label'] = say(
                    'All {count} changes of {version}',
                    count=self.release.change_count,
                    version=version,
                )

    def render(self):
        """
        Add the version to the current container.
        """
        self.section = ui.element('section').classes('release')
        with self.section:
            self._add_head()
            self.text_box = ui.html(sanitize=False).classes('release-text')
        self._show_changes()


class ChangelogView:
    """
    Versions of the app with what each one has brought, the newest first.
    """

    def __init__(self, state: GuiState, after: str = ''):
        self.state: GuiState = state
        self.after: str = after
        self.changelog: Changelog = state.changelog
        self.old_version: str | None = state.manager.store.find_old_version()
        self.releases: list[ChangelogRelease] = []
        self.open_versions: set[str] = set()
        self.status_label: ui.label | None = None
        self.load_button: ui.button | None = None
        self.box: ui.element | None = None

    def _generate_source(self) -> str:
        """
        Generate where the text comes from, in the window of an update what it is about.
        """
        if self.after:
            return say('New since {after}, the version that you have.', after=self.after)

        if not self.changelog.fetched_at:
            return say('This text came with version {version}.', version=__version__)

        return say(
            'This text came from GitHub {moment}.',
            moment=Formatter.at(self.changelog.fetched_at),
        )

    def _generate_status(self) -> str:
        """
        Generate the line above the versions: 'GitHub answered 404. This text came with …'.
        """
        if self.state.is_changelog_loading:
            return say('Asking GitHub for the newest changes…')

        error: str = say_finished(self.changelog.error)
        newest_version: str = self.state.newest_version
        if self.changelog.names(newest_version):
            source: str = self._generate_source()

            return f'{error}. {source}' if error else source

        if error:
            return say(
                'The changes of {newest_version} did not load: {error}.',
                newest_version=newest_version,
                error=error,
            )

        return say(
            'GitHub has no text about {newest_version} yet.',
            newest_version=newest_version,
        )

    def _count_new(self) -> int:
        """
        Return how many versions the user has not had before the last update.
        """
        if self.after or not self.old_version:
            return 0

        return len(self.changelog.list_releases(
            newest=self.state.newest_version,
            after=self.old_version,
        ))

    def _show_releases(self):
        """
        Add the versions and a line between the ones that are new to the user and the rest.
        """
        new_count: int = self._count_new()
        self.box.clear()
        with self.box:
            for index, release in enumerate(self.releases):
                if index and index == new_count:
                    ui.label(
                        say(
                            'You had {old_version} before the update',
                            old_version=self.old_version,
                        ),
                    ).classes(
                        'release-mark',
                    )
                ReleaseEntry(
                    release=release,
                    open_versions=self.open_versions,
                ).render()
        self.box.set_visibility(bool(self.releases))

    def _refresh(self):
        """
        Show what has changed since the last look, another tab can have asked GitHub too.
        """
        newest_version: str = self.state.newest_version
        releases: list[ChangelogRelease] = self.changelog.list_releases(
            newest=newest_version,
            after=self.after,
        )
        if releases != self.releases:
            self.releases = releases
            self._show_releases()
        is_outdated: bool = self.changelog.is_outdated(newest_version)
        self.status_label.set_text(self._generate_status())
        self.load_button.set_text(
            say('Try again') if self.changelog.error else say('Load from GitHub'),
        )
        self.load_button.set_visibility(
            is_outdated and not self.state.is_changelog_loading,
        )

    def render(self):
        """
        Add the versions to the current container and look for newer ones once they are old.
        """
        if self.state.manager.store.settings.check_updates:
            self.state.refresh_changelog()
        with ui.element('div').classes('sheet-line'):
            self.status_label = ui.label().classes('hint').props('role=status')
            self.load_button = Buttons.link('', on_click=self.state.load_changelog)
        if LANGUAGE.catalog.code != 'en':
            ui.label(say('The changes themselves are in English.')).classes('hint')
        self.box = ui.element('div').classes('releases')
        self.box.props('tabindex=0 role=region')
        self.box.props['aria-label'] = say('Changes by version')
        self.box.set_visibility(False)
        self._refresh()
        # Trap: Quasar gives the focus of a dialog to a hidden 'data-autofocus' too, and it is lost.
        if self.releases:
            self.box.props('data-autofocus')
        ui.timer(0.25, self._refresh)


class ChangelogDialog:
    """
    Window with the changes of every version.
    """

    def __init__(self, state: GuiState):
        self.state: GuiState = state

    def show(self):
        """
        Show the changes, the newest version on top.
        """
        with ui.dialog() as dialog, ui.card().props('flat').classes('dialog news'):
            ui.label(say(CHANGELOG_TITLE)).classes('dialog-title')
            ChangelogView(self.state).render()
            with ui.element('div').classes('dialog-buttons'):
                with ui.element('div').classes('sheet-line'):
                    ui.link(say('Releases on GitHub'), RELEASES_URL, new_tab=True)
                ui.element('div').classes('space')
                Buttons.primary(say('Close'), on_click=dialog.close)
        dialog.props['aria-label'] = say(CHANGELOG_TITLE)
        dialog.on('hide', dialog.delete)
        dialog.open()
