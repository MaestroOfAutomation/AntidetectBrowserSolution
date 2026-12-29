import errno
import re
from datetime import date, datetime, timedelta
from pathlib import Path

from antidetect.constants import ABS_COMMAND_HINT, SESSION_LOGIN_REFUSED
from antidetect.gui.constants import (
    BROWSER_ENDED_ERROR,
    BROWSER_ENDED_TEXT,
    BROWSER_ENDED_WORDS_TEXT,
    BROWSER_OUTPUT_PATTERN,
    DATA_CENTER_TEXT,
    DISK_FULL_TEXT,
    DRIVER_CALL_PATTERN,
    IDENTITY_REFUSED_PREFIX,
    IDENTITY_REFUSED_TEXT,
    MODEL_ADVICE_STARTS,
    NEAR_DAY_TITLE_BY_SHIFT,
    PROXY_DELETED_TEXT,
    PROXY_FAILED_TEXT,
    SESSION_LOGIN_REFUSED_TEXT,
    SYSTEM_ERROR_PATTERN,
)
from antidetect.gui.language import say
from antidetect.network import NetworkCatalog
from antidetect.structures import (
    GeoInfo,
    Proxy,
    ProxyCheck,
    ProxyEntry,
    utc_now,
)


class Formatter:
    """
    Texts the GUI shows for times, places, proxies and errors.
    """

    @staticmethod
    def age(moment: datetime) -> str:
        """
        Return the age of a moment in a narrow column: 'now', '5 min', '3 h', '18 Nov 2025'.
        """
        now: datetime = utc_now()
        seconds: float = (now - moment).total_seconds()
        if seconds < 60:
            return 'now'

        if seconds < 60 * 60:  # 1 hour
            return f'{int(seconds // 60)} min'

        if seconds < 60 * 60 * 24:  # 1 day
            return f'{int(seconds // (60 * 60))} h'  # 1 hour

        local_moment: datetime = moment.astimezone()
        year: str = f' {local_moment.year}' if local_moment.year != now.year else ''

        return f'{local_moment.day} {local_moment:%b}{year}'

    def ago(self, moment: datetime | None) -> str:
        """
        Return how long ago a moment was: '5 min ago', '18 Nov', '18 Nov 2025'.
        """
        if not moment:
            return 'Never'

        age: str = self.age(moment)
        if age == 'now':
            return 'Just now'

        return f'{age} ago' if age.endswith((' min', ' h')) else age

    @staticmethod
    def day(moment: datetime) -> str:
        """
        Return the day of a moment: 'Today', 'Yesterday', '18 November', '18 November 2025'.
        """
        local_day: date = moment.astimezone().date()
        today: date = utc_now().astimezone().date()
        if local_day == today:
            return 'Today'

        if local_day == today - timedelta(days=1):
            return 'Yesterday'

        year: str = f' {local_day.year}' if local_day.year != today.year else ''

        return f'{local_day.day} {local_day:%B}{year}'

    @staticmethod
    def at(moment: datetime) -> str:
        """
        Return the day and the time of a moment: 'today at 09:00', 'Mon at 09:00', '3 Jan at 09:00'.
        """
        local_moment: datetime = moment.astimezone()
        days: int = (local_moment.date() - utc_now().astimezone().date()).days
        day: str = f'{local_moment.day} {local_moment:%b}'
        if days in NEAR_DAY_TITLE_BY_SHIFT:
            day = NEAR_DAY_TITLE_BY_SHIFT[days]
        elif 1 < days < 7:
            day = f'{local_moment:%a}'

        return f'{day} at {local_moment:%H:%M}'

    @staticmethod
    def duration(length: timedelta) -> str:
        """
        Return a length of time: 'Under 1 min', '5 min', '2 h 10 min', '3 d 4 h'.
        """
        minutes: int = int(length.total_seconds() // 60)
        if minutes < 1:
            return 'Under 1 min'

        if minutes < 60:
            return f'{minutes} min'

        hours, minutes = divmod(minutes, 60)
        if hours < 24:
            return f'{hours} h {minutes} min'

        days, hours = divmod(hours, 24)

        return f'{days} d {hours} h'

    @staticmethod
    def size(size_bytes: int) -> str:
        """
        Return the size of files: 'Under 1 MB', '18 MB', '1.2 GB'.
        """
        size_mb: float = size_bytes / 1_000_000
        if size_mb < 1.0:
            return say('Under 1 MB')

        if size_mb < 999.5:
            return say('{size} MB', size=round(size_mb))

        return say('{size} GB', size=round(size_mb / 1000.0, 1))

    def about(self, seconds: float) -> str:
        """
        Return about how long something takes: 'under 1 min', 'about 5 min'.
        """
        text: str = self.duration(timedelta(seconds=seconds))
        if text.startswith('Under'):
            return text.lower()

        return f'about {text}'

    def uptime(self, started_at: datetime) -> str:
        """
        Return how long a browser runs: 'Just now', '5 min', '2 h 10 min'.
        """
        length: timedelta = utc_now() - started_at
        if length < timedelta(minutes=1):
            return 'Just now'

        return self.duration(length)

    @staticmethod
    def place(geo: GeoInfo) -> str:
        """
        Return the country and city of a location: 'DE Berlin'.
        """
        if geo.city:
            return f'{geo.country_code} {geo.city}'

        return geo.country_code

    @staticmethod
    def names(names: list[str]) -> str:
        """
        Return the first names of a list: 'Shop DE, Ads US, Shop 3 and 7 more'.
        """
        rest: str = f' and {len(names) - 3} more' if len(names) > 3 else ''

        return f'{", ".join(names[:3])}{rest}'

    @staticmethod
    def cut(text: str, limit: int) -> str:
        """
        Return the beginning of a text in one line: 'Open shop.example and find the ch…'.
        """
        line: str = ' '.join(text.split())
        if len(line) <= limit:
            return line

        return f'{line[:limit - 1].rstrip()}…'

    @staticmethod
    def sort_name(name: str) -> str:
        """
        Return a name whose numbers sort by their size: 'Shop 10' -> 'shop 00000010'.
        """
        return re.sub(r'\d+', lambda number: number[0].zfill(8), name.casefold())

    @staticmethod
    def host_port(proxy: Proxy) -> str:
        """
        Return the host and port of a proxy: 'socks5://user:pass@1.2.3.4:1080' -> '1.2.3.4:1080'.
        """
        return proxy.server.split('://', 1)[1]

    @staticmethod
    def short_ip(ip: str) -> str:
        """
        Return an IP about as wide as an IPv4: '2001:db8:85a3:8d3::7348' -> '2001:db8:…:7348'.
        """
        groups: list[str] = ip.split(':')
        if len(groups) < 3 or len(ip) <= len('255.255.255.255'):
            return ip

        return f'{groups[0]}:{groups[1]}:…:{groups[-1]}'

    @staticmethod
    def excerpt(text: str, position: int) -> str:
        """
        Return a text from the word before a position: 'Warm up until 28 Dec', 17 -> '…28 Dec'.
        """
        if position < 16:
            return text

        previous_word: re.Match[str] | None = re.search(
            r'[^\W_]+[\W_]+$',
            text[:position],
        )
        start: int = previous_word.start() if previous_word else position

        return f'…{text[start:]}'

    @staticmethod
    def mac_label(label: str) -> str:
        """
        Return the label of a Mac: 'iMac 24 · M4' -> 'iMac 24″ · M4'.
        """
        # abs in a window shows the real display: 'Mac mini · M4 · 16 GB · 2560 × 1440 display'.
        label = re.sub(r' · [\d ×]+ display$', '', label)

        return re.sub(r'(?<= )(\d+)(?= · )', r'\1″', label, count=1)

    @staticmethod
    def address(proxy: Proxy) -> str:
        """
        Return the proxy address with the login and no password: 'socks5://user@1.2.3.4:1080'.
        """
        if not proxy.has_auth:
            return proxy.server

        return proxy.server.replace('://', f'://{proxy.username}@', 1)

    @staticmethod
    def proxy_error(error: str) -> str:
        """
        Return the reason of a failed check: 'Proxy http://… does not work: timeout' -> 'timeout'.
        """
        reason: str = error.rsplit(' does not work: ', 1)[-1].strip().rstrip('.') or 'no answer'

        return reason[0].lower() + reason[1:]

    @staticmethod
    def save_error(error: Exception) -> str:
        """
        Return why a change is not saved: "[Errno 13] Denied: '/data/.tmp-x'" -> 'Denied: /data'.
        """
        if not isinstance(error, OSError) or not error.strerror:
            return str(error)

        if error.errno == errno.ENOSPC:
            return DISK_FULL_TEXT

        folder: str = f': {Path(error.filename).parent}' if error.filename else ''

        return f'{error.strerror}{folder}'

    @staticmethod
    def hide_advice(outcome: str) -> str:
        """
        Return an outcome without its advice: 'ok, but to look for words use find: …' -> 'ok'.
        """
        for start in MODEL_ADVICE_STARTS:
            outcome = outcome.partition(start)[0]

        return outcome

    @staticmethod
    def hide_command(text: str) -> str:
        """
        Return a text without the terminal command that the window has a button for.
        """
        return text.replace(ABS_COMMAND_HINT, '')

    def _browser_end(self, error: str) -> str:
        """
        Return the last words of a browser that did not open a window.
        """
        lines: list[str] = re.findall(BROWSER_OUTPUT_PATTERN, error)
        if not lines:
            return BROWSER_ENDED_TEXT

        words: str = self.cut(text=lines[-1], limit=160).rstrip('.')

        return BROWSER_ENDED_WORDS_TEXT.format(words=words)

    def start_error(self, error: str) -> str:
        """
        Return why a profile did not start and what to do about its proxy, empty when it did.
        """
        if not error:
            return ''

        if error.endswith(SESSION_LOGIN_REFUSED):
            reason: str = error.removesuffix(SESSION_LOGIN_REFUSED)
            return SESSION_LOGIN_REFUSED_TEXT.format(
                provider=reason.rsplit('. ', 1)[-1],
            )

        if error.startswith('Proxy ') and ' does not work: ' in error:
            return PROXY_FAILED_TEXT.format(reason=self.proxy_error(error))

        if error.startswith(IDENTITY_REFUSED_PREFIX):
            refusal: str = error.removeprefix(IDENTITY_REFUSED_PREFIX)
            return IDENTITY_REFUSED_TEXT.format(
                reason=refusal.rsplit('. Fix ', 1)[0],
            )

        if error.startswith('The saved proxy '):
            return PROXY_DELETED_TEXT

        system_error: re.Match[str] | None = re.fullmatch(
            SYSTEM_ERROR_PATTERN,
            error,
        )
        if system_error:
            code, words, path = system_error.groups()

            return self.save_error(OSError(int(code), words, path))

        if BROWSER_ENDED_ERROR in error:
            return self._browser_end(error)

        driver_text: str = re.sub(rf'^{DRIVER_CALL_PATTERN}', '', error.strip())

        return self.hide_command(
            next(iter(driver_text.splitlines()), 'Unknown error, see Logs.'),
        )

    def describe_check(self, check: ProxyCheck | None) -> str:
        """
        Return the last check of a proxy: 'Works · 180 ms · checked 5 min ago'.
        """
        if not check:
            return 'Not checked yet.'

        checked: str = self.ago(check.checked_at).lower()
        if not check.is_ok:
            return f'Failed: {self.proxy_error(check.error)} · {checked}'

        parts: list[str] = ['Works']
        if check.latency_ms:
            parts.append(f'{check.latency_ms} ms')
        parts.append(f'checked {checked}')
        if NetworkCatalog().is_data_center(check.geo):
            parts.append(DATA_CENTER_TEXT)

        return ' · '.join(parts)

    def describe_proxy(
        self,
        entry: ProxyEntry,
        proxy: Proxy,
        exits_text: str,
    ) -> str:
        """
        Return a proxy for a picker: 'DE  Berlin  198.51.100.1  ·  Mobile\\nsocks5://u@host:1080'.
        """
        parts: list[str] = []
        geo: GeoInfo | None = entry.check.geo if entry.check else None
        if geo and not exits_text:
            parts.append('  '.join(part for part in (geo.country_code, geo.city, geo.ip) if part))
        if entry.label:
            parts.append(entry.label)
        if not parts:
            parts.append(self.host_port(proxy))
        if exits_text:
            parts.append(exits_text)
        if entry.check and not entry.check.is_ok:
            parts.append('failed')

        return '  ·  '.join(parts) + f'\n{self.address(proxy)}'
