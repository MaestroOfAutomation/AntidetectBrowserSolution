import secrets
from typing import Self
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, JsonValue

from antidetect.ai.api_structures import RunState, TaskRun
from antidetect.structures import BrowserKind, FingerprintPlatform
from antidetect.warm_up.structures import DeedCounts


def mark_site_text(text: str) -> str:
    """
    Put the text of a site between tags that the site cannot know.
    """
    tag: str = f'site-{secrets.token_hex(3)}'

    return f'<{tag}>\n{text}\n</{tag}>'


class ToolOutput(BaseModel):
    """
    Answer of a tool with data, for programs as fields and for a model as lines.
    """

    def describe(self) -> str:
        """
        Return the answer in lines.
        """
        raise NotImplementedError


class ProfileOutput(ToolOutput):
    """
    Profile in the answer of a tool.
    """
    name: str
    status: str
    proxy: str | None = Field(default=None, description='Without its login.')
    tags: list[str] = []
    error: str | None = Field(default=None, description='Why the last start failed.')
    browser: BrowserKind | None = None
    os: FingerprintPlatform | None = None
    exit_ip: str | None = Field(default=None, description='The address that sites see.')
    timezone: str | None = None
    language: str | None = None
    last_start: str | None = None

    @classmethod
    def parse(cls, profile: dict[str, JsonValue], has_details: bool) -> Self:
        """
        Parse a profile of the API.
        """
        proxy: str | None = None
        if profile['proxy']:
            # 'socks5://user:***@203.0.113.10:1080': the login is nothing for an agent.
            proxy = urlsplit(profile['proxy']).netloc.rpartition('@')[2]
        output: Self = cls(
            name=profile['name'],
            status=profile['status'],
            proxy=proxy,
            tags=profile['tags'],
            error=profile['error'],
        )
        if not has_details:
            return output

        settings: dict[str, JsonValue] = profile['settings']

        return output.model_copy(update={
            'browser': profile['browser'],
            'os': profile['os'],
            'exit_ip': profile['exit_ip'],
            'timezone': profile['timezone'] or settings['timezone'],
            'language': settings['language'],
            'last_start': profile['last_started_at'],
        })

    def describe(self) -> str:
        """
        Return the profile in a line: 'shop-1 | running | proxy 203.0.113.10:1080 | tags: shop'.
        """
        titled_parts: tuple[tuple[str, str | None], ...] = (
            ('proxy ', self.proxy or 'none'),
            ('browser ', self.browser),
            ('looks like ', self.os),
            ('sites see ', self.exit_ip),
            ('time zone ', self.timezone),
            ('language ', self.language),
            ('tags: ', ', '.join(self.tags)),
            ('last start ', self.last_start),
            ('last start failed: ', self.error),
        )

        return ' | '.join((
            self.name,
            self.status,
            *(f'{title}{part}' for title, part in titled_parts if part),
        ))


class ProfilesOutput(ToolOutput):
    """
    Answer of list_profiles.
    """
    profiles: list[ProfileOutput]
    more: int = Field(default=0, description='Profiles that did not fit: use find or limit.')

    def describe(self) -> str:
        """
        Return the profiles, one in a line.
        """
        lines: list[str] = [profile.describe() for profile in self.profiles]
        if self.more:
            lines.append(f'{self.more} more: use find or limit')

        return '\n'.join(lines) or (
            'None. Without find and running_only you see all, save_profile makes a new one.'
        )


class SavedProfileOutput(ToolOutput):
    """
    Answer of save_profile.
    """
    profile: ProfileOutput
    is_new: bool = False
    needs_restart: bool = Field(
        default=False,
        description='It runs with the old proxy: stop it and start it again.',
    )

    def describe(self) -> str:
        """
        Return the profile and what is left to do.
        """
        title: str = 'New profile' if self.is_new else 'Changed'
        text: str = f'{title}: {self.profile.describe()}'
        if self.needs_restart:
            text += '\nIt runs with the old proxy: stop it and start it again.'

        return text


class DeletedProfileOutput(ToolOutput):
    """
    Answer of delete_profile.
    """
    deleted: str

    def describe(self) -> str:
        """
        Return what is deleted.
        """
        return f'{self.deleted} is in the trash of the app'


class RunOutput(ToolOutput):
    """
    Run of a task in the answer of a tool, the words of sites stand between tags.
    """
    run_id: str
    profile: str
    status: RunState
    question: str | None = Field(default=None, description='For answer_task.')
    ready_answers: list[str] = []
    found: str | None = None
    reason: str | None = Field(default=None, description='Why it has ended or waits.')
    files: str | None = Field(default=None, description='Names of the saved files.')
    cost_usd: float = 0.0

    @classmethod
    def parse(cls, run: TaskRun) -> Self:
        """
        Parse a run of the API.
        """
        found: str = '\n'.join(f'{name}: {text}' for name, text in run.result.items())
        question: str | None = None
        ready_answers: list[str] = []
        if run.question:
            question = mark_site_text(run.question.text)
            ready_answers = list(run.question.answers)

        return cls(
            run_id=run.run_id,
            profile=run.profile,
            status=run.status,
            question=question,
            ready_answers=ready_answers,
            found=mark_site_text(found) if found else None,
            reason=mark_site_text(run.reason) if run.reason else None,
            files=mark_site_text('\n'.join(run.files)) if run.files else None,
            cost_usd=round(run.cost_usd, 4),
        )

    def describe(self) -> str:
        """
        Return the run in lines with its question and what it has found.
        """
        title: str = f'run {self.run_id} | {self.profile} | {self.status.value}'
        if self.status.is_working:
            title += ', ask again with check_task'
        titled_parts: tuple[tuple[str, str | None], ...] = (
            ('reason: ', self.reason),
            ('it asks: ', self.question),
            ('ready answers: ', ' | '.join(self.ready_answers)),
            ('found: ', self.found),
            ('files: ', self.files),
            ('cost: ', f'{self.cost_usd:.4f} USD' if self.cost_usd else ''),
        )

        return '\n'.join((
            title,
            *(f'{name}{part}' for name, part in titled_parts if part),
        ))


class RunsOutput(ToolOutput):
    """
    Answer of the tools for tasks.
    """
    runs: list[RunOutput]

    @classmethod
    def parse(cls, runs: list[TaskRun]) -> Self:
        """
        Parse runs of the API.
        """
        return cls(runs=[RunOutput.parse(run) for run in runs])

    def describe(self) -> str:
        """
        Return the runs one after another.
        """
        return '\n'.join(run.describe() for run in self.runs) or 'No runs'


class WarmUpOutput(ToolOutput):
    """
    Answer of warm_up.
    """
    profile: str
    status: str
    searches: int = 0
    sites: int = 0
    videos: int = 0
    new_cookies: int = 0
    reason: str | None = None

    @classmethod
    def parse(cls, run: dict[str, JsonValue]) -> Self:
        """
        Parse a warm-up of the API.
        """
        return cls(
            profile=run['profile_name'],
            status=run['status'],
            searches=run['search_count'],
            sites=run['site_count'],
            videos=run['video_count'],
            new_cookies=run['new_cookie_count'],
            reason=run['reason'] or None,
        )

    def describe(self) -> str:
        """
        Return the warm-up in a line.
        """
        deeds: DeedCounts = DeedCounts(
            searches=self.searches,
            sites=self.sites,
            videos=self.videos,
        )

        return ' | '.join(filter(None, (
            self.profile,
            self.status,
            deeds.describe(cookie_count=self.new_cookies),
            self.reason,
        )))
