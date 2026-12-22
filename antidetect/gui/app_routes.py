import asyncio
from typing import Annotated

from fastapi import APIRouter, Query

from antidetect import __version__
from antidetect.browser import ChromeSetup
from antidetect.constants import DEVICE_PRESETS_BY_PLATFORM
from antidetect.gui.api_constants import COMMON_ERROR_CODES
from antidetect.gui.api_errors import ApiRoute, ErrorTranslator
from antidetect.gui.api_structures import AppInfo, BrowserInfo, DeviceSummary
from antidetect.store import Store
from antidetect.structures import BrowserKind, FingerprintPlatform


class AppRoutes:
    """
    REST routes of the version, the browsers and the devices of the app.
    """

    def __init__(self, store: Store):
        self.store: Store = store

    async def get_info(self) -> AppInfo:
        """
        Return the version of the app and its browsers.
        """
        setup: ChromeSetup = ChromeSetup(self.store.settings)
        browsers: list[BrowserInfo] = []
        for browser in BrowserKind:
            problem: str | None = setup.check_browser(browser)
            browsers.append(BrowserInfo(
                browser=browser,
                is_ready=not problem,
                version=(
                    None
                    if problem
                    else await asyncio.to_thread(
                        setup.find_browser_version,
                        browser,
                    )
                ),
                problem=problem,
            ))

        return AppInfo(
            version=__version__,
            browsers=browsers,
            default_browser=setup.determine_default_browser(),
        )

    async def list_devices(
        self,
        os: Annotated[
            FingerprintPlatform | None,
            Query(description='Only devices of this OS.'),
        ] = None,
    ) -> list[DeviceSummary]:
        """
        Return the devices that the picker of the window offers.
        """
        return [
            DeviceSummary(os=platform, **preset._asdict())
            for platform, presets in DEVICE_PRESETS_BY_PLATFORM.items()
            for preset in presets
            if preset.weight and os in (None, platform)
        ]

    def generate_router(self) -> APIRouter:
        """
        Generate the router of the app with its OpenAPI metadata.
        """
        router: APIRouter = APIRouter(
            prefix='/api',
            tags=['app'],
            responses=ErrorTranslator.generate_responses(*COMMON_ERROR_CODES),
            route_class=ApiRoute,
        )
        router.add_api_route(
            '/info',
            self.get_info,
            methods=['GET'],
            summary='Show the app and its browsers',
            description=(
                'The version of the app and which browsers a profile can start on. A script that '
                'needs a Windows or Linux device checks here that abs is ready.'
            ),
            response_description='The app and its browsers.',
            operation_id='getInfo',
        )
        router.add_api_route(
            '/devices',
            self.list_devices,
            methods=['GET'],
            summary='List devices',
            description=(
                'The devices that a profile of abs can show, name goes into its device field. A '
                'profile without a device draws one from its seed: the better choice for many '
                'profiles, because each gets another one.'
            ),
            response_description='The devices.',
            operation_id='listDevices',
        )

        return router
