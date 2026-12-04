import asyncio
import json
import random
import re
import warnings
from base64 import b64decode
from html import unescape
from math import sqrt
from urllib.parse import unquote, urlparse

import aiohttp

from .errors import BadStatusError
from .utils import IPPattern, IPPortPatternGlobal, get_headers, log

# Shared defaults for every provider request. A single connection pool for the
# whole process beats one ClientSession per provider per grab cycle: in serve
# mode providers are re-polled every GRAB_PAUSE seconds, which used to build and
# tear down ~50 sessions (and their connectors) per cycle.
DEFAULT_MAX_CONN = 4
DEFAULT_TIMEOUT = 20
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class Provider:
    """Proxy provider.

    Provider - a website that publish free public proxy lists.

    :param str url: Url of page where to find proxies
    :param tuple proto:
        (optional) List of the types (protocols) that may be supported
        by proxies returned by the provider. Then used as :attr:`Proxy.types`
    :param int max_conn:
        (optional) The maximum number of concurrent connections on the provider
    :param int max_tries:
        (optional) The maximum number of attempts to receive response
    :param int timeout:
        (optional) Timeout of a request in seconds
    """

    _pattern = IPPortPatternGlobal

    def __init__(
        self,
        url=None,
        proto=(),
        max_conn=DEFAULT_MAX_CONN,
        max_tries=3,
        timeout=DEFAULT_TIMEOUT,
        loop=None,
        session=None,
    ):
        if url:
            self.domain = urlparse(url).netloc
        self.url = url
        self.proto = tuple(proto) if proto else ()
        self._max_tries = max_tries
        self._timeout = timeout
        self._session = session
        self._owns_session = session is None
        self._not_modified = False
        self._cookies = {}
        self._proxies = set()
        # HTTP validators per URL, so re-polling an unchanged list costs a
        # conditional request instead of a full download.
        self._validators = {}
        # concurrent connections on the current provider
        self._sem_provider = asyncio.Semaphore(max_conn)
        try:
            self._loop = loop or asyncio.get_running_loop()
        except RuntimeError:
            # No running event loop, will be set later
            self._loop = loop

    @property
    def proxies(self):
        """Return all found proxies.

        :return:
            Set of tuples with proxy hosts, ports and types (protocols)
            that may be supported (from :attr:`.proto`).

            For example:
                {('192.168.0.1', '80', ('HTTP', 'HTTPS'), ...)}

        :rtype: set
        """
        return self._proxies

    @proxies.setter
    def proxies(self, new):
        new = [(host, port, self.proto) for host, port in new if port]
        self._proxies.update(new)

    async def get_proxies(self):
        """Receive proxies from the provider and return them.

        :return: :attr:`.proxies`
        """
        log.debug("Try to get proxies from %s" % self.domain)

        if self._session is not None and not self._session.closed:
            await self._pipe()
        else:
            async with self._session_factory() as session:
                self._session = session
                await self._pipe()
            if self._owns_session:
                self._session = None

        log.debug(
            "%d proxies received from %s: %s"
            % (len(self.proxies), self.domain, self.proxies)
        )
        return self.proxies

    def _session_factory(self):
        timeout = aiohttp.ClientTimeout(total=self._timeout * self._max_tries + 5)
        connector = aiohttp.TCPConnector(limit=DEFAULT_MAX_CONN * 4, ttl_dns_cache=300)
        return aiohttp.ClientSession(
            headers={**get_headers(), "User-Agent": USER_AGENT},
            cookies=self._cookies,
            timeout=timeout,
            connector=connector,
        )

    async def _pipe(self):
        await self._find_on_page(self.url)

    async def _find_on_pages(self, urls):
        if not urls:
            return
        tasks = []
        if not isinstance(urls[0], dict):
            urls = set(urls)
        for url in urls:
            if isinstance(url, dict):
                tasks.append(self._find_on_page(**url))
            else:
                tasks.append(self._find_on_page(url))
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _find_on_page(self, url, data=None, headers=None, method="GET"):
        page = await self.get(url, data=data, headers=headers, method=method)
        if self._not_modified:
            # 304: the list has not changed since the last poll, keep what we
            # already parsed instead of re-parsing an empty page.
            return
        oldcount = len(self.proxies)
        try:
            received = self.find_proxies(page)
        except Exception as e:
            received = []
            log.error(
                "Error when executing find_proxies."
                "Domain: %s; Error: %r" % (self.domain, e)
            )
        self.proxies = received
        added = len(self.proxies) - oldcount
        log.debug(
            "%d(%d) proxies added(received) from %s" % (added, len(received), url)
        )

    async def get(self, url, data=None, headers=None, method="GET"):
        """Fetch a page, retrying with backoff. Returns "" on failure.

        Sets :attr:`_not_modified` when the server answered 304, so callers can
        skip re-parsing without changing this method's str return contract.
        """
        page = ""
        self._not_modified = False
        for attempt in range(self._max_tries):
            page = await self._get(url, data=data, headers=headers, method=method)
            if page is None:  # 304 Not Modified
                self._not_modified = True
                return ""
            if page:
                break
            if attempt + 1 < self._max_tries:
                # Exponential backoff with jitter: hammering a dead provider
                # three times in a row only earns rate limits.
                await asyncio.sleep(min(2**attempt, 8) * (0.5 + random.random()))
        return page

    async def _get(self, url, data=None, headers=None, method="GET"):
        page = ""
        req_headers = dict(headers or {})
        cached = self._validators.get(url)
        if cached and method == "GET":
            req_headers.update(cached)
        try:
            async with (
                self._sem_provider,
                self._session.request(
                    method, url, data=data, headers=req_headers
                ) as resp,
            ):
                if resp.status == 304:
                    return None
                page = await resp.text()
                if resp.status != 200:
                    log.debug(
                        "url: %s\nheaders: %s\ncookies: %s\npage:\n%s"
                        % (url, resp.headers, resp.cookies, page)
                    )
                    raise BadStatusError("Status: %s" % resp.status)
                if method == "GET":
                    validators = {}
                    if resp.headers.get("ETag"):
                        validators["If-None-Match"] = resp.headers["ETag"]
                    if resp.headers.get("Last-Modified"):
                        validators["If-Modified-Since"] = resp.headers["Last-Modified"]
                    if validators:
                        self._validators[url] = validators
        except (
            UnicodeDecodeError,
            BadStatusError,
            TimeoutError,
            aiohttp.ClientError,
        ) as e:
            page = ""
            log.debug("%s is failed. Error: %r;" % (url, e))
        return page

    def find_proxies(self, page):
        return self._find_proxies(page)

    def _find_proxies(self, page):
        proxies = self._pattern.findall(page)
        return proxies


