# Architecture

`linux-health-dashboard` is a single-process, standard-library-only Python HTTP server and background telemetry collector bound strictly to `127.0.0.1`.

## System Overview

```mermaid
flowchart LR
    Browser["Local Browser / SSH Tunnel<br/>(127.0.0.1)"] -->|GET / HEAD| Server["DashboardHTTPServer<br/>(BoundedSemaphore + 10s socket timeout)"]
    Server -->|Static allowlist| Assets["index.html, style.css,<br/>app.js, favicon.svg"]
    Server -->|GET /health| Readiness["Collector.snapshot_copy()<br/>(200 ok / 503 starting or degraded)"]
    Server -->|GET /api/health| Snapshot["Collector.snapshot_copy()<br/>(JSON telemetry)"]
    Collector["Collector Thread<br/>(interval >= 5s, Event-driven stop)"] -->|Demo mode| Demo["demo.json"]
    Collector -->|Live mode| Proc["/proc/meminfo, /proc/uptime,<br/>os.getloadavg, shutil.disk_usage"]
    Collector -->|Allowlisted + shutil.which + 3s timeout| Subproc["systemctl is-active / docker ps -a"]
```

## Components

### 1. Collector (`Collector`)
- Performs an initial synchronous `collect_once()` before the HTTP listener starts serving, then polls every `--interval` seconds (minimum `5`, maximum `86400`) inside a daemon thread controlled by a `threading.Event`.
- Publishes immutable snapshot dictionaries under `Collector.lock`.
- On disk errors or malformed demo files, publishes a masked `{'error': 'Collection failed; check disk path and permissions'}` dictionary instead of crashing the thread or exposing tracebacks.

### 2. Host Telemetry & Subprocess Boundaries
- **Kernel & Filesystem**: Reads `/proc/meminfo`, `/proc/uptime`, `os.getloadavg()`, and `shutil.disk_usage(disk_path)`. Kernel parsing validates positive `MemTotal`, bounded available memory, finite load averages, and non-empty uptime tokens; missing `/proc` files degrade those fields to `None` rather than failing the snapshot.
- **Subprocesses (`command`)**: Only `systemctl` and `docker` are allowlisted. Each binary is resolved via `shutil.which`, invoked with `shell=False`, `stdin=subprocess.DEVNULL`, and a `3.0` second timeout. Missing binaries or timeouts return `(None, '')` and degrade gracefully (`unavailable`).
- **Systemd Unit Names**: Validated at CLI/env parsing and again before invocation using `^[A-Za-z0-9@._:-]{1,256}$` without leading `-`/`.` or `..`.

### 3. Bounded HTTP Server (`DashboardHTTPServer` & `Handler`)
- **Loopback Binding**: Hardcoded to `127.0.0.1` so the unauthenticated server is never exposed to LAN/WAN interfaces directly.
- **Concurrency Cap**: `ThreadingHTTPServer` subclass guarded by a non-blocking `threading.BoundedSemaphore` (`--max-connections`, default `32`, max `256`). Saturated connections receive an immediate `503 Service Unavailable` with `Connection: close`.
- **Socket & Request Hygiene**: `10.0` second per-socket timeout, `Connection: close` on every response, strict single-value case-insensitive `Host` header check (`127.0.0.1`, `localhost`, or with `:{port}`), origin-form path check, and `405 Method Not Allowed` (`Allow: GET, HEAD`) for unsupported methods.
- **Static Asset Allowlist**: Only exact keys in `STATIC_ROUTES` (`/`, `/style.css`, `/app.js`, `/favicon.svg`) are read from `ROOT`. No dynamic filesystem path joining is performed from request URLs.
- **Masked Errors**: Custom `version_string()` (`linux-health-dashboard`) and `send_error()` prevent Python version disclosure and HTML error templates.

### 4. Browser Frontend (`index.html`, `style.css`, `app.js`, `favicon.svg`)
- Served under strict CSP (`default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'`).
- Renders all host values via `textContent` and explicit DOM element creation (`createElement`), with zero `innerHTML` or `eval` sinks.
- Uses an `AbortController` (`8000` ms timeout) on `/api/health` requests so stalled sockets cannot wedge UI refreshes.

### 5. Lifecycle & Shutdown (`run_server`)
- Registers `SIGTERM` and `SIGINT` handlers on the main thread.
- Signals `stop_event` and `collector.stop()`, then runs `server.shutdown()`, `server.server_close()`, and thread joins cleanly without deadlocking `serve_forever()`.
