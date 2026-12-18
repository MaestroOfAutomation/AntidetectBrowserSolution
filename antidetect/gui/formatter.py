from datetime import datetime

from antidetect.structures import GeoInfo, Proxy, ProxyEntry, utc_now


class Formatter:
    """
    Texts the GUI shows for times, places and proxies.
    """

    @staticmethod
    def flag(country_code: str | None) -> str:
        """
        Return the flag emoji of a country: 'DE' -> '🇩🇪'.
        """
        if not country_code or len(country_code) != 2:
            return '🌐'

        return ''.join(chr(0x1F1E6 + ord(letter) - ord('A')) for letter in country_code.upper())

    @staticmethod
    def ago(moment: datetime | None) -> str:
        """
        Return how long ago a moment was: '5 min ago'.
        """
        if not moment:
            return 'never'

        seconds: float = (utc_now() - moment).total_seconds()
        if seconds < 60:
            return 'just now'

        if seconds < 60 * 60:  # 1 hour
            return f'{int(seconds // 60)} min ago'

        if seconds < 60 * 60 * 24:  # 1 day
            return f'{int(seconds // (60 * 60))} h ago'  # 1 hour

        return moment.astimezone().strftime('%d %b %Y')

    @staticmethod
    def uptime(started_at: datetime) -> str:
        """
        Return how long a browser runs: 'for 5 min', 'for 2 h 10 min'.
        """
        minutes: int = int((utc_now() - started_at).total_seconds() // 60)
        if minutes < 1:
            return 'just started'

        if minutes < 60:
            return f'for {minutes} min'

        hours, minutes = divmod(minutes, 60)
        if hours < 24:
            return f'for {hours} h {minutes} min'

        days, hours = divmod(hours, 24)

        return f'for {days} d {hours} h'

    @staticmethod
    def place(geo: GeoInfo) -> str:
        """
        Return the city and country of a location: 'Berlin, DE'.
        """
        if geo.city:
            return f'{geo.city}, {geo.country_code}'

        return geo.country_code

    @staticmethod
    def host_port(proxy: Proxy) -> str:
        """
        Return the host and port of a proxy: 'socks5://user:pass@1.2.3.4:1080' -> '1.2.3.4:1080'.
        """
        return proxy.server.split('://', 1)[1]

    @staticmethod
    def address(proxy: Proxy) -> str:
        """
        Return the proxy address with the login and no password: 'socks5://user@1.2.3.4:1080'.
        """
        if not proxy.has_auth:
            return proxy.server

        return proxy.server.replace('://', f'://{proxy.username}@', 1)

    def describe_proxy(self, entry: ProxyEntry, proxy: Proxy) -> str:
        """
        Return a proxy as one line for pickers: '🇩🇪 Berlin, DE · 1.2.3.4 · socks5://u@host:1080'.
        """
        parts: list[str] = []
        if entry.check and entry.check.geo:
            geo: GeoInfo = entry.check.geo
            parts += [f'{self.flag(geo.country_code)} {self.place(geo)}', geo.ip]
        if entry.label:
            parts.append(entry.label)
        parts.append(self.address(proxy))
        if entry.check and not entry.check.is_ok:
            parts.append('check failed')

        return ' · '.join(parts)