class Freeproxylists_com(Provider):
    domain = "freeproxylists.com"

    async def _pipe(self):
        exp = r"""href\s*=\s*['"](?P<t>[^'"]*)/(?P<uts>\d{10})[^'"]*['"]"""
        urls = [
            "http://www.freeproxylists.com/socks.html",
            "http://www.freeproxylists.com/elite.html",
            "http://www.freeproxylists.com/anonymous.html",
        ]
        pages = await asyncio.gather(*[self.get(url) for url in urls])
        params = re.findall(exp, "".join(pages))
        tpl = "http://www.freeproxylists.com/load_{}_{}.html"
        # example: http://www.freeproxylists.com/load_socks_1448724717.html
        urls = [tpl.format(t, uts) for t, uts in params]
        await self._find_on_pages(urls)


class Blogspot_com_base(Provider):
    _cookies = {"NCR": 1}

    async def _pipe(self):
        exp = r"""<a href\s*=\s*['"]([^'"]*\.\w+/\d{4}/\d{2}/[^'"#]*)['"]>"""
        pages = await asyncio.gather(
            *[self.get("http://%s/" % d) for d in self.domains]
        )
        urls = re.findall(exp, "".join(pages))
        await self._find_on_pages(urls)


class Blogspot_com(Blogspot_com_base):
    domain = "blogspot.com"
    domains = [
        "sslproxies24.blogspot.com",
        "proxyserverlist-24.blogspot.com",
        "freeschoolproxy.blogspot.com",
        "googleproxies24.blogspot.com",
    ]


