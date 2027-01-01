"""Read-only Linux metrics, served on localhost; Python standard library only."""

# Standard library subprocess is required for read-only systemctl/docker inspection.
import argparse
import json
import math
import os
import re
import shutil
import signal
import subprocess  # nosec B404
import threading
from collections.abc import Sequence
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
DEFAULT_HOST = '127.0.0.1'
DEFAULT_PORT = 8765
DEFAULT_INTERVAL = 15
MIN_INTERVAL = 5
MAX_INTERVAL = 86400
MAX_SERVICES = 8
COMMAND_TIMEOUT = 3.0
SOCKET_TIMEOUT = 10.0
DEFAULT_MAX_CONNECTIONS = 32
MAX_CONNECTIONS_LIMIT = 256
REQUEST_QUEUE_SIZE = 32

ALLOWED_BINARIES = frozenset({'systemctl', 'docker'})
VALID_SERVICE_RE = re.compile(r'^[A-Za-z0-9@._:-]{1,256}$')
VALID_SERVICE_STATES = frozenset(
    {'active', 'inactive', 'failed', 'activating', 'deactivating'}
)

STATIC_ROUTES: dict[str, tuple[str, str]] = {
    '/': ('index.html', 'text/html; charset=utf-8'),
    '/style.css': ('style.css', 'text/css; charset=utf-8'),
    '/app.js': ('app.js', 'application/javascript; charset=utf-8'),
    '/favicon.svg': ('favicon.svg', 'image/svg+xml'),
}

CSP_POLICY = (
    "default-src 'none'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self'; "
    "connect-src 'self'; "
    "base-uri 'none'; "
    "form-action 'none'; "
    "frame-ancestors 'none'"
)
PERMISSIONS_POLICY = (
    'accelerometer=(), camera=(), geolocation=(), gyroscope=(), '
    'magnetometer=(), microphone=(), payment=(), usb=()'
)
SAFE_ERROR_MESSAGES: dict[int, bytes] = {
    400: b'Bad Request',
    403: b'Forbidden',
    404: b'Not Found',
    405: b'Method Not Allowed',
    414: b'URI Too Long',
    431: b'Request Header Fields Too Large',
    500: b'Internal Server Error',
    501: b'Not Implemented',
    503: b'Service Unavailable',
}


def is_valid_service_name(name: object) -> bool:
    """Return True when name matches safe systemd unit naming rules."""
    if not isinstance(name, str):
        return False
    if not VALID_SERVICE_RE.fullmatch(name):
        return False
    if name.startswith(('-', '.')) or '..' in name:
        return False
    return True


def memory_info(text: str) -> dict[str, int | float]:
    """Parse required kernel counters; reject impossible totals safely."""
    values: dict[str, int] = {}
    for line in text.splitlines():
        if ':' not in line:
            continue
        key, value = line.split(':', 1)
        if key not in {'MemTotal', 'MemAvailable', 'MemFree'}:
            continue
        parts = value.split()
        if not parts:
            continue
        values[key] = int(parts[0]) * 1024
    if 'MemTotal' not in values:
        raise ValueError('MemTotal is required')
    total = values['MemTotal']
    if total <= 0:
        raise ValueError('MemTotal must be positive')
    available = values.get('MemAvailable', values.get('MemFree', 0))
    if not 0 <= available <= total:
        raise ValueError('Available memory outside valid range')
    used = total - available
    return {
        'total': total,
        'used': used,
        'percent': round(used / total * 100, 1),
    }


def command(args: Sequence[str]) -> tuple[int | None, str]:
    """Run an allowlisted read-only diagnostic command without shell expansion."""
    if not args or args[0] not in ALLOWED_BINARIES:
        return None, ''
    executable = shutil.which(args[0])
    if executable is None:
        return None, ''
    argv = [executable, *[str(arg) for arg in args[1:]]]
    try:
        # Allowlisted binary resolved via shutil.which, shell=False, bounded timeout.
        result = subprocess.run(  # nosec B603
            argv,
            capture_output=True,
            text=True,
            timeout=COMMAND_TIMEOUT,
            check=False,
            shell=False,
            stdin=subprocess.DEVNULL,
        )
        return result.returncode, result.stdout
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None, ''


