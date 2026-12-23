from loguru import logger

from antidetect.ai.client import AiTaskError, AiTasks
from antidetect.content import ContentMessage, add_content_script
from antidetect.http_identity import HttpIdentity
from antidetect.library import Antidetect, AsyncAntidetect
from antidetect.manager import ProfileManager
from antidetect.page_world import PageWorldWarning, wait_for_function
from antidetect.store import Store
from antidetect.structures import (
    BrowserKind,
    Profile,
    ProxyEntry,
    Settings,
    WebRtcPolicy,
)

__version__ = '3.3.0'

# A library stays quiet until the app enables it: logger.enable('antidetect').
logger.disable('antidetect')

__all__ = [
    'AiTaskError',
    'AiTasks',
    'Antidetect',
    'AsyncAntidetect',
    'BrowserKind',
    'ContentMessage',
    'HttpIdentity',
    'PageWorldWarning',
    'Profile',
    'ProfileManager',
    'ProxyEntry',
    'Settings',
    'Store',
    'WebRtcPolicy',
    'add_content_script',
    'wait_for_function',
]
