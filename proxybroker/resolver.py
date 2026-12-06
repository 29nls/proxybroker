import asyncio
import ipaddress
import os.path
import socket
from collections import Counter, namedtuple

import aiodns
import aiohttp
import maxminddb
from cachetools import TTLCache

from .errors import ResolveError
from .utils import DATA_DIR, log

GeoData = namedtuple(
    "GeoData", ["code", "name", "region_code", "region_name", "city_name"]
)

_countrydb = os.path.join(DATA_DIR, "GeoLite2-Country.mmdb")
_citydb = os.path.join(DATA_DIR, "GeoLite2-City.mmdb")
_geo_db = _citydb if os.path.exists(_citydb) else _countrydb

_mmdb_reader = maxminddb.open_database(_geo_db)


class Resolver:
    """Async host resolver based on aiodns."""

    # Per-instance TTL cache; see __init__. Kept as a class-level default so
    # `Resolver._cached_hosts` introspection still works for legacy callers.
    _cached_hosts = {}

    _ip_hosts = [
        # IPv4-pinned endpoints: these answer with the IPv4 egress only.
        "https://api.ipify.org",
        "https://ipv4.icanhazip.com/",
        "https://v4.ident.me/",
        # IPv6-pinned endpoints: on a dual-stack host the judge page can show
        # either family, so both egress addresses must be known.
        "https://api6.ipify.org",
        "https://ipv6.icanhazip.com/",
        "https://v6.ident.me/",
    ]

    def __init__(self, timeout=5, loop=None, cache_ttl=300, cache_size=10000):
        self._timeout = timeout
        try:
            self._loop = loop or asyncio.get_running_loop()
        except RuntimeError:
            # No running event loop, will be set later
            self._loop = loop
        # aiodns defaults to asyncio.get_event_loop() when no loop is passed;
        # constructing it outside a running loop binds callbacks to the default
        # loop, which then closes and raises RuntimeError in the pycares
        # callback. Bind explicitly, or defer until resolve() has a loop.
        self._resolver = (
            aiodns.DNSResolver(loop=self._loop) if self._loop is not None else None
        )
        # Instance-scoped TTL cache. The upstream version used a class-level
        # dict, which leaked entries across Resolver instances and processes'
        # lifetimes and never expired stale DNS records.
        self._cached_hosts = TTLCache(maxsize=cache_size, ttl=cache_ttl)

    @staticmethod
    def host_is_ip(host):
        """Check whether a host is an IPv4 or IPv6 address literal."""
        if not host:
            return False
        try:
            ipaddress.ip_address(host)
        except (ipaddress.AddressValueError, ValueError):
            return False
        return True

    @staticmethod
    def get_ip_info(ip):
        """Return geo information about IP address.

        `code` - ISO country code
        `name` - Full name of country
        `region_code` - ISO region code
        `region_name` - Full name of region
        `city_name` - Full name of city
        """
        try:
            ipInfo = _mmdb_reader.get(ip) or {}
        except (maxminddb.errors.InvalidDatabaseError, ValueError):
            ipInfo = {}

        code, name = "--", "Unknown"
        city_name, region_code, region_name = ("Unknown",) * 3
        if "country" in ipInfo:
            code = ipInfo["country"]["iso_code"]
            name = ipInfo["country"]["names"]["en"]
        elif "continent" in ipInfo:
            code = ipInfo["continent"]["code"]
            name = ipInfo["continent"]["names"]["en"]
        if "city" in ipInfo:
            city_name = ipInfo["city"]["names"]["en"]
        if "subdivisions" in ipInfo:
            region_code = ipInfo["subdivisions"][0]["iso_code"]
            region_name = ipInfo["subdivisions"][0]["names"]["en"]
        return GeoData(code, name, region_code, region_name, city_name)

    async def get_real_ext_ips(self):
        """Return every distinct external IP the host is reachable as.

        A dual-stack host egresses over IPv6 for some destinations and IPv4 for
        others, so judge pages legitimately show either address. Callers must
        accept any of them instead of pinning one.
        """
        timeout = aiohttp.ClientTimeout(total=self._timeout)

        async def fetch(session, host):
            # Two attempts: a single transient failure must not drop a whole
            # address family, which would make every judge of that family fail.
            last = None
            for _ in range(2):
                try:
                    async with session.get(host) as resp:
                        return (await resp.text()).strip()
                except (TimeoutError, aiohttp.ClientError) as e:
                    last = e
                    await asyncio.sleep(0.2)
            raise last if last else RuntimeError(f"No answer from {host}")

        async with aiohttp.ClientSession(timeout=timeout) as session:
            tasks = [
                asyncio.create_task(fetch(session, host)) for host in self._ip_hosts
            ]
            answers = []
            try:
                for coro in asyncio.as_completed(tasks):
                    try:
                        ip = await coro
                    except (TimeoutError, aiohttp.ClientError, ValueError) as e:
                        log.debug("External IP lookup failed: %r", e)
                        continue
                    if self.host_is_ip(ip):
                        answers.append(ip)
                    else:
                        log.debug("Non-IP answer from lookup service: %r", ip)
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()

        if not answers:
            raise RuntimeError("Could not get the external IP")

        # Most-voted first, and IPv4 ahead of IPv6 at equal vote counts.
        counts = Counter(answers)
        ordered = sorted(
            counts.items(), key=lambda kv: (-kv[1], ":" in kv[0], kv[0])
        )
        ips = [ip for ip, _ in ordered]
        log.debug("Real external IPs: %s (votes: %s)", ips, dict(counts))
        return ips

    async def get_real_ext_ip(self):
        """Return the primary external IP (IPv4 preferred)."""
        return (await self.get_real_ext_ips())[0]

    async def resolve(self, host, port=80, family=None, qtype="A", logging=True):
        """Return resolving IP address(es) from host name."""
        if self.host_is_ip(host):
            return host

        cached = self._cached_hosts.get(host)
        if cached is not None:
            # A cached bare string cannot satisfy a family-qualified request.
            if not (family and isinstance(cached, str)):
                return cached

        resp = await self._resolve(host, qtype)
        if not resp:
            if logging:
                log.warning("%s: Could not resolve host" % host)
            return None

        if family:
            value = [
                {
                    "hostname": host,
                    "host": r.host,
                    "port": port,
                    "family": family,
                    "proto": socket.IPPROTO_IP,
                    "flags": socket.AI_NUMERICHOST,
                }
                for r in resp
            ]
        else:
            value = resp[0].host

        self._cached_hosts[host] = value
        if logging:
            log.debug("%s: Host resolved: %s" % (host, value))
        return value

    async def _resolve(self, host, qtype):
        resolver = self._resolver
        if resolver is None:
            resolver = self._resolver = aiodns.DNSResolver(
                loop=asyncio.get_running_loop()
            )
        try:
            async with asyncio.timeout(self._timeout):
                return await resolver.query(host, qtype)
        except (aiodns.error.DNSError, TimeoutError) as e:
            raise ResolveError from e
