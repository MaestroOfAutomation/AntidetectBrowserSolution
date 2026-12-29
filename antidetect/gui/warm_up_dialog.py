import asyncio
from collections import Counter

from nicegui import Client, background_tasks, ui
from nicegui.elements.mixins.validation_element import ValidationElement
from pydantic import ValidationError

from antidetect.geo import GeoLocator
from antidetect.gui.constants import (
    WARM_UP_CHECK_TEXT,
    WARM_UP_CHECKS_TEXT,
    WARM_UP_EXITS_TEXT,
    WARM_UP_HINT,
    WARM_UP_LINES_ERROR,
    WARM_UP_LOGIN_TEXT,
    WARM_UP_LOGINS_TEXT,
    WARM_UP_LONG_ERROR,
    WARM_UP_NEW_EXIT_TEXT,
    WARM_UP_NO_PROXIES_TEXT,
    WARM_UP_NO_PROXY_TEXT,
    WARM_UP_NUMBER_ERROR,
    WARM_UP_OPEN_TEXT,
    WARM_UP_WISHES_HINT,
)
from antidetect.gui.formatter import Formatter
from antidetect.gui.language import say, say_finished
from antidetect.gui.launch import ProfileStarter
from antidetect.gui.state import GuiState
from antidetect.gui.structures import StartChange, WarmUpForm
from antidetect.gui.warm_up_costs import WarmUpCosts
from antidetect.gui.warm_up_starter import WarmUpStarter
from antidetect.gui.warm_up_times import WarmUpTimes
from antidetect.gui.widgets import Buttons, PropertySheet, Toast
from antidetect.manager import ProfileManager
from antidetect.store import ProxyNotFoundError
from antidetect.structures import GeoInfo, Profile
from antidetect.warm_up.structures import (
    Persona,
    WarmUpPlan,
    WarmUpRequest,
    WarmUpRun,
    WarmUpSchedule,
)


