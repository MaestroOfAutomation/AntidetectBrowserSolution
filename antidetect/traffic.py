import json
import shutil
from pathlib import Path

from loguru import logger
from pydantic import JsonValue

from antidetect.constants import (
    CHECK_URL_PARTS,
    CUT_REQUEST_TYPES,
    SHARED_COMPONENTS_PATH,
    TRAFFIC_EXTENSION_DIR,
    TRAFFIC_EXTENSION_NAME,
)
from antidetect.store import Store
from antidetect.structures import LaunchPlan, TrafficSaving, generate_short_id


class TrafficSaver:
    """
    Files that save the proxy traffic of a profile, for its components and for cut requests.
    """

    def __init__(self, plan: LaunchPlan):
        self.browser_path: Path = plan.user_data_dir
        self.level: TrafficSaving = plan.profile.save_traffic
        self.shared_path: Path = (
            SHARED_COMPONENTS_PATH
            / plan.profile.browser.value
        )
        self.extension_path: Path = plan.user_data_dir / TRAFFIC_EXTENSION_DIR
        self.is_load_needed: bool = (
            self.level is TrafficSaving.MAXIMUM
            # Chrome switches load it together with the extensions of the user.
            and not plan.extension_paths
        )

    @staticmethod
    def _parse_version(version_path: Path) -> tuple[int, ...]:
        """
        Parse the folder of a version: 'CertificateRevocation/11008' -> (11008,).
        """
        return tuple(int(part) for part in version_path.name.split('.'))

    @staticmethod
    def _generate_rules() -> list[dict[str, JsonValue]]:
        """
        Generate the rules of declarativeNetRequest that leave bot checks their pictures and frames.
        """
        rules: list[dict[str, JsonValue]] = [
            {
                'id': 1,
                'priority': 1,
                'action': {'type': 'block'},
                'condition': {'resourceTypes': list(CUT_REQUEST_TYPES)},
            },
        ]
        for url_part in CHECK_URL_PARTS:
            rules += [
                {
                    'id': len(rules) + 1,
                    'priority': 2,
                    'action': {'type': 'allow'},
                    'condition': {
                        'urlFilter': url_part,
                        'resourceTypes': list(CUT_REQUEST_TYPES),
                    },
                },
                {
                    'id': len(rules) + 2,
                    'priority': 2,
                    'action': {'type': 'allowAllRequests'},
                    'condition': {
                        'urlFilter': url_part,
                        'resourceTypes': ['main_frame', 'sub_frame'],
                    },
                },
            ]

        return rules

    def write_extension(self):
        """
        Write the extension that blocks pictures, web fonts, video and audio.
        """
        manifest: dict[str, JsonValue] = {
            'manifest_version': 3,
            'name': TRAFFIC_EXTENSION_NAME,
            'version': '1.0',
            'permissions': ['declarativeNetRequest'],
            'declarative_net_request': {
                'rule_resources': [
                    {'id': 'cut', 'enabled': True, 'path': 'rules.json'},
                ],
            },
        }
        Store.write_atomic(
            path=self.extension_path / 'manifest.json',
            text=json.dumps(manifest, indent=2),
        )
        Store.write_atomic(
            path=self.extension_path / 'rules.json',
            text=json.dumps(self._generate_rules(), indent=2),
        )

    def _list_versions(self, root_path: Path) -> dict[Path, list[Path]]:
        """
        List the versions of each component of a folder, the newest one last.
        """
        # 'CertificateRevocation/11008', 'Subresource Filter/Unindexed Rules/9.74.0'
        manifest_paths: list[Path] = [
            *root_path.glob('*/*/manifest.json'),
            *root_path.glob('*/*/*/manifest.json'),
        ]
        versions_by_component: dict[Path, list[Path]] = {}
        for manifest_path in manifest_paths:
            version_path: Path = manifest_path.parent
            if not version_path.name.replace('.', '').isdigit():
                continue

            component: Path = version_path.parent.relative_to(root_path)
            versions_by_component.setdefault(component, []).append(version_path)
        for version_paths in versions_by_component.values():
            version_paths.sort(key=self._parse_version)

        return versions_by_component

    def _copy_newer(self, source_path: Path, target_path: Path):
        """
        Copy the components that are newer in one folder than in another in place of the old ones.
        """
        target_versions: dict[Path, list[Path]] = self._list_versions(
            target_path,
        )
        for component, version_paths in self._list_versions(
                source_path,
        ).items():
            newest_path: Path = version_paths[-1]
            old_paths: list[Path] = target_versions.get(component, [])
            newest_version: tuple[int, ...] = self._parse_version(newest_path)
            if (
                    old_paths
                    and self._parse_version(old_paths[-1]) >= newest_version
            ):
                continue

            component_path: Path = target_path / component
            # Chrome skips a folder whose name is not a version: '11008.copy-5f3a9c1e'.
            copy_name: str = f'{newest_path.name}.copy-{generate_short_id()}'
            copy_path: Path = component_path / copy_name
            try:
                shutil.copytree(newest_path, copy_path)
                copy_path.rename(component_path / newest_path.name)

            except OSError as error:
                # Another Chrome gets the same version or loses an old one at the same time.
                logger.info(
                    'Browser component not copied',
                    component=str(component),
                    error=str(error),
                )
                shutil.rmtree(copy_path, ignore_errors=True)
                continue

            for old_path in old_paths:
                shutil.rmtree(old_path, ignore_errors=True)

    def prepare(self):
        """
        Give a browser that starts the components that other profiles have downloaded.
        """
        if self.level is TrafficSaving.OFF:
            return

        self._copy_newer(
            source_path=self.shared_path,
            target_path=self.browser_path,
        )
        if self.level is TrafficSaving.MAXIMUM:
            self.write_extension()

    def save_components(self):
        """
        Keep the components that a closed browser has downloaded for other profiles.
        """
        if self.level is TrafficSaving.OFF:
            return

        self._copy_newer(
            source_path=self.browser_path,
            target_path=self.shared_path,
        )
