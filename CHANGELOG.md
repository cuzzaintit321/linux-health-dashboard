# Changelog

All notable changes to `linux-health-dashboard` are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

## [0.2.0] - 2026-12-24

### Added
- Dedicated `style.css`, `app.js`, and `favicon.svg` assets allowing strict Content Security Policy without `'unsafe-inline'`.
- Lightweight `GET`/`HEAD /health` readiness endpoint (`200` when ready, `503` while starting or degraded).
- `HEAD` method support on all read routes and explicit `405 Method Not Allowed` (`Allow: GET, HEAD`) on mutating HTTP methods.
- Bounded concurrent request handling (`DashboardHTTPServer` semaphore + `--max-connections` / `LHD_MAX_CONNECTIONS`).
- Graceful `SIGTERM` and `SIGINT` shutdown coordinator (`run_server`) that drains collector and server threads cleanly.
- Optional `LHD_*` environment variable configuration documented in `.env.example`.
- `pyproject.toml`, `docs/ARCHITECTURE.md`, and expanded unit/HTTP/shutdown test suite (`tests/test_dashboard.py`).
- GitHub Actions CI checks (`ruff`, `bandit`, `node --check`, `compileall`, and `unittest` with `-W error::ResourceWarning`).

### Changed
- Hardened `Host` validation to normalize case, reject missing or duplicate `Host` headers, and reject non-origin-form URIs.
- Masked `Server` banner and internal HTTP error pages so Python/OS details and tracebacks are never exposed.
- Added `Permissions-Policy`, `Cross-Origin-Resource-Policy: same-origin`, and `Cross-Origin-Opener-Policy: same-origin` headers.
- Enforced strict systemd unit name regex validation, binary allowlisting (`systemctl`, `docker`), `shutil.which` pre-checks, and `shell=False`.
- Improved frontend accessibility with a skip link, `<meta name="robots" content="noindex, nofollow">`, `:focus-visible` outlines, accessible progress labels, table captions/scopes, and fetch abort timeouts.

## [0.1.0] - 2026-12-14

### Added
- Initial zero-dependency Linux health dashboard (`dashboard.py`, `index.html`, `demo.json`) with `/proc` parsing, `systemctl` / `docker` checks, `Host` header filtering, and unit tests.