def services_info(names: Sequence[str]) -> list[dict[str, str]]:
    """Query systemd unit active states safely."""
    items: list[dict[str, str]] = []
    for name in names:
        if not is_valid_service_name(name):
            items.append({'name': str(name)[:64], 'state': 'unavailable'})
            continue
        _code, out = command(['systemctl', 'is-active', '--', name])
        state = out.strip()
        items.append(
            {
                'name': name,
                'state': state if state in VALID_SERVICE_STATES else 'unavailable',
            }
        )
    return items


def containers_info() -> dict[str, Any]:
    """Query Docker container inventory if Docker is installed and accessible."""
    code, output = command(['docker', 'ps', '-a', '--format', '{{json .}}'])
    if code != 0:
        return {
            'available': False,
            'items': [],
            'note': 'Docker missing, inaccessible, or not running',
        }
    try:
        raw_items = [json.loads(line) for line in output.splitlines() if line.strip()]
        items = []
        for entry in raw_items:
            if not isinstance(entry, dict):
                raise ValueError('Docker line must be a JSON object')
            items.append(
                {
                    'name': str(entry.get('Names', '')),
                    'image': str(entry.get('Image', '')),
                    'state': str(entry.get('State', '')),
                    'status': str(entry.get('Status', '')),
                }
            )
        return {'available': True, 'items': items}
    except (ValueError, TypeError, AttributeError):
        return {
            'available': False,
            'items': [],
            'note': 'Unexpected Docker response',
        }


def snapshot(disk_path: str = '/', services: Sequence[str] = ()) -> dict[str, Any]:
    """Capture a single read-only host health snapshot."""
    disk = shutil.disk_usage(disk_path)
    disk_percent = round(disk.used / disk.total * 100, 1) if disk.total > 0 else 0.0

    try:
        memory = memory_info(Path('/proc/meminfo').read_text(encoding='utf-8'))
    except (OSError, ValueError, KeyError, AttributeError, IndexError):
        memory = None

    try:
        uptime_tokens = Path('/proc/uptime').read_text(encoding='utf-8').split()
        if not uptime_tokens:
            raise ValueError('Empty /proc/uptime')
        uptime_val = float(uptime_tokens[0])
        if not math.isfinite(uptime_val) or uptime_val < 0:
            raise ValueError('Invalid uptime value')
        uptime: int | None = int(uptime_val)
    except (OSError, ValueError, KeyError, AttributeError, IndexError):
        uptime = None

    try:
        raw_load = [float(val) for val in os.getloadavg()]
        if not all(math.isfinite(val) for val in raw_load):
            raise ValueError('Non-finite load average')
        load: list[float] | None = raw_load
    except (OSError, ValueError, KeyError, AttributeError, IndexError):
        load = None
    return {
        'captured_at': datetime.now(UTC).isoformat(),
        'disk': {
            'path': disk_path,
            'total': disk.total,
            'used': disk.used,
            'percent': disk_percent,
        },
        'memory': memory,
        'uptime_seconds': uptime,
        'load': load,
        'cpu_count': os.cpu_count(),
        'services': services_info(services),
        'containers': containers_info(),
        'demo': False,
    }