class Blogspot_com_socks(Blogspot_com_base):
    domain = "blogspot.com^socks"
    domains = ["www.socks24.org"]


class Webanetlabs_net(Provider):
    domain = "webanetlabs.net"

    async def _pipe(self):
        exp = r"""href\s*=\s*['"]([^'"]*proxylist_at_[^'"]*)['"]"""
        page = await self.get("https://webanetlabs.net/publ/24")
        urls = ["https://webanetlabs.net%s" % path for path in re.findall(exp, page)]
        await self._find_on_pages(urls)


class Checkerproxy_net(Provider):
    domain = "checkerproxy.net"

    async def _pipe(self):
        exp = r"""href\s*=\s*['"](/archive/\d{4}-\d{2}-\d{2})['"]"""
        page = await self.get("https://checkerproxy.net/")
        urls = [
            "https://checkerproxy.net/api%s" % path for path in re.findall(exp, page)
        ]
        await self._find_on_pages(urls)


class Proxz_com(Provider):
    domain = "proxz.com"

    def find_proxies(self, page):
        return self._find_proxies(unquote(page))

    async def _pipe(self):
        exp = r"""href\s*=\s*['"]([^'"]?proxy_list_high_anonymous_[^'"]*)['"]"""  # noqa
        url = "http://www.proxz.com/proxy_list_high_anonymous_0.html"
        page = await self.get(url)
        urls = ["http://www.proxz.com/%s" % path for path in re.findall(exp, page)]
        urls.append(url)
        await self._find_on_pages(urls)


class Proxy_list_org(Provider):
    domain = "proxy-list.org"
    _pattern = re.compile(r"""Proxy\('([\w=]+)'\)""")

    def find_proxies(self, page):
        return [b64decode(hp).decode().split(":") for hp in self._find_proxies(page)]

    async def _pipe(self):
        exp = r"""href\s*=\s*['"]\./([^'"]?index\.php\?p=\d+[^'"]*)['"]"""
        url = "http://proxy-list.org/english/index.php?p=1"
        page = await self.get(url)
        urls = [
            "http://proxy-list.org/english/%s" % path for path in re.findall(exp, page)
        ]
        urls.append(url)
        await self._find_on_pages(urls)


class Aliveproxy_com(Provider):
    # more: http://www.aliveproxy.com/socks-list/socks5.aspx/United_States-us
    domain = "aliveproxy.com"

    async def _pipe(self):
        paths = [
            "socks5-list",
            "high-anonymity-proxy-list",
            "anonymous-proxy-list",
            "fastest-proxies",
            "us-proxy-list",
            "gb-proxy-list",
            "fr-proxy-list",
            "de-proxy-list",
            "jp-proxy-list",
            "ca-proxy-list",
            "ru-proxy-list",
            "proxy-list-port-80",
            "proxy-list-port-81",
            "proxy-list-port-3128",
            "proxy-list-port-8000",
            "proxy-list-port-8080",
        ]
        urls = ["http://www.aliveproxy.com/%s/" % path for path in paths]
        await self._find_on_pages(urls)


class Maxiproxies_com(Provider):
    domain = "maxiproxies.com"

    async def _pipe(self):
        exp = r"""<a href\s*=\s*['"]([^'"]*example[^'"#]*)['"]>"""
        page = await self.get("http://maxiproxies.com/category/proxy-lists/")
        urls = re.findall(exp, page)
        await self._find_on_pages(urls)


class _50kproxies_com(Provider):
    domain = "50kproxies.com"

    async def _pipe(self):
        exp = r"""<a href\s*=\s*['"]([^'"]*-proxy-list-[^'"#]*)['"]>"""
        page = await self.get("http://50kproxies.com/category/proxy-list/")
        urls = re.findall(exp, page)
        await self._find_on_pages(urls)


