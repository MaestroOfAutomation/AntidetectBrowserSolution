import errno
import functools
import re
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from pathlib import Path

from antidetect.ai.structures import StartPlan
from antidetect.constants import OWN_IP_THROWAWAY_TEXT, SESSION_LOGIN_REFUSED
from antidetect.gui.constants import (
    AMOUNT_PATTERN,
    BROWSER_ENDED_ERROR,
    BROWSER_ENDED_TEXT,
    BROWSER_ENDED_WORDS_TEXT,
    BROWSER_OUTPUT_PATTERN,
    DATA_CENTER_TEXT,
    DISK_FULL_TEXT,
    DRIVER_CALL_PATTERN,
    GPU_COMMON_PATTERN,
    IDENTITY_REFUSED_PREFIX,
    IDENTITY_REFUSED_TEXT,
    LONG_MONTH_TITLES,
    MODEL_ADVICE_STARTS,
    MONTH_TITLES,
    NEAR_DAY_TITLE_BY_SHIFT,
    NO_PROXY_FORBIDDEN_TEXT,
    PROXY_DELETED_TEXT,
    PROXY_FAILED_TEXT,
    PROXY_LOGIN_CODE_PATTERN,
    SESSION_LOGIN_REFUSED_TEXT,
    SYSTEM_ERROR_PATTERN,
    WEEK_DAY_TITLES,
    WHOLE_DAY_TEXT,
)
from antidetect.gui.language import LANGUAGE, say, say_decimal, say_finished
from antidetect.gui.structures import Amount
from antidetect.network import NetworkCatalog
from antidetect.structures import (
    GeoInfo,
    Proxy,
    ProxyCheck,
    ProxyEntry,
    SiteLogin,
    utc_now,
)
from antidetect.warm_up.structures import DeedCounts