class Collector:
    """Thread-safe background health snapshot collector."""

    def __init__(
        self,
        interval: int,
        disk: str,
        services: Sequence[str],
        demo: bool,
    ) -> None:
        self.interval = interval
        self.disk = disk
        self.services = tuple(services)
        self.demo = demo
        self.data: dict[str, Any] | None = None
        self.lock = threading.Lock()
        self._stop_event = threading.Event()

    def collect_once(self) -> None:
        """Perform one snapshot collection cycle and publish safely."""
        try:
            if self.demo:
                raw = json.loads((ROOT / 'demo.json').read_text(encoding='utf-8'))
                if not isinstance(raw, dict):
                    raise ValueError('Demo payload must be a JSON object')
                data = raw
            else:
                data = snapshot(self.disk, self.services)
            data['captured_at'] = datetime.now(UTC).isoformat()
            data['interval_seconds'] = self.interval
            with self.lock:
                self.data = data
        except (OSError, ValueError, TypeError, RuntimeError, subprocess.SubprocessError):
            with self.lock:
                self.data = {'error': 'Collection failed; check disk path and permissions'}

    def collect(self, skip_initial: bool = False) -> None:
        """Poll snapshots periodically until stop() is signaled."""
        if skip_initial and self._stop_event.wait(self.interval):
            return
        while not self._stop_event.is_set():
            self.collect_once()
            self._stop_event.wait(self.interval)

    def stop(self) -> None:
        """Signal the collector loop to stop."""
        self._stop_event.set()

    def snapshot_copy(self) -> dict[str, Any] | None:
        """Return a shallow snapshot copy under lock."""
        with self.lock:
            return dict(self.data) if self.data is not None else None


class DashboardHTTPServer(ThreadingHTTPServer):
    """Bounded-concurrency localhost HTTP server."""

    daemon_threads = True
    block_on_close = True
    allow_reuse_address = True
    request_queue_size = REQUEST_QUEUE_SIZE

    def __init__(
        self,
        server_address: tuple[str, int],
        request_handler_class: type[BaseHTTPRequestHandler],
        max_connections: int = DEFAULT_MAX_CONNECTIONS,
    ) -> None:
        if max_connections < 1:
            raise ValueError('max_connections must be at least 1')
        self._concurrency_gate = threading.BoundedSemaphore(max_connections)
        super().__init__(server_address, request_handler_class)

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self._concurrency_gate.acquire(blocking=False):
            try:
                request.settimeout(1.0)
                request.sendall(
                    b'HTTP/1.1 503 Service Unavailable\r\n'
                    b'Content-Type: text/plain; charset=utf-8\r\n'
                    b'Content-Length: 19\r\n'
                    b'Cache-Control: no-store\r\n'
                    b'X-Content-Type-Options: nosniff\r\n'
                    b'Connection: close\r\n\r\n'
                    b'Server busy; retry\n'
                )
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return

        try:
            super().process_request(request, client_address)
        except Exception:
            self._concurrency_gate.release()
            self.shutdown_request(request)
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._concurrency_gate.release()

    def handle_error(self, request: Any, client_address: Any) -> None:
        return


