from functools import lru_cache

from antidetect.constants import DATA_CENTER_ASNS_PATH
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
    def describe(geo: GeoInfo) -> str:
        """
        Describe the owner of an exit IP: 'Example Hosting GmbH (AS64500)', '' when not known.
        """
        return f'{geo.network} (AS{geo.asn})' if geo.asn else ''
