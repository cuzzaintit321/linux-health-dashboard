# Linux Health Dashboard

[![Automated checks](https://github.com/cuzzaintit321/linux-health-dashboard/actions/workflows/checks.yml/badge.svg)](https://github.com/cuzzaintit321/linux-health-dashboard/actions/workflows/checks.yml)

![linux-health-dashboard project banner](docs/project-banner.webp)

A read-only, localhost dashboard for Linux memory, disk usage, uptime, load averages, selected systemd services, and Docker containers.

[![Checks](https://github.com/cuzzaintit321/linux-health-dashboard/actions/workflows/checks.yml/badge.svg)](https://github.com/cuzzaintit321/linux-health-dashboard/actions/workflows/checks.yml)
![Python](https://img.shields.io/badge/Python-3.11%2B-blue)
![Dependencies](https://img.shields.io/badge/runtime-standard_library-green)

## Engineering overview

A dependency-light host observability dashboard that samples Linux kernel counters and inspects systemd and Docker through bounded read-only operations. A separate demo fixture supports predictable review without exposing actual infrastructure data.

**Source map**

- [`dashboard.py`](dashboard.py) — Collector and local HTTP server.
- [`index.html`](index.html) — Browser dashboard.
- [`demo.json`](demo.json) — Fictional data fixture.
- [`tests`](tests) — Collector and HTTP tests.

## Contents

- [Try it](#try-it)
- [Configuration](#configuration)
- [HTTP Routes and Security Boundaries](#http-routes-and-security-boundaries)
- [Remote viewing](#remote-viewing)
- [Architecture](#architecture)
- [Validation and Testing](#validation-and-testing)
- [Backup and Recovery](#backup-and-recovery)
- [What this demonstrates](#what-this-demonstrates)
- [Commercial Licensing](#commercial-licensing)

## Try it

Requires Python 3.11 or newer with zero third-party runtime dependencies. Live host metrics require Linux (`/proc`); demo mode works anywhere without Docker or systemd.

```bash
python3 dashboard.py --demo
# Open http://127.0.0.1:8765
```

For real host data:

```bash
python3 dashboard.py --services docker.service ssh.service --disk /
```

On Fedora/RHEL, the SSH unit is commonly `sshd.service`; choose names that exist on your host. No services are queried by default. The program reads `/proc/meminfo` and `/proc/uptime`, inspects filesystem usage, runs `systemctl is-active -- <unit>` for selected units, and runs `docker ps -a`. It never starts, stops, or modifies services or containers. CPU **load averages**, rather than a CPU utilization percentage, are shown.

## Configuration

CLI flags take precedence over optional `LHD_*` environment variables (see [`.env.example`](.env.example)):

| CLI Flag | Environment Variable | Default | Bounds / Rules |
| --- | --- | --- | --- |
| `--port` | `LHD_PORT` | `8765` | Integer `1`–`65535` |
| `--disk` | `LHD_DISK` | `/` | Non-empty filesystem path |
| `--services` | `LHD_SERVICES` | *(none)* | Max `8` units matching `^[A-Za-z0-9@._:-]{1,256}$` |
| `--interval` | `LHD_INTERVAL` | `15` | Integer `5`–`86400` seconds |
| `--demo` | `LHD_DEMO` | `false` | Serves illustrative [`demo.json`](demo.json) |
| `--max-connections` | `LHD_MAX_CONNECTIONS` | `32` | Integer `1`–`256` concurrent HTTP handlers |

## HTTP Routes and Security Boundaries

One background collector updates an in-memory snapshot every `--interval` seconds. The HTTP server supports `GET` and `HEAD` on fixed allowlisted routes only and returns `405 Method Not Allowed` (`Allow: GET, HEAD`) for other methods.

| Route | Behavior |
| --- | --- |
| `/` | Responsive, accessible HTML dashboard ([`index.html`](index.html)) |
| `/style.css` | External dashboard stylesheet |
| `/app.js` | External DOM-safe polling client (`textContent` only, zero `innerHTML`) |
| `/favicon.svg` | Local SVG status icon |
| `/api/health` | JSON telemetry snapshot (`503` while starting or if collection fails) |
| `/health` | Minimal readiness JSON (`{"status": "ok", "ready": true}` or `503`) |
| Other paths | Masked `404 Not Found` (arbitrary file reads are rejected) |

Key runtime guardrails:
- **Loopback & Host Allowlist**: Binds only to `127.0.0.1` and requires a single `Host` header matching `localhost`, `127.0.0.1`, or with the active port (`403` otherwise).
- **Strict Security Headers**: Emits `Content-Security-Policy` without `'unsafe-inline'`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, `Cross-Origin-Resource-Policy: same-origin`, `Cross-Origin-Opener-Policy: same-origin`, and `Cache-Control: no-store`.
- **Subprocess Safety**: Allowlists `systemctl` and `docker`, resolves binaries via `shutil.which`, sets `shell=False` and `stdin=subprocess.DEVNULL`, enforces a `3`-second timeout, and degrades cleanly when tools or permissions are absent.
- **Bounded Resources & Graceful Shutdown**: Caps concurrent request threads via `BoundedSemaphore` (`503` on saturation), sets a `10`-second socket timeout, masks Python version/error details, and drains threads cleanly on `SIGTERM` / `SIGINT`.

Docker access depends on your user's existing permissions. An inaccessible daemon is reported as unavailable rather than zero containers. Do not grant new Docker privileges solely for this tool; Docker group access is equivalent to host root privileges.

## Remote viewing

The server deliberately binds to `127.0.0.1` and has no authentication. View a remote server through an SSH tunnel, adjusting the account and host:

```bash
ssh -L 8765:127.0.0.1:8765 YOUR_USER@YOUR_SERVER
```

Then open `http://127.0.0.1:8765` locally. Stop the server cleanly with `Ctrl+C` (`SIGINT`) or `SIGTERM`. Do not reverse-proxy it publicly without adding authentication and TLS.

## Architecture

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for component flow diagrams, threat boundaries, and failure-handling behavior. Change history is tracked in [`CHANGELOG.md`](CHANGELOG.md).

## Validation and Testing

Run the full verification suite locally:

```bash
python3 -W error::ResourceWarning -m unittest discover -s tests -v
ruff check .
bandit -r dashboard.py
node --check app.js
python3 -m compileall -q dashboard.py tests
```

Automated tests cover kernel `/proc/meminfo` bounds, missing/timed-out subprocess fallbacks, unit name validation, strict CSP and security headers, `HEAD` and `405` behavior, `Host` header rejection, concurrency saturation (`503`), `/health` readiness states, CLI/environment validation, and `SIGTERM` graceful shutdown. `demo.json` contains fictional sample data.

## Backup and Recovery

`linux-health-dashboard` is stateless and read-only: it maintains no database or persistent runtime state. Recovery consists of preserving your service/environment configuration (e.g., `.env` or systemd unit flags) and restarting `dashboard.py`.

## What this demonstrates

Linux `/proc` metrics, subprocess allowlisting and timeouts, degraded-service reporting, a background collection loop, bounded HTTP/JSON serving, strict CSP without inline script/style, accessible DOM rendering, graceful signal handling, and unit/integration tests. It does not implement historical metric storage, alerting, or multi-host aggregation.

## Commercial Licensing

Original proprietary material is reserved to Jason Paul Edwards. Commercial use, redistribution, resale and white-label licensing require prior written authorization and agreed licensing fees, except where existing licenses, applicable law or GitHub terms permit otherwise. Third-party materials retain their respective licenses.

For pricing and licensing inquiries, visit [jasonpauledwards.com](https://jasonpauledwards.com/). See [LICENSE](LICENSE) for applicable terms.