class Proxylist_me(Provider):
    domain = "proxylist.me"

    async def _pipe(self):
        exp = r"""href\s*=\s*['"][^'"]*/?page=(\d+)['"]"""
        page = await self.get("https://proxylist.me/")
        lastId = max([int(n) for n in re.findall(exp, page)])
        urls = ["https://proxylist.me/?page=%d" % n for n in range(lastId)]
        await self._find_on_pages(urls)


class Foxtools_ru(Provider):
    domain = "foxtools.ru"

    async def _pipe(self):
        urls = ["http://api.foxtools.ru/v2/Proxy.txt?page=%d" % n for n in range(1, 6)]
        await self._find_on_pages(urls)


class Gatherproxy_com(Provider):
    domain = "gatherproxy.com"
    _pattern_h = re.compile(
        r"""(?P<ip>(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?))"""  # noqa
        r"""(?=.*?(?:(?:(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?))|'(?P<port>[\d\w]+)'))""",  # noqa
        flags=re.DOTALL,
    )

    def find_proxies(self, page):
        # if 'gp.dep' in page:
        #     proxies = self._pattern_h.findall(page)  # for http(s)
        #     proxies = [(host, str(int(port, 16)))
        #                for host, port in proxies if port]
        # else:
        #     proxies = self._find_proxies(page)  # for socks
        return [
            (host, str(int(port, 16)))
            for host, port in self._pattern_h.findall(page)
            if port
        ]

    async def _pipe(self):
        url = "http://www.gatherproxy.com/proxylist/anonymity/"
        expNumPages = r'href="#(\d+)"'
        method = "POST"
        # hdrs = {'Content-Type': 'application/x-www-form-urlencoded'}
        urls = []
        for t in ["anonymous", "elite"]:
            data = {"Type": t, "PageIdx": 1}
            page = await self.get(url, data=data, method=method)
            if not page:
                continue
            lastPageId = max([int(n) for n in re.findall(expNumPages, page)])
            urls = [
                {"url": url, "data": {"Type": t, "PageIdx": pid}, "method": method}
                for pid in range(1, lastPageId + 1)
            ]
        # urls.append({'url': 'http://www.gatherproxy.com/sockslist/',
        #              'method': method})
        await self._find_on_pages(urls)


class Gatherproxy_com_socks(Provider):
    domain = "gatherproxy.com^socks"

    async def _pipe(self):
        urls = [{"url": "http://www.gatherproxy.com/sockslist/", "method": "POST"}]
        await self._find_on_pages(urls)


class Tools_rosinstrument_com_base(Provider):
    # more: http://tools.rosinstrument.com/cgi-bin/
    #       sps.pl?pattern=month-1&max=50&nskip=0&file=proxlog.csv
    domain = "tools.rosinstrument.com"
    sqrtPattern = re.compile(r"""sqrt\((\d+)\)""")
    bodyPattern = re.compile(r"""hideTxt\(\n*'(.*)'\);""")
    _pattern = re.compile(
        r"""(?:(?P<domainOrIP>(?:[a-z0-9\-.]+\.[a-z]{2,6})|"""
        r"""(?:(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}"""
        r"""(?:25[0-5]|2[0-4]\d|[01]?\d\d?))))(?=.*?(?:(?:"""
        r"""[a-z0-9\-.]+\.[a-z]{2,6})|(?:(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)"""
        r"""\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?))|(?P<port>\d{2,5})))""",
        flags=re.DOTALL,
    )

    def find_proxies(self, page):
        x = self.sqrtPattern.findall(page)
        if not x:
            return []
        x = round(sqrt(float(x[0])))
        hiddenBody = self.bodyPattern.findall(page)[0]
        hiddenBody = unquote(hiddenBody)
        toCharCodes = [
            ord(char) ^ (x if i % 2 else 0) for i, char in enumerate(hiddenBody)
        ]
        fromCharCodes = "".join([chr(n) for n in toCharCodes])
        page = unescape(fromCharCodes)
        return self._find_proxies(page)


class Tools_rosinstrument_com(Tools_rosinstrument_com_base):
    domain = "tools.rosinstrument.com"

    async def _pipe(self):
        tpl = "http://tools.rosinstrument.com/raw_free_db.htm?%d&t=%d"
        urls = [tpl % (pid, t) for pid in range(51) for t in range(1, 3)]
        await self._find_on_pages(urls)


