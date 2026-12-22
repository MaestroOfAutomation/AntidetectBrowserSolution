import pytest

from antidetect.network import NetworkCatalog
from antidetect.structures import GeoInfo


def make_geo(asn: int | None, network: str | None = None) -> GeoInfo:
    """Место выхода с этим владельцем сети."""
    return GeoInfo(ip='198.51.100.7', country_code='DE', timezone='Europe/Berlin', asn=asn, network=network)


@pytest.mark.parametrize(('geo', 'is_data_center'), [
    # Hetzner, DigitalOcean, OVH, Amazon.
    *((make_geo(asn), True) for asn in (24940, 14061, 16276, 16509)),
    # Deutsche Telekom, Comcast, T-Mobile US, Vodafone.
    *((make_geo(asn), False) for asn in (3320, 7922, 21928, 3209)),
    (make_geo(None), False),
    (None, False),
])
def test_table_knows_hosting_companies(geo: GeoInfo | None, is_data_center: bool):
    """Сеть хостинга узнаётся по номеру, а домашняя, мобильная и неизвестная дата-центром не названы."""
    assert NetworkCatalog().is_data_center(geo) is is_data_center


def test_owner_has_name_and_number():
    """Владелец назван с номером сети, неизвестный не назван никак."""
    assert NetworkCatalog.describe(make_geo(64500, 'Example Hosting GmbH')) == 'Example Hosting GmbH (AS64500)'
    assert NetworkCatalog.describe(make_geo(None)) == ''


@pytest.mark.parametrize(('host', 'is_local'), [
    ('127.0.0.1', True),
    ('::1', True),
    ('192.168.1.10', True),
    ('100.100.1.1', True),
    ('localhost.', True),
    ('ollama', True),
    ('nas.local', True),
    ('host.docker.internal', True),
    ('127.1', True),
    ('0x7f.1', True),
    ('2130706433', True),
    ('8.8.8.8', False),
    ('api.venice.ai', False),
    ('local.example', False),
    ('', False),
])
def test_local_hosts(host: str, is_local: bool):
    """Свой компьютер и своя сеть узнаются и по имени, и по записи адреса числом, которую понимает Chrome."""
    assert NetworkCatalog.is_local_host(host) is is_local
