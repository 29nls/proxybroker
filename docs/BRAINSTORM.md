# ProxyBroker2 — Modernization Decision Record

## Starting state

- Public surface preserved: CLI `find|grab|serve|update-geo`, flags, JSON keys in `Proxy.as_json`, `Broker`/`Checker`/`Server` constructor signatures, exit semantics.
- Green baseline: `.venv/bin/python -m pytest -q` → `132 passed` after pinning `pytest 8.3.5`, `pytest-asyncio 0.26.0`, `pytest-mock 3.14.0`. Unpinned pytest 9 removed the `event_loop` fixture and produced `18 failed / 14 errors`.
- Local `main` is at `origin/main` (no unpushed commits before this work).

## Ideas assessed

| Idea | Impact | Effort | Decision | Reason if not chosen |
| --- | --- | --- | --- | --- |
| Pin test dependencies | Unblocks all verification | trivial | Adopt | — |
| Replace dead proxy providers with probe-verified sources | Restores finder | medium | Adopt | — |
| Shared `aiohttp.ClientSession` + connector per `Provider` | Cuts 50+ sessions per serve tick | low | Adopt | — |
| Retry with exponential backoff + jitter | Avoids hammering flaky sources | low | Adopt | — |
| Conditional requests (`If-None-Match` / `If-Modified-Since`) | Cheap re-poll | low | Adopt | — |
| IPv6 literal support in `Resolver.host_is_ip` | Removes latent TODO | low | Adopt | — |
| Per-instance TTL DNS cache (`cachetools.TTLCache`) | Stops unbounded class-level leak | low | Adopt | — |
| Collect **all** external IPs, per-family pinned endpoints, retry each | Fixes judge verification on dual-stack hosts | medium | Adopt | — |
| `JudgePool` per `Checker` (replace class-level `available`/`ev`) | Stops cross-instance state bleed | medium | Adopt | — |
| Verify judges concurrently, add working ones to pool | Removes fixed startup wait | low | Adopt | — |
| `Proxy.__lt__` by priority | Heap no longer crashes on ties | trivial | Adopt | — |
| Rank pool by `(error_rate, avg_resp_time)` via `Proxy.priority` | Avoids fast-but-broken proxies | low | Adopt | — |
| Wire CLI `--strategy` into `Server`/`ProxyPool` (`best`, `fastest`, `random`) | Flag was dead | low | Adopt | — |
| Probe a proxy's protocols in parallel within one `Proxy` | — | — | Reject | One socket (`_reader`/`_writer`) per Proxy; concurrent probes overwrite each other. Parallelism stays at provider/judge level. |
| Add auth + `/metrics` to `serve` | Would close real ops gap | high | Defer | Needs a decision on deployment/bind policy; additive API change, no current consumer. |
| Batch DNSBL lookups | Fewer queries | medium | Defer | Needs measurement of current false-positive rate first. |
| Full `py.typed` + mypy CI | Type safety | medium | Defer | Repo has no type CI; adding it now would broaden the diff. |
| `TaskGroup` for provider fan-out | Cleaner cancellation | low | Defer | Current `gather(..., return_exceptions=True)` is verified; swap after the behavior tests land. |
| Replace `update_geoip_db` source | GeoIP DB currently stale | medium | Defer | Requires MaxMind license key / mirror decision. |

## Principles applied

- Additive changes only; legacy names, scores, and exit semantics preserved.
- Thresholds and strategies validated at construction (`ProxyPool` raises on unknown strategy).
- New knobs wired end-to-end: CLI `--strategy` → `cli.py` → `Broker.serve` kwargs → `Server` → `ProxyPool` → tests.
- Dual-stack correctness: judge verification accepts any external IP; IPv6 parsing normalized in `get_all_ip`.
- Compatibility gate: full baseline suite plus new regression tests must stay green.

## Deliberate non-changes

- `Proxy.connect()` still opens one connection per request; keep-alive in `serve` mode is deferred (needs lifecycle tests).
- Provider registry still uses `asyncio.gather`, not `TaskGroup`.
- `DNSBL` stays one-host-per-query.
- Episode/incident details from live probes stay out of code comments; only mechanisms are documented.

## Verification

```text
.venv/bin/python -m pytest -q
  → 138 passed (132 baseline + 6 new modernization regressions)
.venv/bin/python -m pytest -q tests/test_modernization.py
  → 6 passed
python -m proxybroker --help  → find|grab|serve|update-geo, --strategy present
proxybroker --timeout 6 --max-conn 120 find --types HTTP --limit 5
  → 5 working HTTP proxies (High/Anonymous/Transparent)
proxybroker --timeout 6 --max-conn 100 find --types SOCKS5 --limit 3
  → 3 working SOCKS5 proxies
judge direct check: 5/5 verified (HTTP + HTTPS); HTTPS pool: 2 judges
TLS CONNECT→start_tls verified manually through 98.81.204.137:9459
```

## Files changed

`pyproject.toml`, `proxybroker/{api,checker,judge,providers,proxy,resolver,server,utils}.py`,
`tests/test_modernization.py`, `docs/BRAINSTORM.md`.
