"""
The identity of a running browser for an HTTP client: the headers that carry it, the cookies of
the context and the proxy with its login.

curl_cffi gives a client the TLS and HTTP/2 fingerprint of Chrome and its other headers in their
order; the identity replaces the User-Agent, the Client Hints and Accept-Language with the values
the browser sends, so requests outside the browser come from the same person.
"""
import sys
from typing import Any, NamedTuple

from antidetect.constants import (
    HTTP_IDENTITY_IMPERSONATE,
    HTTP_IDENTITY_JS,
    HTTP_IDENTITY_MISSING_HINT,
    HTTP_IDENTITY_PAGE_URL,
)
from antidetect.structures import Proxy


class HttpIdentity(NamedTuple):
    """
    Headers, cookies and proxy of a browser context for an HTTP client.
    """
    headers: dict[str, str]
    cookies: list[dict[str, Any]]
    proxy: str | None
    impersonate: str = HTTP_IDENTITY_IMPERSONATE

    @classmethod
    def from_browser(
        cls,
        values: dict[str, Any],
        cookies: list[dict[str, Any]],
        proxy: Proxy | None,
    ) -> 'HttpIdentity':
        """
        Build the identity from the navigator values of a page (HTTP_IDENTITY_JS).
        """
        headers: dict[str, str] = {}
        brands: list[dict[str, str]] = values.get('brands') or []
        if brands:
            headers['sec-ch-ua'] = ', '.join(
                f'"{brand["brand"]}";v="{brand["version"]}"' for brand in brands
            )
            headers['sec-ch-ua-mobile'] = '?1' if values.get('mobile') else '?0'
            headers['sec-ch-ua-platform'] = f'"{values.get("platform", "")}"'
        headers['user-agent'] = values['userAgent']
        languages: list[str] = values.get('languages') or []
        if languages:
            headers['accept-language'] = cls.generate_accept_language(languages)

        return cls(
            headers=headers,
            cookies=cookies,
            proxy=cls.generate_proxy_url(proxy),
        )

    @staticmethod
    def generate_accept_language(languages: list[str]) -> str:
        """
        Generate Accept-Language as Chrome does: ['de-DE', 'de', 'en'] -> 'de-DE,de;q=0.9,en;q=0.8'.
        """
        parts: list[str] = languages[:1]
        for index, language in enumerate(languages[1:], start=1):
            parts.append(f'{language};q=0.{max(10 - index, 1)}')

        return ','.join(parts)

    @staticmethod
    def generate_proxy_url(proxy: Proxy | None) -> str | None:
        """
        Return the proxy with its login; names resolve on a SOCKS5 proxy, as for Chrome.
        """
        if not proxy:
            return None

        url: str = proxy.url
        if proxy.scheme == 'socks5':
            return url.replace('socks5://', 'socks5h://', 1)

        return url

    @staticmethod
    def _add_certificates(options: dict[str, Any]) -> dict[str, Any]:
        """
        Add the root certificates of certifi to the options of a session on a Mac.
        """
        import certifi
        from curl_cffi.curl import DEFAULT_CACERT

        # Workaround: curl_cffi takes the '/etc/ssl/cert.pem' of macOS. It lacks new roots, such as
        # 'SSL.com TLS ECC Root CA 2022' of https://example.com, and Chrome opens those sites.
        if sys.platform != 'darwin' or not DEFAULT_CACERT.endswith('/etc/ssl/cert.pem'):
            return options

        return {'verify': certifi.where()} | options

    def session(self, **kwargs: Any) -> Any:
        """
        Return a curl_cffi Session with the identity, needs antidetect[http].
        """
        try:
            from curl_cffi import requests

        except ImportError as error:
            raise ImportError(HTTP_IDENTITY_MISSING_HINT) from error

        session: Any = requests.Session(
            impersonate=self.impersonate,
            headers=self.headers,
            proxy=self.proxy,
            **self._add_certificates(kwargs),
        )
        self._fill_cookies(session.cookies)

        return session

    def async_session(self, **kwargs: Any) -> Any:
        """
        Return a curl_cffi AsyncSession with the identity.
        """
        try:
            from curl_cffi import requests

        except ImportError as error:
            raise ImportError(HTTP_IDENTITY_MISSING_HINT) from error

        session: Any = requests.AsyncSession(
            impersonate=self.impersonate,
            headers=self.headers,
            proxy=self.proxy,
            **self._add_certificates(kwargs),
        )
        self._fill_cookies(session.cookies)

        return session

    def _fill_cookies(self, jar: Any):
        for cookie in self.cookies:
            jar.set(
                cookie['name'],
                cookie['value'],
                domain=cookie.get('domain', ''),
                path=cookie.get('path', '/'),
                secure=bool(cookie.get('secure')),
            )


def read_identity_values(page: Any) -> dict[str, Any]:
    """
    Read the navigator values of a sync page; on a page that is not a secure context, which has
    no Client Hints, read them on a blank https page that never reaches the network.
    """
    values: dict[str, Any] = page.evaluate(HTTP_IDENTITY_JS)
    if values.get('brands'):
        return values

    blank: Any = page.context.new_page()
    try:
        blank.route(HTTP_IDENTITY_PAGE_URL, lambda route: route.fulfill(content_type='text/html'))
        blank.goto(HTTP_IDENTITY_PAGE_URL)

        return blank.evaluate(HTTP_IDENTITY_JS)

    finally:
        blank.close()


async def read_identity_values_async(page: Any) -> dict[str, Any]:
    """
    Read the navigator values of an async page, as read_identity_values does.
    """
    values: dict[str, Any] = await page.evaluate(HTTP_IDENTITY_JS)
    if values.get('brands'):
        return values

    blank: Any = await page.context.new_page()
    try:
        await blank.route(
            HTTP_IDENTITY_PAGE_URL,
            lambda route: route.fulfill(content_type='text/html'),
        )
        await blank.goto(HTTP_IDENTITY_PAGE_URL)

        return await blank.evaluate(HTTP_IDENTITY_JS)

    finally:
        await blank.close()
