from pydantic import JsonValue

from antidetect import __version__
from antidetect.agents.app_client import AppClient
from antidetect.agents.connector import AgentConnector
from antidetect.agents.structures import AgentKind, AgentState
from antidetect.ai.client import AiTaskError
from antidetect.structures import HealthFact, HealthState


class AgentDoctor:
    """
    Check of everything between an AI agent and a profile, it changes nothing.
    """

    def __init__(self, connector: AgentConnector):
        self.connector: AgentConnector = connector

    async def _examine_app(self, is_needed: bool) -> HealthFact:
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

            return HealthFact(
                state=HealthState.FAILED if is_needed else HealthState.WARNING,
                name='app',
                text=text,
            )

        if info['version'] != __version__:
            return HealthFact(
                state=HealthState.FAILED,
                name='app',
                text=(
                    f'{info["version"]} is open, {__version__} is installed: close the app '
                    'and start it again'
                ),
            )

        return HealthFact(
            state=HealthState.OK,
            name='app',
            text=f'{__version__} answers on {address}',
        )

    @staticmethod
    def _examine_program(state: AgentState) -> HealthFact:
        """
        Check if a program on this computer can use the profiles.
        """
        if state.problem:
            return HealthFact(
                state=HealthState.FAILED,
                name=state.title,
                text=state.problem,
            )

        text: str = 'not connected: press Connect in the window of the app'
        if state.is_connected:
            text = 'can use the profiles. No tools in it: close it and start it again'
        elif isinstance(state.kind, AgentKind):
            command: str = f'antidetect connect {state.kind.value}'
            text = f'not connected: {command}'
            if state.is_outdated:
                text = f'its key or its command is an old one: {command}'

        return HealthFact(
            state=HealthState.FAILED if state.is_outdated else HealthState.OK,
            name=state.title,
            text=text,
        )

    async def examine(self) -> list[HealthFact]:
        """
        Check the app and every program with an AI agent on this computer.
        """
        states: list[AgentState] = [
            state
            for state in self.connector.list_shown_states()
            if state.is_found
        ]
        is_used: bool = any(
            state.is_connected or state.is_outdated
            for state in states
        )

        return [
            HealthFact(
                state=HealthState.OK,
                name='data',
                text=str(self.connector.store.data_path),
            ),
            await self._examine_app(is_needed=is_used),
            *map(self._examine_program, states),
        ]
