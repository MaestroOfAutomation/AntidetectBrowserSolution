from loguru import logger

from antidetect.content import ContentMessage, add_content_script
from antidetect.http_identity import HttpIdentity
from antidetect.library import Antidetect, AsyncAntidetect
from antidetect.manager import ProfileManager
from antidetect.store import Store
from antidetect.structures import (
    BrowserKind,
    Profile,
    ProxyEntry,
    Settings,
    WebRtcPolicy,
)

__version__ = '2.5.0'

# A library stays quiet until the app enables it: logger.enable('antidetect').
logger.disable('antidetect')

__all__ = [
    'Antidetect',
    'AsyncAntidetect',
    'BrowserKind',
    'ContentMessage',
    'HttpIdentity',
    'Profile',
    'ProfileManager',
    'ProxyEntry',
    'Settings',
    'Store',
    'WebRtcPolicy',
    'add_content_script',
]