def handler_for(collector: Collector) -> type[BaseHTTPRequestHandler]:
    """Create an HTTP handler bound to the given Collector instance."""

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        timeout = SOCKET_TIMEOUT

        def version_string(self) -> str:
            return 'linux-health-dashboard'

        def _is_valid_host(self) -> bool:
            host_headers = self.headers.get_all('Host') or []
            if len(host_headers) != 1:
                return False
            host = host_headers[0].strip().lower()
            port = self.server.server_port
            return host in {
                f'127.0.0.1:{port}',
                f'localhost:{port}',
                '127.0.0.1',
                'localhost',
            }

        def _write_security_headers(self) -> None:
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('X-Frame-Options', 'DENY')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Permissions-Policy', PERMISSIONS_POLICY)
            self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
            self.send_header('Cross-Origin-Opener-Policy', 'same-origin')
            self.send_header('Content-Security-Policy', CSP_POLICY)

        def _send_bytes(
            self,
            status: int,
            content_type: str,
            body: bytes,
            send_body: bool = True,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            self.close_connection = True
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Connection', 'close')
            self._write_security_headers()
            if extra_headers:
                for key, value in extra_headers.items():
                    self.send_header(key, value)
            self.end_headers()
            if send_body and body:
                try:
                    self.wfile.write(body)
                except OSError:
                    self.close_connection = True

        def send_error(
            self,
            code: int,
            message: str | None = None,
            explain: str | None = None,
        ) -> None:
            safe_body = SAFE_ERROR_MESSAGES.get(code, b'Request Error')
            send_body = getattr(self, 'command', '') != 'HEAD'
            try:
                self._send_bytes(
                    code,
                    'text/plain; charset=utf-8',
                    safe_body,
                    send_body=send_body,
                )
            except OSError:
                self.close_connection = True

        def _handle_read(self, send_body: bool) -> None:
            if not self._is_valid_host():
                self._send_bytes(
                    403,
                    'text/plain; charset=utf-8',
                    b'Invalid Host',
                    send_body=send_body,
                )
                return

            if not self.path.startswith('/'):
                self._send_bytes(
                    400,
                    'text/plain; charset=utf-8',
                    b'Bad Request',
                    send_body=send_body,
                )
                return

            try:
                path = urlsplit(self.path).path
            except ValueError:
                self._send_bytes(
                    400,
                    'text/plain; charset=utf-8',
                    b'Bad Request',
                    send_body=send_body,
                )
                return
            if path in STATIC_ROUTES:
                filename, content_type = STATIC_ROUTES[path]
                try:
                    body = (ROOT / filename).read_bytes()
                    status = 200
                except OSError:
                    body = b'Internal Server Error'
                    content_type = 'text/plain; charset=utf-8'
                    status = 500
                self._send_bytes(status, content_type, body, send_body=send_body)
                return

            if path == '/api/health':
                data = collector.snapshot_copy()
                status = 200 if data and 'error' not in data else 503
                payload = data or {'error': 'Starting collector'}
                body = json.dumps(payload).encode('utf-8')
                self._send_bytes(
                    status,
                    'application/json; charset=utf-8',
                    body,
                    send_body=send_body,
                )
                return

            if path == '/health':
                data = collector.snapshot_copy()
                if data is None:
                    status, payload = 503, {'status': 'starting', 'ready': False}
                elif 'error' in data:
                    status, payload = 503, {'status': 'degraded', 'ready': False}
                else:
                    status, payload = 200, {'status': 'ok', 'ready': True}
                body = json.dumps(payload).encode('utf-8')
                self._send_bytes(
                    status,
                    'application/json; charset=utf-8',
                    body,
                    send_body=send_body,
                )
                return

            self._send_bytes(
                404,
                'text/plain; charset=utf-8',
                b'Not found',
                send_body=send_body,
            )

        def _handle_unsupported_method(self) -> None:
            if not self._is_valid_host():
                self._send_bytes(403, 'text/plain; charset=utf-8', b'Invalid Host')
                return
            self._send_bytes(
                405,
                'text/plain; charset=utf-8',
                b'Method Not Allowed',
                extra_headers={'Allow': 'GET, HEAD'},
            )

        def do_GET(self) -> None:
            self._handle_read(send_body=True)

        def do_HEAD(self) -> None:
            self._handle_read(send_body=False)

        do_POST = _handle_unsupported_method
        do_PUT = _handle_unsupported_method
        do_PATCH = _handle_unsupported_method
        do_DELETE = _handle_unsupported_method
        do_OPTIONS = _handle_unsupported_method

        def log_message(self, fmt: str, *args: object) -> None:
            return

    return Handler


def _env_int(name: str, default: int, parser: argparse.ArgumentParser) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        parser.error(f'Environment variable {name} must be an integer')


def _env_bool(name: str, default: bool, parser: argparse.ArgumentParser) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    normalized = raw.strip().lower()
    if normalized in {'1', 'true', 'yes', 'on'}:
        return True
    if normalized in {'0', 'false', 'no', 'off'}:
        return False
    parser.error(f'Environment variable {name} must be a boolean')


def _env_services(name: str) -> list[str]:
    raw = os.environ.get(name, '').strip()
    if not raw:
        return []
    return [part.strip() for part in re.split(r'[,\s]+', raw) if part.strip()]


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse and validate CLI arguments and LHD_* environment defaults."""
    parser = argparse.ArgumentParser(description=__doc__)
    default_port = _env_int('LHD_PORT', DEFAULT_PORT, parser)
    default_disk = os.environ.get('LHD_DISK', '/') or '/'
    default_interval = _env_int('LHD_INTERVAL', DEFAULT_INTERVAL, parser)
    default_services = _env_services('LHD_SERVICES')
    default_demo = _env_bool('LHD_DEMO', False, parser)
    default_max_conn = _env_int('LHD_MAX_CONNECTIONS', DEFAULT_MAX_CONNECTIONS, parser)

    parser.add_argument('--port', type=int, default=default_port)
    parser.add_argument('--disk', default=default_disk)
    parser.add_argument('--services', nargs='*', default=default_services)
    parser.add_argument('--interval', type=int, default=default_interval)
    parser.add_argument('--demo', action='store_true', default=default_demo)
    parser.add_argument('--max-connections', type=int, default=default_max_conn)

    args = parser.parse_args(list(argv) if argv is not None else None)

    if not 1 <= args.port <= 65535:
        parser.error('Port must be between 1 and 65535')
    if not MIN_INTERVAL <= args.interval <= MAX_INTERVAL:
        parser.error(f'Interval must be between {MIN_INTERVAL} and {MAX_INTERVAL} seconds')
    if len(args.services) > MAX_SERVICES:
        parser.error(f'At most {MAX_SERVICES} services can be monitored')
    invalid_services = [name for name in args.services if not is_valid_service_name(name)]
    if invalid_services:
        parser.error(f'Invalid systemd service name(s): {", ".join(invalid_services)}')
    if not args.disk or '\x00' in args.disk:
        parser.error('Disk path must be a non-empty valid path')
    if not 1 <= args.max_connections <= MAX_CONNECTIONS_LIMIT:
        parser.error(
            f'Max connections must be between 1 and {MAX_CONNECTIONS_LIMIT}'
        )
    return args


def run_server(
    collector: Collector,
    port: int,
    max_connections: int = DEFAULT_MAX_CONNECTIONS,
    stop_event: threading.Event | None = None,
) -> None:
    """Start collector and HTTP server with graceful SIGTERM/SIGINT shutdown."""
    stop = stop_event or threading.Event()
    collector.collect_once()
    collector_thread = threading.Thread(
        target=collector.collect,
        args=(True,),
        daemon=True,
    )
    server = DashboardHTTPServer(
        (DEFAULT_HOST, port),
        handler_for(collector),
        max_connections=max_connections,
    )

    def _handle_signal(_signum: int, _frame: object) -> None:
        stop.set()
        collector.stop()

    is_main = threading.current_thread() is threading.main_thread()
    prev_sigterm = signal.getsignal(signal.SIGTERM) if is_main else None
    prev_sigint = signal.getsignal(signal.SIGINT) if is_main else None
    if is_main:
        signal.signal(signal.SIGTERM, _handle_signal)
        signal.signal(signal.SIGINT, _handle_signal)

    collector_thread.start()
    server_thread = threading.Thread(
        target=server.serve_forever,
        kwargs={'poll_interval': 0.2},
        daemon=True,
    )
    server_thread.start()
    print(f'Linux Health Dashboard: http://{DEFAULT_HOST}:{server.server_port}', flush=True)
    try:
        while not stop.wait(0.2):
            if not server_thread.is_alive():
                break
    except KeyboardInterrupt:
        stop.set()
    finally:
        collector.stop()
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=5)
        collector_thread.join(timeout=5)
        if is_main and prev_sigterm is not None and prev_sigint is not None:
            signal.signal(signal.SIGTERM, prev_sigterm)
            signal.signal(signal.SIGINT, prev_sigint)


def main() -> None:
    args = parse_args()
    collector = Collector(args.interval, args.disk, args.services, args.demo)
    run_server(collector, args.port, max_connections=args.max_connections)


if __name__ == '__main__':
    main()