class Tools_rosinstrument_com_socks(Tools_rosinstrument_com_base):
    domain = "tools.rosinstrument.com^socks"

    async def _pipe(self):
        tpl = "http://tools.rosinstrument.com/raw_free_db.htm?%d&t=3"
        urls = [tpl % pid for pid in range(51)]
        await self._find_on_pages(urls)


class Xseo_in(Provider):
    domain = "xseo.in"
    charEqNum = {}

    def char_js_port_to_num(self, matchobj):
        chars = matchobj.groups()[0]
        num = "".join([self.charEqNum[ch] for ch in chars if ch != "+"])
        return num

    def find_proxies(self, page):
        expPortOnJS = r'\(""\+(?P<chars>[a-z+]+)\)'
        expCharNum = r"\b(?P<char>[a-z])=(?P<num>\d);"
        self.charEqNum = {char: i for char, i in re.findall(expCharNum, page)}
        page = re.sub(expPortOnJS, self.char_js_port_to_num, page)
        return self._find_proxies(page)

    async def _pipe(self):
        await self._find_on_page(
            url="http://xseo.in/proxylist", data={"submit": 1}, method="POST"
        )


class Nntime_com(Provider):
    domain = "nntime.com"
    charEqNum = {}
    _pattern = re.compile(
        r"""\b(?P<ip>(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}"""
        r"""(?:25[0-5]|2[0-4]\d|[01]?\d\d?))(?=.*?(?:(?:(?:(?:25"""
        r"""[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)"""
        r""")|(?P<port>\d{2,5})))""",
        flags=re.DOTALL,
    )

    def char_js_port_to_num(self, matchobj):
        chars = matchobj.groups()[0]
        num = "".join([self.charEqNum[ch] for ch in chars if ch != "+"])
        return num

    def find_proxies(self, page):
        expPortOnJS = r'\(":"\+(?P<chars>[a-z+]+)\)'
        expCharNum = r"\b(?P<char>[a-z])=(?P<num>\d);"
        self.charEqNum = {char: i for char, i in re.findall(expCharNum, page)}
        page = re.sub(expPortOnJS, self.char_js_port_to_num, page)
        return self._find_proxies(page)

    async def _pipe(self):
        tpl = "http://www.nntime.com/proxy-updated-{:02}.htm"
        urls = [tpl.format(n) for n in range(1, 31)]
        await self._find_on_pages(urls)


class Proxynova_com(Provider):
    domain = "proxynova.com"

    async def _pipe(self):
        expCountries = r'"([a-z]{2})"'
        page = await self.get("https://www.proxynova.com/proxy-server-list/")
        tpl = "https://www.proxynova.com/proxy-server-list/country-%s/"
        urls = [
            tpl % isoCode
            for isoCode in re.findall(expCountries, page)
            if isoCode != "en"
        ]
        await self._find_on_pages(urls)