class WarmUpDialog:
    """
    Wishes for the warm-up of one or several closed profiles.
    """

    def __init__(
        self,
        state: GuiState,
        starter: ProfileStarter,
        profiles: list[Profile],
    ):
        self.state: GuiState = state
        self.manager: ProfileManager = state.manager
        self.starter: ProfileStarter = starter
        self.warm_up_starter: WarmUpStarter = WarmUpStarter(
            state=state,
            starter=starter,
        )
        self.profiles: list[Profile] = profiles
        self.client: Client = ui.context.client
        self.formatter: Formatter = Formatter()
        self.form: WarmUpForm = self._generate_form()
        self.costs: WarmUpCosts = WarmUpCosts(
            wishes=self.form,
            profile_count=len(profiles),
        )
        self.control_by_field: dict[str, ValidationElement] = {}
        self.dialog: ui.dialog | None = None
        self.card: ui.card | None = None
        self.cost_label: ui.label | None = None
        self.window_label: ui.label | None = None
        self.login_label: ui.label | None = None
        self.progress_label: ui.label | None = None
        self.wishes_toggle: ui.button | None = None
        self.wishes_sheet: ui.element | None = None
        self.start_button: ui.button | None = None
        self.times: WarmUpTimes = WarmUpTimes(
            schedule=self._find_schedule(),
            costs=self.costs,
            on_change=self._show_start,
        )

    def _find_schedule(self) -> WarmUpSchedule | None:
        """
        Return the schedule that all the profiles share, None when one of them has another.
        """
        schedules: list[WarmUpSchedule | None] = [
            self.state.warm_up_planner.find(profile.profile_id)
            for profile in self.profiles
        ]

        is_shared: bool = schedules.count(schedules[0]) == len(schedules)

        return schedules[0] if is_shared else None

    def _generate_form(self) -> WarmUpForm:
        """
        Generate the form with the wishes of the last warm-up of a single profile.
        """
        form: WarmUpForm = WarmUpForm(
            shows_browser=bool(self.state.describe_windowless(self.profiles)),
        )
        run: WarmUpRun | None = self.state.warm_up.run_by_profile.get(
            self.profiles[0].profile_id,
        )
        schedule: WarmUpSchedule | None = self._find_schedule()
        if schedule:
            request: WarmUpRequest = schedule.request
            form = WarmUpForm(
                minutes=request.minutes,
                videos=request.videos,
                shows_browser=not request.headless,
                parallel=request.parallel,
                searches='\n'.join(request.searches),
                sites='\n'.join(request.sites),
            )
        elif len(self.profiles) == 1 and run:
            form.minutes = run.plan.minutes
            form.videos = run.plan.videos
            form.shows_browser = not run.headless
            form.searches = '\n'.join(run.plan.searches)
            form.sites = '\n'.join(run.plan.sites)

        return form

    def _generate_request(self) -> WarmUpRequest:
        """
        Generate the wishes from the form, a wrong field raises.
        """
        return WarmUpRequest(
            minutes=self.form.minutes,
            videos=self.form.videos,
            searches=list(filter(str.strip, self.form.searches.splitlines())),
            sites=list(filter(str.strip, self.form.sites.splitlines())),
            headless=not self.form.shows_browser,
            parallel=self.form.parallel,
        )

    def _find_geo(self, profile: Profile) -> GeoInfo | None:
        """
        Return the last known exit of a profile, None when it has not been checked.
        """
        try:
            return self.manager.determine_proxy(profile)[1]

        except ProxyNotFoundError:
            return None

    def _describe_country(self) -> str:
        """
        Describe where a profile lives: 'DE Berlin, de-DE: chefkoch.de, kicker.de and others'.
        """
        profile: Profile = self.profiles[0]
        if not profile.proxy_id:
            return say(WARM_UP_NO_PROXY_TEXT)

        geo: GeoInfo | None = self._find_geo(profile)
        if not geo:
            return say(WARM_UP_NEW_EXIT_TEXT)

        languages: list[str] = GeoLocator.determine_languages(
            profile=profile,
            country_code=geo.country_code,
        )
        persona: Persona = self.state.warm_up.draw_persona(
            profile=profile,
            country_code=geo.country_code,
            languages=languages,
            plan=WarmUpPlan(),
        )
        names: list[str] = [
            site.removeprefix('www.')
            for site in persona.sites[:3]
        ]
        place: str = f'{self.formatter.place(geo)}, {languages[0]}'

        return say('{place}: {sites} and others', place=place, sites=Formatter.join(names))

    def _describe_countries(self) -> str:
        """
        Describe where profiles live: 'Each profile has its own: DE 7, FR 3, yours 1, not known 2'.
        """
        own_count: int = sum(
            not profile.proxy_id
            for profile in self.profiles
        )
        if own_count == len(self.profiles):
            return say(WARM_UP_NO_PROXIES_TEXT)

        geos: list[GeoInfo | None] = list(
            map(self._find_geo, self.profiles),
        )
        count_by_country: Counter[str] = Counter(
            geo.country_code
            for geo in geos
            if geo
        )
        parts: list[str] = [
            f'{country_code} {count}'
            for country_code, count in count_by_country.most_common()
        ]
        if own_count:
            parts.append(say('yours {count}', count=own_count))
        unknown_count: int = geos.count(None) - own_count
        if unknown_count:
            parts.append(say('not known {count}', count=unknown_count))

        return say(WARM_UP_EXITS_TEXT, counts=Formatter.join(parts))

    def _describe_costs(self) -> str:
        """
        Describe the traffic and the time of all: 'About 45 min and 3 GB of traffic for all'.
        """
        if not self.form.minutes or not self.form.parallel:
            return ''

        traffic: str = self.costs.describe_size(self.costs.size_mb)
        if self.times.is_planned:
            return say('About {traffic} of traffic each time', traffic=traffic)

        count: int = len(self.profiles)
        if count == 1:
            return say('About {traffic} of traffic', traffic=traffic)

        length: str = self.formatter.duration(self.costs.length)

        return say(
            'About {length} and {traffic} of traffic for all',
            length=length,
            traffic=traffic,
        )

    def _show_start(self):
        """
        Show whether the main button warms up now or saves the schedule.
        """
        self.start_button.set_text(
            say('Save the schedule') if self.times.is_planned else say('Warm up'),
        )
        has_days: bool = bool(self.times.plan.week_days)
        self.start_button.set_enabled(not self.times.is_planned or has_days)
        self.cost_label.set_text(self._describe_costs())

    def _show_notes(self):
        """
        Show what the time, the videos and a browser without a window lead to.
        """
        self.cost_label.set_text(self._describe_costs())
        self.times.show()
        window_text: str = ''
        if not self.form.shows_browser:
            window_text = self.state.describe_windowless(self.profiles)
        self.window_label.set_text(window_text)
        self.window_label.set_visibility(bool(window_text))

    def _list_signed_in(self) -> list[str]:
        """
        Return the names of the profiles with a login of Google.
        """
        return [
            profile.name
            for profile in self.profiles
            if self.manager.cookie_jar.is_signed_in(profile)
        ]

    async def _show_logins(self):
        """
        Warn about the profiles that are signed in to Google.
        """
        names: list[str] = await asyncio.to_thread(self._list_signed_in)
        if not names or self.login_label.is_deleted:
            return

        text: str = say(WARM_UP_LOGIN_TEXT)
        if len(self.profiles) > 1:
            text = say(WARM_UP_LOGINS_TEXT, names=self.formatter.names(names))
        self.login_label.set_text(text)
        self.login_label.set_visibility(True)

    @staticmethod
    def _describe_problem(problem: dict) -> str:
        """
        Describe a refused field: {'type': 'too_long', …} -> 'At most 50 lines.'.
        """
        if problem['type'] == 'value_error':
            return say_finished(str(problem['ctx']['error']))

        if problem['type'] == 'string_too_long':
            return say(WARM_UP_LONG_ERROR)

        if problem['type'] == 'too_long':
            return say(WARM_UP_LINES_ERROR)

        limit: int = 120 if problem['loc'][0] == 'minutes' else 50

        return say(WARM_UP_NUMBER_ERROR, limit=limit)

    def _show_problems(self, error: ValidationError):
        """
        Show what is wrong at each refused field, in the folded sheet too.
        """
        for problem in error.errors():
            field_name: str = problem['loc'][0]
            control: ValidationElement = self.control_by_field[field_name]
            control.error = self._describe_problem(problem)
            if field_name in ('searches', 'sites'):
                PropertySheet.open_sheet(
                    button=self.wishes_toggle,
                    sheet=self.wishes_sheet,
                )

    def _show_progress(self, checked_count: int, proxy_count: int):
        """
        Show how many proxies of the profiles have been checked.
        """
        text: str = say(WARM_UP_CHECK_TEXT)
        if proxy_count > 1:
            text = say(
                WARM_UP_CHECKS_TEXT,
                checked_count=checked_count,
                proxy_count=proxy_count,
            )
        self.progress_label.set_text(text)
        self.progress_label.set_visibility(True)

    def _save_schedule(self, request: WarmUpRequest):
        """
        Save the days and the time, then close the dialog.
        """
        schedule: WarmUpSchedule = self.state.warm_up_planner.add(
            profile_ids=[profile.profile_id for profile in self.profiles],
            plan=self.times.plan,
            request=request,
        )
        self.state.mark_changed()
        self.dialog.close()
        Toast.show(say('Warms up by itself {moment}', moment=Formatter.at(schedule.next_at)))

    def _remove_schedule(self):
        """
        Leave the profiles to warm-ups by hand.
        """
        self.state.warm_up_planner.remove([
            profile.profile_id
            for profile in self.profiles
        ])
        self.state.mark_changed()
        self.dialog.close()
        Toast.show(say('Schedule removed'))

    async def _confirm(self, button: ui.button):
        """
        Check the form and the proxies, then close the dialog and warm up.
        """
        for control in self.control_by_field.values():
            control.error = None
        try:
            request: WarmUpRequest = self._generate_request()

        except ValidationError as error:
            self._show_problems(error)
            return

        if self.times.is_planned:
            self._save_schedule(request)
            return

        if self._is_open():
            self._show_open()
            return

        button.props('loading')
        self.dialog.props('persistent')
        change_by_profile: dict[str, StartChange] = (
            await self.warm_up_starter.find_changes(
                profiles=self.profiles,
                show_progress=self._show_progress,
            )
        )
        if self.dialog.is_deleted or not self.dialog.value:
            return

        self.dialog.close()
        background_tasks.create(
            self.warm_up_starter.start(
                profile_ids=[profile.profile_id for profile in self.profiles],
                request=request,
                change_by_profile=change_by_profile,
            ),
            context=self.client,
        )

    def _add_number(self, field_name: str, title: str, limit: int):
        """
        Add a number of the form with its name for screen readers.
        """
        number_input: ui.number = ui.number(min=1, max=limit, format='%d')
        number_input.bind_value(self.form, field_name).classes('ai-number')
        number_input.on_value_change(self._show_notes)
        PropertySheet.name_control(control=number_input, title=title)
        self.control_by_field[field_name] = number_input

    def _add_wishes(self):
        """
        Add the searches and the sites of the person, folded while there are none.
        """
        toggle_box: ui.element = ui.element('div')
        self.wishes_sheet = ui.element('div').classes('sheet')
        with toggle_box:
            self.wishes_toggle = PropertySheet.add_toggle(
                title=say('Your own searches and sites'),
                sheet=self.wishes_sheet,
                is_open=bool(self.form.searches or self.form.sites),
            )
        fields: list[tuple[str, str, str]] = [
            ('searches', say('Searches'), say('camping with a dog')),
            ('sites', say('Sites'), 'example.com'),
        ]
        with self.wishes_sheet:
            for field_name, title, example in fields:
                with PropertySheet.add_row(title):
                    wishes_input: ui.textarea = ui.textarea(placeholder=example)
                    wishes_input.bind_value(self.form, field_name)
                    wishes_input.props('autogrow rows=2')
                    PropertySheet.name_control(
                        control=wishes_input,
                        title=title,
                    )
                    self.control_by_field[field_name] = wishes_input
            ui.label(say(WARM_UP_WISHES_HINT)).classes('hint')

    def _show_form(self):
        """
        Show the wishes with the defaults that work without a change.
        """
        is_single: bool = len(self.profiles) == 1
        subject: str = say('{count} profiles', count=len(self.profiles))
        if is_single:
            subject = self.profiles[0].name
        self.card.clear()
        with self.card:
            ui.label(say('Warm up {subject}', subject=subject)).classes('dialog-title')
            ui.label(say(WARM_UP_HINT)).classes('hint')
            with ui.element('div').classes('sheet'):
                with PropertySheet.add_row(say('Country')):
                    ui.label(
                        self._describe_country()
                        if is_single
                        else self._describe_countries(),
                    ).classes('path')
                with (
                    PropertySheet.add_row(say('Time')),
                    ui.element('div').classes('sheet-line long'),
                ):
                    self._add_number(
                        field_name='minutes',
                        title=say('Minutes'),
                        limit=120,
                    )
                    ui.label(say('minutes'))
                    self.cost_label = ui.label().classes('hint')
                with PropertySheet.add_row(say('Videos')):
                    videos_switch: ui.switch = ui.switch(say('Watch YouTube')).props(
                        'dense',
                    )
                    videos_switch.bind_value(self.form, 'videos')
                    videos_switch.on_value_change(self._show_notes)
                with PropertySheet.add_row(say('Window')):
                    window_switch: ui.switch = ui.switch(say('Show the browser'))
                    window_switch.bind_value(self.form, 'shows_browser')
                    window_switch.props('dense')
                    window_switch.on_value_change(self._show_notes)
                    self.window_label = ui.label().classes('hint warn')
                if not is_single:
                    with PropertySheet.add_row(say('At once')):
                        self._add_number(
                            field_name='parallel',
                            title=say('Profiles at once'),
                            limit=50,
                        )
                self.times.render()
            self._add_wishes()
            self.login_label = ui.label().classes('hint warn')
            self.login_label.set_visibility(False)
            self.progress_label = ui.label().classes('hint').props('role=status')
            self.progress_label.set_visibility(False)
            with ui.element('div').classes('dialog-buttons'):
                if self._find_schedule():
                    Buttons.link(say('Remove the schedule'), on_click=self._remove_schedule)
                    ui.element('div').classes('space')
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)
                self.start_button = Buttons.primary(
                    say('Warm up'),
                    on_click=lambda: self._confirm(self.start_button),
                )
        self._show_start()
        self._show_notes()
        background_tasks.create(self._show_logins(), context=self.client)

    def _is_open(self) -> bool:
        """
        Check if the only profile of the dialog has an open browser.
        """
        return (
            len(self.profiles) == 1
            and self.manager.is_open(self.profiles[0].profile_id)
        )

    async def _stop_profile(self):
        """
        Close the browser of the profile, then show the form.
        """
        profile_id: str = self.profiles[0].profile_id
        await self.starter.stop(profile_id)
        if self.dialog.value and not self.manager.is_open(profile_id):
            self._show_form()

    def _show_open(self):
        """
        Ask to close the browser of the profile.
        """
        self.card.clear()
        with self.card:
            ui.label(say('{name} is open', name=self.profiles[0].name)).classes(
                'dialog-title',
            )
            ui.label(say(WARM_UP_OPEN_TEXT))
            with ui.element('div').classes('dialog-buttons'):
                Buttons.quiet(say('Cancel'), on_click=self.dialog.close)
                Buttons.primary(say('Stop the browser'), on_click=self._stop_profile)

    def show(self):
        """
        Ask for the wishes in a new dialog.
        """
        with ui.dialog() as self.dialog:
            self.card = ui.card().props('flat').classes('dialog wide')
        self.dialog.on('hide', self.dialog.delete)
        if self._is_open() and not self.times.is_planned:
            self._show_open()
        else:
            self._show_form()
        self.dialog.open()
