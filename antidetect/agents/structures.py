from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import NamedTuple

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from antidetect.agents.outputs import ToolOutput
from antidetect.ai.api_structures import MAX_STEPS, PageStep
from antidetect.structures import BrowserKind, FingerprintPlatform


class ToolArguments(BaseModel):
    """
    Arguments that an agent gives to a tool.
    """
    model_config = ConfigDict(extra='forbid')


class ListProfilesArguments(ToolArguments):
    """
    Arguments of list_profiles.
    """
    find: str = Field(default='', description='Part of a name or a tag.')
    running_only: bool = False
    details: bool = Field(
        default=False,
        description='With the browser, address, time zone and language that sites see.',
    )
    limit: int = Field(default=50, ge=1, le=500)


class ProfileArguments(ToolArguments):
    """
    Arguments of a tool for one profile.
    """
    profile: str = Field(min_length=1, description='Name or id of the profile.')


class SaveProfileArguments(ToolArguments):
    """
    Arguments of save_profile, only the given ones change a profile.
    """
    name: str = Field(min_length=1, max_length=200, description='Name of a new or a saved profile.')
    new_name: str | None = Field(default=None, min_length=1, max_length=200)
    proxy: str | None = Field(
        default=None,
        description='socks5://user:pass@host:port or host:port:user:pass. "none": no proxy.',
    )
    os: FingerprintPlatform | None = Field(
        default=None,
        description='Computer that sites see. Without it: the one of the person.',
    )
    browser: BrowserKind | None = Field(
        default=None,
        description='Leave it out: the app takes the best one that is installed.',
    )
    tags: list[str] | None = None
    notes: str | None = None
    language: str | None = Field(
        default=None,
        description='Such as fr-FR. Without it: from the country of the proxy.',
    )
    timezone: str | None = Field(
        default=None,
        description='Such as Europe/Paris. Without it: from the proxy.',
    )


class StartProfileArguments(ProfileArguments):
    """
    Arguments of start_profile.
    """
    url: str = Field(default='', description='Address to open at once.')
    headless: bool = Field(
        default=False,
        description='True: no window. Take a window when the person wants to watch or to log in.',
    )


class DoStepsArguments(ProfileArguments):
    """
    Arguments of do_steps.
    """
    steps: list[PageStep] = Field(min_length=1, max_length=MAX_STEPS)
    read_text: bool = Field(
        default=False,
        description=(
            'True: answers with the words of the page, as read_text does, and without numbers. For '
            'data page by page.'
        ),
    )


class ReadPageArguments(ProfileArguments):
    """
    Arguments of read_page.
    """
    whole: bool = Field(
        default=False,
        description='With all links and texts below the screen.',
    )


class ReadTextArguments(ProfileArguments):
    """
    Arguments of read_text.
    """
    find: str = Field(default='', description='Only the places of the page with these words.')
    links: bool = Field(default=False, description='With the address of each link.')
    offset: int = Field(default=0, ge=0, description='Where the next part begins.')


class ScreenshotArguments(ProfileArguments):
    """
    Arguments of take_screenshot.
    """
    on: int | None = Field(
        default=None,
        description='Number of an element: only it, in full size.',
    )


class StartTaskArguments(ToolArguments):
    """
    Arguments of start_task.
    """
    prompt: str = Field(
        min_length=1,
        description=(
            'What to do, in plain words, with the address of the site. What differs between '
            'profiles goes in as {name}.'
        ),
    )
    profiles: list[str] = Field(min_length=1, description='Names, a run for each.')
    values: dict[str, str] = Field(
        default_factory=dict,
        description='Texts for the names in braces.',
    )
    values_by_profile: dict[str, dict[str, str]] = Field(
        default_factory=dict,
        description='The same for single profiles.',
    )
    headless: bool = False


class CheckTaskArguments(ToolArguments):
    """
    Arguments of check_task.
    """
    run_id: str = Field(default='', description='Without it: the last 20 runs.')
    wait_s: int = Field(
        default=30,
        ge=0,
        le=50,
        description='Answers as soon as the run ends or asks something.',
    )


class AnswerTaskArguments(ToolArguments):
    """
    Arguments of answer_task.
    """
    run_id: str = Field(min_length=1)
    text: str = Field(default='', description='Answer to the question of the run.')
    stop: bool = Field(default=False, description='True: end the run, no answer.')


class WarmUpAction(StrEnum):
    """
    Action of warm_up.
    """
    START = 'start'
    CHECK = 'check'
    STOP = 'stop'


class WarmUpArguments(ProfileArguments):
    """
    Arguments of warm_up.
    """
    action: WarmUpAction = WarmUpAction.START
    minutes: int = Field(default=10, ge=1, le=120)
    videos: bool = Field(default=True, description='False: no YouTube, half the traffic.')
    searches: list[str] = Field(default_factory=list, description='Own searches.')
    sites: list[str] = Field(default_factory=list, description='Own sites: shop.example.')
    headless: bool = False


class ToolHint(NamedTuple):
    """
    Hints about a tool that a client asks its person by.
    """
    is_read_only: bool = False
    is_destructive: bool = False
    is_idempotent: bool = False
    is_open_world: bool = False


class ToolCard(NamedTuple):
    """
    Tool as a client sees it.
    """
    name: str
    title: str
    description: str
    arguments: type[ToolArguments]
    hint: ToolHint
    output: type[ToolOutput] | None = None
    example: str = ''


class ToolAnswer(NamedTuple):
    """
    Answer of a tool: parts of content, '{"type": "text", "text": "ok"}'.
    """
    content: list[dict[str, JsonValue]]
    structured: dict[str, JsonValue] | None = None
    is_error: bool = False


class PromptArgument(NamedTuple):
    """
    Word that a person gives to a ready request.
    """
    name: str
    description: str
    is_required: bool = True


class PromptCard(NamedTuple):
    """
    Ready request that a client shows to its person, in Claude Code as a command.
    """
    name: str
    title: str
    description: str
    text: str
    arguments: tuple[PromptArgument, ...] = ()


class AgentKind(StrEnum):
    """
    Program with an AI agent that the app can connect to itself.
    """
    CLAUDE = 'claude'
    CODEX = 'codex'
    CURSOR = 'cursor'
    OPENCODE = 'opencode'
    GEMINI = 'gemini'


class AgentWork(NamedTuple):
    """
    Program that uses a profile, with the time of its last request.
    """
    title: str
    at: datetime


class AgentPlace(NamedTuple):
    """
    Files of a program with its tools and skills, from the home folder.
    """
    title: str
    download_url: str
    folder: str
    folder_env: str
    config_file: str
    skills_folder: str
    servers_key: str = 'mcpServers'


class InstallKind(StrEnum):
    """
    Program that adds the app itself, from a link or from a file.
    """
    VSCODE = 'vscode'
    CLAUDE_DESKTOP = 'claude-desktop'


class InstallPlace(NamedTuple):
    """
    Program with its own question before it adds the app, and folders that show it is here.
    """
    kind: InstallKind
    title: str
    download_url: str
    folders: tuple[str, ...]


class AgentState(NamedTuple):
    """
    Program on this computer, connected or not.
    """
    kind: AgentKind | InstallKind
    title: str
    download_url: str
    is_found: bool
    is_connected: bool
    is_outdated: bool = False
    problem: str = ''
    broken_path: Path | None = None
    broken_line: int | None = None