class Spys_ru(Provider):
    domain = "spys.ru"
    charEqNum = {}

    def char_js_port_to_num(self, matchobj):
        chars = matchobj.groups()[0].split("+")
        # ex: '+(i9w3m3^k1y5)+(g7g7g7^v2e5)+(d4r8o5^i9u1)+(y5c3e5^t0z6)'
        # => ['', '(i9w3m3^k1y5)', '(g7g7g7^v2e5)',
        #     '(d4r8o5^i9u1)', '(y5c3e5^t0z6)']
        # => ['i9w3m3', 'k1y5'] => int^int
        num = ""
        for numOfChars in chars[1:]:  # first - is ''
            var1, var2 = numOfChars.strip("()").split("^")
            digit = self.charEqNum[var1] ^ self.charEqNum[var2]
            num += str(digit)
        return num

    def find_proxies(self, page):
        expPortOnJS = r"(?P<js_port_code>(?:\+\([a-z0-9^+]+\))+)"
        # expCharNum = r'\b(?P<char>[a-z\d]+)=(?P<num>[a-z\d\^]+);'
        expCharNum = r"[>;]{1}(?P<char>[a-z\d]{4,})=(?P<num>[a-z\d\^]+)"
        # self.charEqNum = {
        #     char: i for char, i in re.findall(expCharNum, page)}
        res = re.findall(expCharNum, page)
        for char, num in res:
            if "^" in num:
                digit, tochar = num.split("^")
                num = int(digit) ^ self.charEqNum[tochar]
            self.charEqNum[char] = int(num)
        page = re.sub(expPortOnJS, self.char_js_port_to_num, page)
        return self._find_proxies(page)

    async def _pipe(self):
        expSession = r"'([a-z0-9]{32})'"
        url = "http://spys.one/proxies/"
        page = await self.get(url)
        sessionId = re.findall(expSession, page)[0]
        data = {
            "xf0": sessionId,  # session id
            "xpp": 3,  # 3 - 200 proxies on page
            "xf1": None,
        }  # 1 = ANM & HIA; 3 = ANM; 4 = HIA
        method = "POST"
        urls = [
            {"url": url, "data": {**data, "xf1": lvl}, "method": method}
            for lvl in [3, 4]
        ]
        await self._find_on_pages(urls)
        # expCountries = r'>([A-Z]{2})<'
        # url = 'http://spys.ru/proxys/'
        # page = await self.get(url)
        # links = ['http://spys.ru/proxys/%s/' %
        #          isoCode for isoCode in re.findall(expCountries, page)]


class My_proxy_com(Provider):
    domain = "my-proxy.com"

    async def _pipe(self):
        exp = r"""href\s*=\s*['"]([^'"]?free-[^'"]*)['"]"""
        url = "https://www.my-proxy.com/free-proxy-list.html"
        page = await self.get(url)
        urls = ["https://www.my-proxy.com/%s" % path for path in re.findall(exp, page)]
        urls.append(url)
        await self._find_on_pages(urls)


class Free_proxy_cz(Provider):
    domain = "free-proxy.cz"
    _pattern = re.compile(r"""decode\("([\w=]+)".*?\("([\w=]+)"\)""", flags=re.DOTALL)

    def find_proxies(self, page):
        return [
            (b64decode(h).decode(), b64decode(p).decode())
            for h, p in self._find_proxies(page)
        ]

    async def _pipe(self):
        tpl = "http://free-proxy.cz/en/proxylist/main/date/%d"
        urls = [tpl % n for n in range(1, 15)]
        await self._find_on_pages(urls)
        # _urls = []
        # for url in urls:
        #     if len(_urls) == 15:
        #         await self._find_on_pages(_urls)
        #         print('sleeping on 61 sec')
        #         await asyncio.sleep(61)
        #         _urls = []
        #     _urls.append(url)
        # =========
        # expNumPages = r'href="/en/proxylist/main/(\d+)"'
        # page = await self.get('http://free-proxy.cz/en/')
        # if not page:
        #     return
        # lastPageId = max([int(n) for n in re.findall(expNumPages, page)])
        # tpl = 'http://free-proxy.cz/en/proxylist/main/date/%d'
        # urls = [tpl % pid for pid in range(1, lastPageId+1)]
        # _urls = []
        # for url in urls:
        #     if len(_urls) == 15:
        #         await self._find_on_pages(_urls)
        #         print('sleeping on 61 sec')
        #         await asyncio.sleep(61)
        #         _urls = []
        #     _urls.append(url)


class Proxyb_net(Provider):
    domain = "proxyb.net"
    _port_pattern_b64 = re.compile(r"stats\('([\w=]+)'\)")
    _port_pattern = re.compile(r"':(\d+)'")

    def find_proxies(self, page):
        if not page:
            return []
        _hosts, _ports = page.split('","ports":"')
        hosts, ports = [], []
        for host in _hosts.split("</tr><tr>"):  # noqa: W605
            host = IPPattern.findall(host)
            if not host:
                continue
            hosts.append(host[0])
        ports = [
            self._port_pattern.findall(b64decode(port).decode())[0]
            for port in self._port_pattern_b64.findall(_ports)
        ]
        return [(host, port) for host, port in zip(hosts, ports)]

    async def _pipe(self):
        url = "http://proxyb.net/ajax.php"
        method = "POST"
        data = {
            "action": "getProxy",
            "p": 0,
            "page": "/anonimnye_proksi_besplatno.html",
        }
        hdrs = {"X-Requested-With": "XMLHttpRequest"}
        urls = [
            {"url": url, "data": {**data, "p": p}, "method": method, "headers": hdrs}
            for p in range(0, 151)
        ]
        await self._find_on_pages(urls)


