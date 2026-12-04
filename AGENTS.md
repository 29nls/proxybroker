# AGENTS.md

Async proxy finder / checker / rotating server (proxybroker2 fork). Python 3.10–3.13.

## Env
`.venv` already created via uv (`~/.local/bin/uv`). No system pip/venv module on this box — use uv.

```bash
cd /home/flowpa/proxybroker
~/.local/bin/uv venv .venv --python 3.13
~/.local/bin/uv pip install -p .venv/bin/python -e . pytest==8.3.5 pytest-asyncio==0.26.0 pytest-mock==3.14.0
```

## Verify
```bash
.venv/bin/python -m pytest -q          # expect 138 passed
.venv/bin/python -m pytest -q tests/test_modernization.py   # 6 passed
.venv/bin/python -m proxybroker --help
```

## Gotchas
- Test pins are exact on purpose: pytest 9 / new pytest-asyncio dropped the `event_loop` fixture the suite relies on → 18 failed + 14 errors.
- pycares `Event loop is closed` warnings at teardown are upstream noise, not failures.
- Layout: `proxybroker/api.py` (Broker, ProxyPool), `providers.py` (50+ sources), `checker.py` + `judge.py`, `server.py`, `cli.py`.
- Remote `origin` = https://github.com/29nls/proxybroker, branch `main`.
- Modernization decisions + roadmap: `docs/BRAINSTORM.md`. Read before refactoring providers/judges/pool.
- External IP detection returns ALL egress IPs (dual-stack IPv4 + IPv6). Never collapse to a single address — judge verification depends on it.
- `get_all_ip()` normalizes IPv6 captures; keep IPv6 support when touching `utils.py`.
- Pool strategies: `best` (default), `fastest`, `random`. CLI `--strategy` is wired through `Broker.serve` → `Server` → `ProxyPool`. Validate in `ProxyPool.__init__`.
- `Proxy` is orderable by `priority = (error_rate, avg_resp_time)` so heap ties do not raise.
- HTTPS judge works (2 verified judges, TLS CONNECT tested), but `find --types HTTPS` over free provider lists still yields few results — tune before claiming HTTPS discovery is solid.
