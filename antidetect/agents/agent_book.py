import secrets
from datetime import datetime
from pathlib import Path

from loguru import logger
from pydantic import BaseModel, TypeAdapter, ValidationError

from antidetect.agents.constants import AGENTS_FILE, TITLE_BY_PROGRAM
from antidetect.agents.structures import AgentWork
from antidetect.store import Store
from antidetect.structures import utc_now


class AgentAccess(BaseModel):
    """
    Key that the app has written into the settings of a program.
    """
    key: str
    is_used: bool = False


ACCESSES: TypeAdapter[dict[str, AgentAccess]] = TypeAdapter(
    dict[str, AgentAccess],
)


class AgentBook:
    """
    Programs with an AI agent that may use the app, and the profiles that they work in.
    """

    def __init__(self, store: Store):
        self.store: Store = store
        self.path: Path = store.data_path / AGENTS_FILE
        self.work_by_profile: dict[str, AgentWork] = {}
        self.work_pause_s: float = 120.0

    def _find_keys(self) -> dict[str, AgentAccess] | None:
        """
        Read the keys, None for a file that nobody can read.
        """
        try:
            return ACCESSES.validate_json(self.path.read_bytes())

        except FileNotFoundError:
            return {}

        except (OSError, ValidationError) as error:
            logger.warning('The keys of the agents are not readable', error=str(error))
            return None

    def _read(self) -> dict[str, AgentAccess]:
        """
        Read the keys, 'antidetect disconnect' in a terminal changes them too.
        """
        return self._find_keys() or {}

    def _write(self, access_by_program: dict[str, AgentAccess]):
        """
        Write the keys, a broken file stays beside the new one.
        """
        if self._find_keys() is None:
            self.store.set_aside(self.path)
        text: str = ACCESSES.dump_json(access_by_program, indent=2).decode()
        self.store.write_atomic(path=self.path, text=text)

    def find_access(self, program: str) -> AgentAccess | None:
        """
        Return the key of a program: 'codex'.
        """
        return self._read().get(program)

    def give_key(self, program: str) -> str:
        """
        Return the key of a program, a new one when it has none.
        """
        access_by_program: dict[str, AgentAccess] = self._read()
        if program not in access_by_program:
            access_by_program[program] = AgentAccess(
                key=f'{program}-{secrets.token_hex(8)}',
            )
            self._write(access_by_program)

        return access_by_program[program].key

    def take_key(self, program: str):
        """
        Take the key of a program back, the app refuses its next request.
        """
        access_by_program: dict[str, AgentAccess] = self._read()
        if access_by_program.pop(program, None):
            self._write(access_by_program)

    def find_program(self, key: str) -> str | None:
        """
        Return the program with a key and remember that it has come.
        """
        access_by_program: dict[str, AgentAccess] = self._read()
        for program, access in access_by_program.items():
            if not secrets.compare_digest(access.key.encode(), key.encode()):
                continue

            if not access.is_used:
                access.is_used = True
                self._write(access_by_program)

            return program

        return None

    @staticmethod
    def get_title(program: str) -> str:
        """
        Return the name of a program: 'codex' -> 'Codex'.
        """
        return TITLE_BY_PROGRAM[program]

    def note_work(self, profile_id: str, title: str):
        """
        Remember that a program uses a profile now.
        """
        self.work_by_profile[profile_id] = AgentWork(title=title, at=utc_now())

    def find_work(
        self,
        profile_id: str,
        started_at: datetime,
    ) -> AgentWork | None:
        """
        Return the program that works in an open profile, None after some quiet time.
        """
        work: AgentWork | None = self.work_by_profile.get(profile_id)
        if not work or work.at < started_at:
            return None

        quiet_s: float = (utc_now() - work.at).total_seconds()

        return work if quiet_s < self.work_pause_s else None