class Proxylistplus_com(Provider):
    domain = "list.proxylistplus.com"

    async def _pipe(self):
        names = ["Fresh-HTTP-Proxy", "SSL", "Socks"]
        urls = [
            "http://list.proxylistplus.com/%s-List-%d" % (i, n)
            for i in names
            for n in range(1, 7)
        ]
        await self._find_on_pages(urls)


class Proxylist_download(Provider):
    domain = "www.proxy-list.download"

    async def _pipe(self):
        urls = [
            "https://www.proxy-list.download/api/v1/get?type=http",
            "https://www.proxy-list.download/api/v1/get?type=https",
            "https://www.proxy-list.download/api/v1/get?type=socks4",
            "https://www.proxy-list.download/api/v1/get?type=socks5",
        ]
        await self._find_on_pages(urls)


class Geonode_com(Provider):
    """GeoNode free-proxy API (JSON).

    Returns host/port pairs directly, so no HTML scraping is involved.
    """

    domain = "proxylist.geonode.com"

    async def _pipe(self):
        urls = [
            "https://proxylist.geonode.com/api/proxy-list"
            "?limit=500&page=%d&sort_by=lastChecked&sort_type=desc" % page
            for page in (1, 2)
        ]
        await self._find_on_pages(urls)

    def find_proxies(self, page):
        try:
            payload = json.loads(page)
        except ValueError:
            return []
        return [
            (item["ip"], item["port"])
            for item in payload.get("data", [])
            if item.get("ip") and item.get("port")
        ]


class ProxyProvider(Provider):
    def __init__(self, *args, **kwargs):
        warnings.warn(
            "`ProxyProvider` is deprecated, use `Provider` instead.",
            DeprecationWarning,
            stacklevel=2,
        )
        super().__init__(*args, **kwargs)


