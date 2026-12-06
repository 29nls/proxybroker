import asyncio
import random
from urllib.parse import urlparse

import aiohttp

from .errors import ResolveError
from .resolver import Resolver
from .utils import get_headers, log


class Judge:
    """Proxy Judge.

    Judges are validated against the real external IP, then registered so the
    checker can pick one at random per protocol.

    State lives on the instance, not the class: the previous class-level
    ``available``/``ev`` containers survived across ``Checker`` instances and
    across event loops, so a second run inherited an already-``set()`` event
    and skipped judge verification entirely.
    """

    def __init__(self, url, timeout=8, verify_ssl=False, loop=None):
        self.url = url
        self.scheme = urlparse(url).scheme.upper()
        self.host = urlparse(url).netloc
        self.path = url.split(self.host)[-1]
        self.ip = None
        self.is_working = False
        self.marks = {"via": 0, "proxy": 0}
        self.timeout = timeout
        self.verify_ssl = verify_ssl
        try:
            self._loop = loop or asyncio.get_running_loop()
        except RuntimeError:
            # No running event loop, will be set later
            self._loop = loop
        self._resolver = Resolver(loop=self._loop)

    def __repr__(self):
        """Class representation"""
        return "<Judge [%s] %s>" % (self.scheme, self.host)

    async def check(self, real_ext_ip):
        try:
            self.ip = await self._resolver.resolve(self.host)
        except ResolveError:
            return

        if self.scheme == "SMTP":
            # DNS alone does not prove the judge can validate CONNECT:25.
            # Keep it unverified until a real SMTP handshake probe exists.
            return

        # Accept any of our external addresses: a dual-stack host may reach this
        # judge over IPv4 or IPv6 depending on the route it picks.
        real_ips = (
            set(real_ext_ip)
            if isinstance(real_ext_ip, (list, tuple, set, frozenset))
            else {real_ext_ip}
        )

        page = False
        headers, rv = get_headers(rv=True)
        timeout = aiohttp.ClientTimeout(total=self.timeout)
        connector = aiohttp.TCPConnector(
            ssl=self.verify_ssl, force_close=True, limit=4
        )
        try:
            async with (
                aiohttp.ClientSession(
                    connector=connector, timeout=timeout
                ) as session,
                session.get(
                    url=self.url, headers=headers, allow_redirects=False
                ) as resp,
            ):
                page = await resp.text()
        except (TimeoutError, aiohttp.ClientError) as e:
            log.debug("%s is failed. Error: %r;" % (self, e))
            return

        page = page.lower()
        ip_on_page = any(ip in page for ip in real_ips if ip)

        if resp.status == 200 and ip_on_page and rv in page:
            self.marks["via"] = page.count("via")
            self.marks["proxy"] = page.count("proxy")
            self.is_working = True
            log.debug("%s is verified" % self)
        else:
            log.debug(
                f"{self} is failed. HTTP status code: {resp.status}; "
                f"Real IP on page: {ip_on_page}; Version: {rv in page}; "
                f"Response: {page}"
            )


class JudgePool:
    """Per-Checker registry of verified judges.

    Replaces the old class-level ``Judge.available`` / ``Judge.ev`` globals.
    """

    SCHEMES = ("HTTP", "HTTPS", "SMTP")

    def __init__(self):
        self.available = {scheme: [] for scheme in self.SCHEMES}

    def clear(self):
        for scheme in self.SCHEMES:
            self.available[scheme].clear()

    def add(self, judge):
        self.available[judge.scheme].append(judge)

    def get_random(self, proto):
        if proto == "HTTPS":
            scheme = "HTTPS"
        elif proto == "CONNECT:25":
            scheme = "SMTP"
        else:
            scheme = "HTTP"
        return random.choice(self.available[scheme])

    def has(self, scheme):
        return bool(self.available[scheme])


def get_judges(judges=None, timeout=8, verify_ssl=False):
    """Build Judge objects.

    An empty list falls back to the built-in judges, matching the documented
    contract in the public-API tests (``judges=[]`` is treated as "no
    preference", not "no judges").
    """
    judges = judges or [
        "http://httpbin.org/get?show_env",
        "https://httpbin.org/get?show_env",
        "https://httpbingo.org/get?show_env",
        "smtp://smtp.gmail.com",
        "smtp://aspmx.l.google.com",
        "http://azenv.net/",
        "http://proxyjudge.us/azenv.php",
    ]
    _judges = []
    for j in judges:
        j = j if isinstance(j, Judge) else Judge(j)
        j.timeout = timeout
        j.verify_ssl = verify_ssl
        _judges.append(j)
    return _judges
