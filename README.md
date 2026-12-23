# Linux Health Dashboard

[![Automated checks](https://github.com/cuzzaintit321/linux-health-dashboard/actions/workflows/checks.yml/badge.svg)](https://github.com/cuzzaintit321/linux-health-dashboard/actions/workflows/checks.yml)

![linux-health-dashboard project banner](docs/project-banner.webp)

A read-only, localhost dashboard for Linux memory, disk usage, uptime, load averages, selected systemd services, and Docker containers. 

![Python](https://img.shields.io/badge/Python-3.11%2B-blue) ![Dependencies](https://img.shields.io/badge/runtime-standard_library-green)

## Engineering overview

A dependency-light host observability dashboard that samples Linux kernel counters and inspects systemd and Docker through bounded read-only operations. A separate demo fixture supports predictable review without exposing actual infrastructure data.

**Source map**

- [`dashboard.py`](dashboard.py) — Collector and local HTTP server.
- [`index.html`](index.html) — Browser dashboard.
- [`demo.json`](demo.json) — Fictional data fixture.
- [`tests`](tests) — Collector and HTTP tests.

## Contents

- [Try it](#try-it)
- [Design](#design)
- [Remote viewing](#remote-viewing)
- [Validation](#validation)
- [What this demonstrates](#what-this-demonstrates)

## Try it

Requires Python 3.11 or newer. Live host metrics require Linux; demo mode works without Docker or systemd.

```bash
python3 dashboard.py --demo
# Open http://127.0.0.1:8765
```

For real host data:

```bash
python3 dashboard.py --services docker.service ssh.service --disk /
```

On Fedora, the SSH unit is commonly `sshd.service`; choose names that exist on your host. No services are queried by default. The program reads `/proc/meminfo` and `/proc/uptime`, uses filesystem statistics, runs `systemctl is-active` for your selected units, and runs `docker ps -a`. It never starts or stops services or containers. CPU **load averages**, rather than a CPU utilization percentage, are shown.

## Design

One background collector updates a cached snapshot every 15 seconds. The HTTP server serves the UI at `/` and the JSON snapshot at `/api/health`. Requests cannot supply commands or arbitrary file paths. The UI uses text nodes for service and container names.

| Route | Behavior |
| --- | --- |
| `/` | Responsive dashboard |
| `/api/health` | JSON metrics; 503 while starting or if collection fails |
| Other paths | 404 |

The browser refreshes every 15 seconds. `--interval` controls collection independently, with a minimum of 5 seconds. Each subprocess has a 3-second timeout; at most 8 services can be configured. Collection is sequential, so unresponsive commands can increase snapshot age. The capture timestamp is visible, and fetch failures leave an explicit stale-data warning.

Docker access depends on your user's existing permissions. An inaccessible daemon is reported as unavailable, not as zero containers. Do not grant new Docker privileges solely for this demo; Docker group access is powerful. Missing Linux `/proc` metrics appear as unavailable. Disk-path errors make the collector return 503.

## Remote viewing

The server deliberately binds to `127.0.0.1` and has no authentication. View a remote server through an SSH tunnel, adjusting the account and host:

```bash
ssh -L 8765:127.0.0.1:8765 YOUR_USER@YOUR_SERVER
```

Then open http://127.0.0.1:8765 on your computer. Keep the Python process running on the server. Stop it with Ctrl+C. Do not reverse proxy it publicly without adding authentication and TLS.

## Validation

```bash
python3 -m unittest discover -s tests -v
```

Six automated tests cover memory accounting and malformed kernel counters, unavailable Docker/systemd, the HTTP JSON route, and rejection of arbitrary file serving. Tests use controlled fixtures for unavailable services; they do not prove compatibility with every Docker or systemd version. `demo.json` contains fictional service/container data, never a capture of a personal server.

## What this demonstrates

Linux `/proc` metrics, subprocess timeouts, degraded-service reporting, a background collection loop, HTTP/JSON, defensive UI rendering, and unit/HTTP tests. It does not demonstrate historical alerting, multi-host monitoring, or production deployment experience.

## Commercial Licensing

Original proprietary material is reserved to Jason Paul Edwards. Commercial use, redistribution, resale and white-label licensing require prior written authorization and agreed licensing fees, except where existing licenses, applicable law or GitHub terms permit otherwise. Third-party materials retain their respective licenses.

For pricing and licensing inquiries, visit [jasonpauledwards.com](https://jasonpauledwards.com/). See [LICENSE](LICENSE) for applicable terms.
