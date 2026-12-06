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

## Open decisions — blocking the next phase

Asked on 2026-12-04; no answer received. These stay **undecided**, not assumed.

1. **Role** — internal production service, local research CLI, public library, or throwaway experiment? Determines auth, SLO, compat, and coverage requirements.
2. **Consumers of `serve`** — name the actual systems and the cost of one day of downtime.
3. **Definition of "production-ready"** — which evidence must exist before the README claim is kept (CI, coverage number, soak test, incident runbook)?
4. **Sensitive traffic** — does traffic through this proxy carry accounts, tokens, payments, or personal data? Determines threat model for `Host: proxycontrol` and unauthenticated pool mutation.
5. **HTTPS** — invest in private/paid sources, keep trying free sources, drop the claim, or defer? Current state: working judges/TLS, near-zero discovery.
6. **Fork identity** — keep drop-in compatibility with `bluet/proxybroker2` or make a clean break with fork-owned metadata/version?
7. **README claims** — prove "100% coverage / zero critical bugs", delete them, or leave them? No CI exists in this fork.
8. **Time budget & cut line** — what is explicitly **not** being built in the next milestone?

## Owner decisions — 2026-12-05

Owner: `eksperimen, serve, terserah anda, tidak, coba freesource, versi sendiri, buktikan, tida tau, andyng tentukan`.

| # | Decision | Consequence |
|---|---|---|
| 1 | Role = **eksperimen** | Drop production claims. No SLO/auth work. |
| 2 | `serve` is the exercised surface | Keep loopback default; document control plane as experimental. |
| 3 | "Production-ready" definition = agent's call | Define experimental bar: green CI, measured coverage, honest README. |
| 4 | No sensitive traffic | Threat model stays local; skip auth/metrics. |
| 5 | HTTPS = **coba freesource** | Root-cause why HTTPS discovery yields zero; retry free sources only. |
| 6 | Fork identity = **versi sendiri** | Repo metadata/version point to `29nls/proxybroker`. |
| 7 | README claims = **buktikan** | Install `pytest-cov`, publish measured number, add CI. |
| 8 | Cut line = **agent decides** | Skip auth, metrics, DNSBL batch, `py.typed`, TaskGroup rewrite, geoip replacement. Document geoip as known broken. |

All eight decisions are resolved; the open-decision list above is historical.

## Evidence after owner decisions

### HTTPS free-source root cause

- Judge verification itself is healthy: direct `Checker` with `real_ext_ip` set gave `2` HTTPS judges and `2` HTTP judges; TLS CONNECT through a known-good proxy succeeded (`98.81.204.137:9459`).
- `Broker.find(types=["HTTPS"], data=...)` had a race: `_load()` finished fast and called `_done()`, which cancelled the still-running `check_judges()` task. Proxy checks therefore started against an empty pool.
- Fix: `_push_to_check()` waits on `self._judges_ready`; `check_judges()` runs as `self._judge_task`, excluded from `_done()` cancellation and cancelled only by `stop()`. Regression test: `test_data_proxies_wait_for_judges`.
- After the fix, the remaining failure is upstream source quality, not local code: 900 proxies from six live free sources (proxifly HTTPS/HTTP/SOCKS5, monosans, speedx, proxyscrape) → `0` working HTTPS. `curl -x http://84.17.47.150:9002 https://httpbingo.org/get` → `Proxy CONNECT aborted`. Same for `138.199.35.213:9002` and `45.114.142.178:443`.
- Cut line: free-source HTTPS discovery stays unsupported until a CONNECT-capable source is supplied. No paid/private source work.

### Verification and claims

- `pytest --cov=proxybroker`: previous `139 passed`, `2023` statements, `1038` missed → **49%**; after serve/CLI/CONNECT tests `148 passed`, `2031` statements, `577` missed → **72%**. Per-file after follow-up: `cli.py 94%`, `server.py 64%`, `checker.py 71%`, `providers.py 52%`, `api.py 69%`.
- CI added at `.github/workflows/tests.yml` (Python 3.10–3.13 + coverage job). Badge points at `29nls/proxybroker`.
- Fork metadata: `pyproject.toml` version `2.1.0.dev0`, repository/homepage `29nls/proxybroker`, classifier `Alpha`.
- README production/coverage claims removed; measured numbers replace them. `update-geo` now fails fast as unsupported (retired MaxMind URL); roadmap marker rewritten as "not implemented".
- `serve` control plane (`Host: proxycontrol`, no auth, CORS `*`) remains experimental; default bind is loopback and CLI refuses non-loopback hosts unless `--allow-remote` is passed.

### `serve` exercise (loopback)

Command: `.venv/bin/python -m proxybroker --log DEBUG serve --host 127.0.0.1 --port 18082 --types HTTP --data /tmp/pb_serve.txt --limit 1 --min-queue 1 --max-tries 2`

- `GET http://proxycontrol/api/remove/103.227.187.241:6090` via the local server → `HTTP/1.1 204 No Content`. Control API only works when curl uses the proxy (`-x`) and the absolute `http://proxycontrol/...` URL; a direct request with a Host override is treated as a normal upstream request.
- `curl -x http://127.0.0.1:18082 http://httpbingo.org/get` → `HTTP 200` with JSON body; upstream chosen `82.152.163.180:80`.
- `CONNECT httpbingo.org:443` (HTTPS) through the same HTTP-only pool → `Proxy CONNECT aborted`, then `Server is stopped` via `NoProxyError`. Expected: pool was built with `--types HTTP`; a CONNECT-safe upstream is required for HTTPS serving.
- Process terminated after the check; no server left running.

## Follow-up — recommendations 1–5 (2026-12-05)

1. **CLI + control-plane tests** — added `tests/test_serve_surface.py`: serve dispatch with a fake runtime, control `remove`/`history` over a real loopback `Server`, non-loopback bind guard, and explicit `update-geo` failure.
2. **Fail-closed bind** — `serve` rejects `0.0.0.0`, LAN IPs and `::` unless `--allow-remote` is supplied; documented as unauthenticated.
3. **HTTPS gated as unsupported with a separate smoke test** — `tests/test_https_connect.py` proves the CONNECT path against a synthetic upstream; free sources remain `0/900` and are documented as unsupported.
4. **`update-geo` marked broken** — subcommand help and runtime now fail fast with the retired-endpoint reason; no network call attempted.
5. **README marker closed** — `TODO` rewritten as `Roadmap (not implemented)` with explicit status; coverage badge and measured numbers updated to `148 passed / 72%`.

Verification after all five: `.venv/bin/python -m pytest --cov=proxybroker -q` → `148 passed, 9 warnings in 73.18s`, total `72%`.
