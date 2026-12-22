from functools import lru_cache
from ipaddress import ip_address

from antidetect.constants import DATA_CENTER_ASNS_PATH, LOCAL_HOST_ENDINGS
from antidetect.structures import GeoInfo


class NetworkCatalog:
    """
    Networks of hosting companies, from data_center_asns.txt.
    """

    @staticmethod
    @lru_cache(maxsize=1)
    def _load_asns() -> frozenset[int]:
        """
        Load the numbers of lines such as '24940 # HETZNER-AS, DE'.
        """
        text: str = DATA_CENTER_ASNS_PATH.read_text(encoding='utf-8')

        return frozenset(
            int(line.split('#', 1)[0])
            for line in text.splitlines()
            if line[:1].isdigit()
        )

    def is_data_center(self, geo: GeoInfo | None) -> bool:
        """
        Check if an exit IP belongs to a hosting company of the table.
        """
        return bool(geo and geo.asn in self._load_asns())

    @staticmethod
    def is_local_host(host: str) -> bool:
        """
        Check if a host is this computer or in its network: '192.168.1.10', 'nas.local', 'ollama'.
        """
        name: str = host.rstrip('.')
        try:
            return not ip_address(name).is_global

        except ValueError:
            # Chrome opens 127.0.0.1 for '127.1' and '0x7f.1', no public name ends in a number.
            is_number: bool = name.rpartition('.')[2][:1].isdigit()

            return is_number or bool(name and '.' not in name) or name.endswith(LOCAL_HOST_ENDINGS)

    @staticmethod
    def describe(geo: GeoInfo) -> str:
        """
        Describe the owner of an exit IP: 'Example Hosting GmbH (AS64500)', '' when not known.
        """
        return f'{geo.network} (AS{geo.asn})' if geo.asn else ''