PROVIDERS = [
    # --- GitHub-hosted plain-text lists: the most reliable class of source.
    # They need no scraping, survive CDN edge caching, and are updated hourly.
    Provider(
        url="https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/all/data.txt",
        proto=("HTTP", "HTTPS", "SOCKS4", "SOCKS5"),
    ),
    Provider(
        url="https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/http.txt",
        proto=("HTTP", "CONNECT:80", "HTTPS", "CONNECT:25"),
    ),
    Provider(
        url="https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/socks4.txt",
        proto=("SOCKS4",),
    ),
    Provider(
        url="https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/socks5.txt",
        proto=("SOCKS5",),
    ),
    Provider(
        url="https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/http.txt",
        proto=("HTTP", "CONNECT:80", "HTTPS", "CONNECT:25"),
    ),
    Provider(
        url="https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/socks4.txt",
        proto=("SOCKS4",),
    ),
    Provider(
        url="https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/socks5.txt",
        proto=("SOCKS5",),
    ),
    Provider(
        url="https://raw.githubusercontent.com/roosterkid/openproxylist/main/HTTPS_RAW.txt",
        proto=("HTTP", "CONNECT:80", "HTTPS", "CONNECT:25"),
    ),
    # --- Live JSON/plain APIs
    Provider(
        url="https://api.proxyscrape.com/v4/free-proxy-list/get"
        "?request=display_proxies&protocol=http&proxy_format=ipport&format=text",
        proto=("HTTP", "CONNECT:80", "HTTPS", "CONNECT:25"),
    ),
    Provider(
        url="https://api.proxyscrape.com/v4/free-proxy-list/get"
        "?request=display_proxies&protocol=socks4&proxy_format=ipport&format=text",
        proto=("SOCKS4",),
    ),
    Provider(
        url="https://api.proxyscrape.com/v4/free-proxy-list/get"
        "?request=display_proxies&protocol=socks5&proxy_format=ipport&format=text",
        proto=("SOCKS5",),
    ),
    Provider(
        url="https://www.proxy-list.download/api/v1/get?type=http",
        proto=("HTTP", "CONNECT:80", "HTTPS", "CONNECT:25"),
    ),
    Provider(
        url="https://www.proxy-list.download/api/v1/get?type=socks4",
        proto=("SOCKS4",),
    ),
    Provider(
        url="https://www.proxy-list.download/api/v1/get?type=socks5",
        proto=("SOCKS5",),
    ),
    Geonode_com(proto=("HTTP", "CONNECT:80", "HTTPS", "CONNECT:25")),
    # --- Scraped HTML tables (still healthy)
    Provider(
        url="https://free-proxy-list.net/",
        proto=("HTTP", "CONNECT:80", "HTTPS", "CONNECT:25"),
    ),
    Provider(
        url="https://www.sslproxies.org/",
        proto=("HTTP", "CONNECT:80", "HTTPS", "CONNECT:25"),
    ),
    Provider(url="https://socks-proxy.net/", proto=("SOCKS4", "SOCKS5")),
    Provider(
        url="https://us-proxy.org/",
        proto=("HTTP", "CONNECT:80", "HTTPS", "CONNECT:25"),
    ),
    Provider(
        url="https://freshfreeproxylist.wordpress.com/",
        proto=("HTTP", "CONNECT:80", "HTTPS", "CONNECT:25"),
    ),
    Provider(
        url="http://fineproxy.org/eng/fresh-proxies/",
        proto=("HTTP", "CONNECT:80", "HTTPS", "CONNECT:25"),
    ),
    Provider(
        url="http://www.httptunnel.ge/ProxyListForFree.aspx",
        proto=("HTTP", "CONNECT:80", "HTTPS", "CONNECT:25"),
    ),
    My_proxy_com(max_conn=2),
    Spys_ru(proto=("HTTP", "CONNECT:80", "HTTPS", "CONNECT:25")),
    Proxylistplus_com(proto=("HTTP", "CONNECT:80", "HTTPS", "CONNECT:25")),
    Webanetlabs_net(),
]

# Providers kept in the codebase but no longer polled by default. Each one was
# probed on 2026-12-04 and failed: dead host, 403/410/521, or zero parseable
# proxies. Restore by listing it explicitly via `providers=[...]`.
DEAD_PROVIDERS = [
    "http://www.proxylists.net/",  # timeout
    "http://ipaddress.com/proxy-list/",  # 403
    "http://proxytime.ru/http",  # 0 proxies
    "http://cn-proxy.com/",  # 0 proxies
    "https://hugeproxies.com/home/",  # connection refused
    "http://proxy.rufey.ru/",  # connection refused
    "https://geekelectronics.org/my-servisy/proxy",  # 410 Gone
    "http://pubproxy.com/api/proxy?limit=20&format=txt",  # 2 proxies, rate-limited
    "http://www.freeproxylists.com/socks.html",  # connection refused
    "http://www.gatherproxy.com/proxylist/anonymity/",  # 0 proxies (JS)
    "http://www.nntime.com/proxy-updated-01.htm",  # 0 proxies
    "http://www.aliveproxy.com/socks5-list/",  # 2 proxies
    "http://maxiproxies.com/category/proxy-lists/",  # 0 proxies
    "https://proxylist.me/",  # 0 proxies
    "http://api.foxtools.ru/v2/Proxy.txt",  # SSL error
    "http://tools.rosinstrument.com/raw_free_db.htm",  # 404
    "http://xseo.in/proxylist",  # 0 proxies
    "https://checkerproxy.net/",  # API changed
    "http://50kproxies.com/category/proxy-list/",  # 0 proxies
    "http://proxyb.net/ajax.php",  # connection refused
    "http://free-proxy.cz/en/proxylist/main/date/1",  # timeout
    "http://proxy-list.org/english/index.php?p=1",  # 0 proxies
]
