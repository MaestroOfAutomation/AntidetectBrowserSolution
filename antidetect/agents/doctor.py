from typing import NamedTuple

from pydantic import JsonValue

from antidetect import __version__
from antidetect.agents.app_client import AppClient
from antidetect.agents.connector import AgentConnector
from antidetect.agents.structures import AgentKind, AgentState
from antidetect.ai.client import AiTaskError
from antidetect.browser import ChromeSetup
from antidetect.structures import BrowserKind


class Finding(NamedTuple):
    """
    Part of the install that works or has to be repaired, with what to do.
    """
    title: str
    text: str
    is_good: bool = True


class AgentDoctor:
    """
    Check of everything between an AI agent and a profile, it changes nothing.
    """

    def __init__(self, connector: AgentConnector):
        self.connector: AgentConnector = connector

    def _examine_browsers(self) -> Finding:
        """
        Find a browser that a profile can start with.
        """
        setup: ChromeSetup = ChromeSetup(self.connector.store.settings)
        problem_by_kind: dict[BrowserKind, str | None] = {
            kind: setup.check_browser(kind)
            for kind in BrowserKind
        }
        ready: list[str] = [
            kind.value
            for kind, problem in problem_by_kind.items()
            if not problem
        ]
        if ready:
            return Finding(title='Browser', text=f'ready: {", ".join(ready)}')

        return Finding(
            title='Browser',
            text=str(problem_by_kind[BrowserKind.CHROME]),
            is_good=False,
        )

    async def _examine_app(self) -> Finding:
        """
        Ask the app for its version, as an agent reaches it.
        """
        address: str = f'http://127.0.0.1:{self.connector.port}'
        client: AppClient = AppClient(
            address=address,
            token=self.connector.token or '',
        )
        try:
            async with client:
                info: JsonValue = await client.call(method='GET', path='/info')

        except AiTaskError as error:
            text: str = str(error)
            if not error.code:
                start_command: str = self.connector.generate_start_command()
                text = f'no answer on {address}. Start it: {start_command}'

            return Finding(title='App', text=text, is_good=False)

        if info['version'] != __version__:
            return Finding(
                title='App',
                text=(
                    f'{info["version"]} is open, {__version__} is installed: close the app '
                    'and start it again'
                ),
                is_good=False,
            )

        return Finding(title='App', text=f'{__version__} answers on {address}')

    @staticmethod
    def _examine_program(state: AgentState) -> Finding:
        """
        Check if a program on this computer can use the profiles.
        """
        if state.problem:
            return Finding(title=state.title, text=state.problem, is_good=False)

        if state.is_connected:
            return Finding(
                title=state.title,
                text='can use the profiles. No tools in it: close it and start it again',
            )

        if not isinstance(state.kind, AgentKind):
            return Finding(
                title=state.title,
                text='not connected: press Connect in the window of the app',
            )

        command: str = f'antidetect connect {state.kind.value}'
        if state.is_outdated:
            return Finding(
                title=state.title,
                text=f'its key or its command is an old one: {command}',
                is_good=False,
            )

        return Finding(title=state.title, text=f'not connected: {command}')

    async def examine(self) -> list[Finding]:
        """
        Check the browsers, the app and every program with an AI agent on this computer.
        """
        programs: list[Finding] = [
            self._examine_program(state)
            for state in self.connector.list_shown_states()
            if state.is_found
        ]

        return [
            Finding(title='Data', text=str(self.connector.store.data_path)),
            self._examine_browsers(),
            await self._examine_app(),
            *programs,
        ]