class Formatter:
    """
    Texts the GUI shows for times, places, proxies and errors.
    """

    @staticmethod
    def number(count: int) -> str:
        """
        Return a number that is easy to read: 4120 -> '4,120', in Russian '4 120'.
        """
        return f'{count:,}'.replace(',', say('thousands separator|,'))

    @staticmethod
    def decimal(number: float) -> str:
        """
        Return a number with one digit after the point: 2.24 -> '2.2', in German '2,2'.
        """
        return say_decimal(f'{round(number, 1):g}')

    @staticmethod
    def lower_start(text: str) -> str:
        """
        Return a text for the middle of a sentence: 'Just now' -> 'just now'.
        """
        # German nouns keep their capital, Python makes two letters of the Turkish 'İ'.
        if not text or LANGUAGE.catalog.code == 'de':
            return text

        # 'IP', 'ABS' and the like stay as they are, and so does the name of a program.
        if text[1:2].isupper() or text.startswith('Mihomo'):
            return text

        first_letter: str = 'i' if text[0] == 'İ' else text[0].lower()

        return first_letter + text[1:]

    @staticmethod
    def upper_start(text: str) -> str:
        """
        Return a text for the start of a sentence: 'today at 09:00' -> 'Today at 09:00'.
        """
        if text.startswith('i') and LANGUAGE.catalog.code == 'tr':
            return f'İ{text[1:]}'

        return text[:1].upper() + text[1:]

    @staticmethod
    def sentence(text: str) -> str:
        """
        Return a text with one full stop of the language at its end: 'No answer' -> 'No answer.'.
        """
        return f'{text.rstrip(".。")}{say("full stop|.")}'

    @staticmethod
    def sentences(texts: Iterable[str]) -> str:
        """
        Return sentences in one line, the empty ones left out: 'It is open. Close it first.'.
        """
        return LANGUAGE.join_sentences(texts)

    @staticmethod
    def column(title: str) -> str:
        """
        Return the title of a column, the program calls one without a title 'column 3'.
        """
        found: re.Match[str] | None = re.fullmatch(r'column (\d+)', title)

        return say('column {number}', number=found[1]) if found else title

    @staticmethod
    def join(parts: Iterable[str]) -> str:
        """
        Return the parts of a list in one line: '4 searches, 1 site', in Japanese with '、'.
        """
        return say('list|, ').join(parts)

    @staticmethod
    def glue(text: str) -> str:
        """
        Return a number with its word that stay in one line: '1 stopped'.
        """
        return text.replace(' ', '\u00a0')

    @staticmethod
    def visits(count: int) -> str:
        """
        Return a number of visits: '1 visit', '4,120 visits'.
        """
        return say('{number} visits', number=Formatter.number(count), count=count)

    @staticmethod
    def deeds(counts: DeedCounts, cookie_count: int = 0) -> str:
        """
        Return what a warm-up has done: '4 searches, 1 site, 2 videos, 143 new cookies'.
        """
        count_by_text: dict[str, int] = {
            '{count} searches': counts.searches,
            '{count} sites': counts.sites,
            '{count} videos': counts.videos,
            '{count} new cookies': cookie_count,
        }

        return Formatter.join(
            say(text, count=count)
            for text, count in count_by_text.items()
            if count
        )

    @staticmethod
    def calendar_day(day: date, is_short: bool) -> str:
        """
        Return a day with its month, another year too: '18 Nov', '18 November 2025'.
        """
        month_titles: tuple[str, ...] = MONTH_TITLES if is_short else LONG_MONTH_TITLES
        month: str = say(month_titles[day.month - 1])
        if day.year == utc_now().astimezone().year:
            return say('{day} {month}', day=day.day, month=month)

        # Spanish has '18 nov 2025' and '18 de noviembre de 2025'.
        return say(
            'short month|{day} {month} {year}' if is_short else '{day} {month} {year}',
            day=day.day,
            month=month,
            year=day.year,
        )

    @staticmethod
    def age(moment: datetime) -> str:
        """
        Return the age of a moment in a narrow column: 'now', '5 min', '3 h', '18 Nov 2025'.
        """
        seconds: float = (utc_now() - moment).total_seconds()
        if seconds < 60:
            return say('now')

        if seconds < 60 * 60:  # 1 hour
            return say('{count} min', count=int(seconds // 60))

        if seconds < 60 * 60 * 24:  # 1 day
            return say('{count} h', count=int(seconds // (60 * 60)))  # 1 hour

        return Formatter.calendar_day(
            day=moment.astimezone().date(),
            is_short=True,
        )

    def ago(self, moment: datetime | None) -> str:
        """
        Return how long ago a moment was: '5 min ago', '18 Nov', '18 Nov 2025'.
        """
        if not moment:
            return say('Never')

        seconds: float = (utc_now() - moment).total_seconds()
        if seconds < 60:
            return say('Just now')

        if seconds < 60 * 60:  # 1 hour
            return say('{count} min ago', count=int(seconds // 60))

        if seconds < 60 * 60 * 24:  # 1 day
            return say('{count} h ago', count=int(seconds // (60 * 60)))  # 1 hour

        return self.age(moment)

    @staticmethod
    def day(moment: datetime) -> str:
        """
        Return the day of a moment: 'Today', 'Yesterday', '18 November', '18 November 2025'.
        """
        local_day: date = moment.astimezone().date()
        today: date = utc_now().astimezone().date()
        if local_day == today:
            return say('Today')

        if local_day == today - timedelta(days=1):
            return say('Yesterday')

        return Formatter.calendar_day(
            day=local_day,
            is_short=False,
        )

    @staticmethod
    def at(moment: datetime) -> str:
        """
        Return the day and the time of a moment: 'today at 09:00', 'Mon at 09:00', '3 Jan at 09:00'.
        """
        local_moment: datetime = moment.astimezone()
        days: int = (local_moment.date() - utc_now().astimezone().date()).days
        day: str = say(
            '{day} {month}',
            day=local_moment.day,
            month=say(MONTH_TITLES[local_moment.month - 1]),
        )
        if days in NEAR_DAY_TITLE_BY_SHIFT:
            day = say(NEAR_DAY_TITLE_BY_SHIFT[days])
        elif 1 < days < 7:
            day = say(WEEK_DAY_TITLES[local_moment.weekday()])

        return say('{day} at {time}', day=day, time=f'{local_moment:%H:%M}')

    @staticmethod
    def full_date(moment: datetime) -> str:
        """
        Return the date and the time of a moment: '23.12.2026 09:00'.
        """
        return moment.astimezone().strftime(say('date and time|%d.%m.%Y %H:%M'))

    @staticmethod
    def clock(seconds: float) -> str:
        """
        Return the time of a run as on a stopwatch: 72.4 -> '1:12', 3725 -> '1:02:05'.
        """
        minutes, second = divmod(max(int(seconds), 0), 60)
        hours, minute = divmod(minutes, 60)

        return f'{hours}:{minute:02}:{second:02}' if hours else f'{minute}:{second:02}'

    @staticmethod
    def duration(length: timedelta) -> str:
        """
        Return a length of time: 'Under 1 min', '5 min', '2 h', '2 h 10 min', '3 d 4 h'.
        """
        minutes: int = int(length.total_seconds() // 60)
        if minutes < 1:
            return say('Under 1 min')

        if minutes < 60:
            return say('{count} min', count=minutes)

        hours, minutes = divmod(minutes, 60)
        if hours < 24 and not minutes:
            return say('{hours} h', hours=hours)

        if hours < 24:
            return say('{hours} h {minutes} min', hours=hours, minutes=minutes)

        days, hours = divmod(hours, 24)
        if not hours:
            return say('{days} d', days=days)

        return say('{days} d {hours} h', days=days, hours=hours)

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

        return say('{size} GB', size=Formatter.decimal(size_mb / 1000.0))

    def about(self, seconds: float) -> str:
        """
        Return about how long something takes: 'under 1 min', 'about 5 min'.
        """
        if seconds < 60:
            return say('under 1 min')

        return say(
            'about {duration}',
            duration=self.duration(timedelta(seconds=seconds)),
        )

    def uptime(self, started_at: datetime) -> str:
        """
        Return how long a browser runs: 'Just now', '5 min', '2 h 10 min'.
        """
        length: timedelta = utc_now() - started_at
        if length < timedelta(minutes=1):
            return say('Just now')

        return self.duration(length)

    @staticmethod
    def city(place: str) -> str:
        """
        Return a place with its city first: 'DE Berlin' -> 'Berlin, DE'.
        """
        country_code, _, city = place.partition(' ')

        return ', '.join(filter(None, (city, country_code)))

    @staticmethod
    def exit_place(geo: GeoInfo) -> str:
        """
        Return where an exit is with its IP: 'Berlin, DE · 198.51.100.1'.
        """
        place: str = ', '.join(filter(None, (geo.city, geo.country_code)))

        return f'{place} · {geo.ip}'

    @staticmethod
    def place(geo: GeoInfo) -> str:
        """
        Return the country and city of a location: 'DE Berlin', in German 'Berlin, Deutschland'.
        """
        place: str = f'{geo.country_code} {geo.city or ""}'.strip()

        return LANGUAGE.catalog.name_place(place)

    def plan_days(self, plan: StartPlan) -> str:
        """
        Return the days of a plan: 'Mon, Wed, Fri', '' for every day.
        """
        week_days: list[int] = plan.week_days or plan.off_days
        if len(week_days) == len(WEEK_DAY_TITLES):
            return ''

        return self.join(
            say(WEEK_DAY_TITLES[week_day])
            for week_day in week_days
        )

    def plan(self, plan: StartPlan) -> str:
        """
        Return when a plan starts: 'Every day at 09:00', 'Every 45 min, Mon, Tue, 09:00–21:00'.
        """
        days: str = self.plan_days(plan)
        if not plan.interval_min:
            times: str = self.join(
                f'{clock_time:%H:%M}'
                for clock_time in plan.clock_times
            )
            if not days:
                return say('Every day at {times}', times=times)

            return say('{days} at {times}', days=days, times=times)

        interval: str = say('Every {count} min', count=plan.interval_min)
        if not plan.interval_min % 60:
            interval = say('Every {count} h', count=plan.interval_min // 60)
        hours: str = f'{plan.first_time:%H:%M}–{plan.last_time:%H:%M}'

        return self.join(filter(None, [
            interval,
            days,
            hours if hours != WHOLE_DAY_TEXT else '',
        ]))

    @staticmethod
    def names(names: list[str]) -> str:
        """
        Return the first names of a list: 'Shop DE, Ads US, Shop 3 and 7 more'.
        """
        first_names: str = Formatter.join(names[:3])
        if len(names) <= 3:
            return first_names

        return say('{names} and {count} more', names=first_names, count=len(names) - 3)

    @staticmethod
    def login_title(login: SiteLogin) -> str:
        """
        Return an account in words: 'ann@mail.example at shop.example'.
        """
        if not login.login:
            return login.site

        return say('{login} at {site}', login=login.login, site=login.site)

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
    def find_amount(text: str) -> Amount | None:
        """
        Find the number that a text is: '1 104 €' -> 1104.0, '7 January' -> None.
        """
        found: re.Match[str] | None = re.fullmatch(AMOUNT_PATTERN, text.strip())
        if not found:
            return None

        whole: str = re.sub(r'\D', '', found['whole'])
        number: float = float(f'{whole}.{found["part"] or 0}')

        return Amount(
            number=-number if found['sign'] else number,
            unit=(found['before'] or found['after'] or '').strip(),
        )

    @staticmethod
    def device_names(title: str) -> list[str]:
        """
        Return short names of a device: 'Windows · Laptop · Core i7-13650HX' -> ['Windows laptop'],
        'MacBook Pro 16″ · M3 Pro' -> ['MacBook Pro 16″', 'M3 Pro'].
        """
        parts: list[str] = title.split(' · ')
        if parts[1:2] == ['Desktop']:
            return [say('{system} desktop', system=parts[0])]

        if parts[1:2] == ['Laptop']:
            return [say('{system} laptop', system=parts[0])]

        # 'macOS · Mac mini · M4 · 16 GB · 2560 × 1440 display' on Windows.
        names: list[str] = [say_finished(part) for part in parts if part != 'macOS']

        return names[:2]

    @staticmethod
    @functools.cache
    def gpu(name: str) -> str:
        """
        Return the short name of a graphics card: 'NVIDIA GeForce RTX 4060 Laptop GPU' ->
        'RTX 4060', 'Mesa Intel(R) Iris(R) Xe Graphics (ADL GT2)' -> 'Iris Xe'.
        """
        return re.sub(
            GPU_COMMON_PATTERN,
            '',
            re.sub(r'\s*\([^)]*\)', '', name),
        )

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
    def device(title: str) -> str:
        """
        Return a device in the language of the window: 'Laptop · RTX 3050' -> 'Ноутбук · RTX 3050'.
        """
        return ' · '.join(say_finished(part) for part in title.split(' · '))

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
        reason: str = error.rsplit(' does not work: ', 1)[-1].strip().rstrip('.')
        reason = re.sub(PROXY_LOGIN_CODE_PATTERN, '', reason)

        return Formatter.lower_start(say_finished(reason or 'no answer'))

    @staticmethod
    def is_proxy_failure(error: str) -> bool:
        """
        Check if a start has failed at the proxy: 'Proxy http://… does not work: timeout'.
        """
        return error.startswith('Proxy ') and ' does not work: ' in error

    @staticmethod
    def error_text(error: Exception) -> str:
        """
        Return the English text of an error: "[Errno 13] Denied: '/data/.tmp-x'" -> 'Denied: /data'.
        """
        if not isinstance(error, OSError) or not error.strerror:
            return str(error)

        if error.errno == errno.ENOSPC:
            return DISK_FULL_TEXT

        folder: str = f': {Path(error.filename).parent}' if error.filename else ''

        return f'{error.strerror}{folder}'

    @staticmethod
    def save_error(error: Exception) -> str:
        """
        Return why a change is not saved, in the language of the window.
        """
        return say_finished(Formatter.error_text(error))

    @staticmethod
    def hide_advice(outcome: str) -> str:
        """
        Return an outcome without its advice: 'ok, but to look for words use find: …' -> 'ok'.
        """
        for start in MODEL_ADVICE_STARTS:
            outcome = outcome.partition(start)[0]

        return outcome

    def _browser_end(self, error: str) -> str:
        """
        Return the last words of a browser that did not open a window.
        """
        lines: list[str] = re.findall(BROWSER_OUTPUT_PATTERN, error)
        if not lines:
            return say(BROWSER_ENDED_TEXT)

        words: str = self.cut(text=lines[-1], limit=160).rstrip('.')

        return say(BROWSER_ENDED_WORDS_TEXT, words=words)

    def start_error(self, error: str) -> str:
        """
        Return why a profile did not start and what to do about its proxy, empty when it did.
        """
        if not error:
            return ''

        if error.endswith(SESSION_LOGIN_REFUSED):
            reason: str = error.removesuffix(SESSION_LOGIN_REFUSED)
            return say(SESSION_LOGIN_REFUSED_TEXT, provider=reason.rsplit('. ', 1)[-1])

        if self.is_proxy_failure(error):
            return say(PROXY_FAILED_TEXT, reason=self.proxy_error(error))

        if error.startswith(IDENTITY_REFUSED_PREFIX):
            refusal: str = error.removeprefix(IDENTITY_REFUSED_PREFIX)
            return say(IDENTITY_REFUSED_TEXT, reason=refusal.rsplit('. Fix ', 1)[0])

        if error.startswith('The saved proxy '):
            return say(PROXY_DELETED_TEXT)

        if error == OWN_IP_THROWAWAY_TEXT:
            return say(NO_PROXY_FORBIDDEN_TEXT)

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

        first_line: str = next(
            iter(driver_text.splitlines()),
            'Unknown error, see Logs under ABS.',
        )

        return say_finished(first_line)

    def describe_check(self, check: ProxyCheck | None) -> str:
        """
        Return the last check of a proxy: 'Works · 180 ms · checked 5 min ago'.
        """
        if not check:
            return say('Not checked yet.')

        ago: str = self.lower_start(self.ago(check.checked_at))
        if not check.is_ok:
            return say(
                'Failed: {reason} · {ago}',
                reason=self.proxy_error(check.error),
                ago=ago,
            )

        parts: list[str] = [say('Works')]
        if check.latency_ms:
            parts.append(say('{latency_ms} ms', latency_ms=check.latency_ms))
        parts.append(say('checked {ago}', ago=ago))
        if NetworkCatalog().is_data_center(check.geo):
            parts.append(say(DATA_CENTER_TEXT))

        return ' · '.join(parts)

    def describe_proxy(
        self,
        entry: ProxyEntry,
        proxy: Proxy,
        exits_text: str,
    ) -> str:
        """
        Return a proxy for a picker: 'Berlin, DE · 198.51.100.1 · Mobile\\nsocks5://u@host:1080'.
        """
        parts: list[str] = []
        geo: GeoInfo | None = entry.check.geo if entry.check else None
        if geo and not exits_text:
            parts.append(self.exit_place(geo))
        if entry.label:
            parts.append(entry.label)
        if not parts:
            parts.append(self.host_port(proxy))
        if exits_text:
            parts.append(exits_text)
        if entry.check and not entry.check.is_ok:
            parts.append(say('failed'))

        return ' · '.join(parts) + f'\n{self.address(proxy)}'
