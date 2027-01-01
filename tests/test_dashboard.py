import contextlib
import http.client
import io
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.request import urlopen

import dashboard


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        return int(sock.getsockname()[1])


class DashboardTests(unittest.TestCase):
    def _start_server(
        self,
        collector: dashboard.Collector,
        max_connections: int = 8,
    ) -> tuple[dashboard.DashboardHTTPServer, threading.Thread]:
        server = dashboard.DashboardHTTPServer(
            ('127.0.0.1', 0),
            dashboard.handler_for(collector),
            max_connections=max_connections,
        )
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={'poll_interval': 0.05},
            daemon=True,
        )
        thread.start()
        return server, thread

    def _stop_server(
        self,
        server: dashboard.DashboardHTTPServer,
        thread: threading.Thread,
    ) -> None:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    def test_available_memory_includes_reclaimable_cache(self):
        data = dashboard.memory_info(
            'MemTotal: 1000 kB\nMemFree: 100 kB\nMemAvailable: 600 kB\n'
        )
        self.assertEqual(data['percent'], 40)

    def test_meminfo_skips_unrelated_or_malformed_lines(self):
        data = dashboard.memory_info(
            'MemTotal: 2048 kB\nunknown text\nSwapTotal: value\n'
            'MemAvailable: 1024 kB\n'
        )
        self.assertEqual(data['percent'], 50.0)

    def test_meminfo_rejects_invalid_totals_and_available(self):
        with self.assertRaises(ValueError):
            dashboard.memory_info('MemTotal: 0 kB\nMemAvailable: 0 kB')
        with self.assertRaises(ValueError):
            dashboard.memory_info('MemTotal: 100 kB\nMemAvailable: 200 kB')
        with self.assertRaises(ValueError):
            dashboard.memory_info('MemAvailable: 100 kB\n')
        with self.assertRaises(ValueError):
            dashboard.memory_info('MemTotal: 100 kB\nMemAvailable: -5 kB')

    def test_command_rejects_non_allowlisted_binary(self):
        with patch.object(dashboard.subprocess, 'run') as mock_run:
            code, out = dashboard.command(['cat', '/etc/passwd'])
        self.assertIsNone(code)
        self.assertEqual(out, '')
        mock_run.assert_not_called()

    def test_command_missing_binary_returns_none(self):
        with patch.object(dashboard.shutil, 'which', return_value=None):
            code, out = dashboard.command(['systemctl', 'is-active', '--', 'ssh.service'])
        self.assertIsNone(code)
        self.assertEqual(out, '')

    def test_command_timeout_returns_none_and_uses_shell_false(self):
        with (
            patch.object(dashboard.shutil, 'which', return_value='/usr/bin/systemctl'),
            patch.object(
                dashboard.subprocess,
                'run',
                side_effect=subprocess.TimeoutExpired(cmd='systemctl', timeout=3),
            ) as mock_run,
        ):
            code, out = dashboard.command(['systemctl', 'is-active', '--', 'ssh.service'])
        self.assertIsNone(code)
        self.assertEqual(out, '')
        self.assertFalse(mock_run.call_args.kwargs['shell'])
        self.assertEqual(mock_run.call_args.kwargs['timeout'], dashboard.COMMAND_TIMEOUT)

    def test_docker_permission_failure_does_not_claim_empty_host(self):
        with patch.object(dashboard, 'command', return_value=(1, '')):
            self.assertFalse(dashboard.containers_info()['available'])

    def test_docker_malformed_json_returns_unavailable(self):
        with patch.object(dashboard, 'command', return_value=(0, '{not-json')):
            info = dashboard.containers_info()
        self.assertFalse(info['available'])
        self.assertEqual(info['items'], [])

    def test_systemctl_missing_is_unavailable(self):
        with patch.object(dashboard, 'command', return_value=(None, '')):
            self.assertEqual(
                dashboard.services_info(['ssh.service'])[0]['state'],
                'unavailable',
            )

    def test_services_info_rejects_invalid_unit_names(self):
        with patch.object(dashboard, 'command', return_value=(0, 'active\n')) as mock_cmd:
            items = dashboard.services_info(['../bad', '-option', 'ssh.service'])
        self.assertEqual(items[0]['state'], 'unavailable')
        self.assertEqual(items[1]['state'], 'unavailable')
        self.assertEqual(items[2], {'name': 'ssh.service', 'state': 'active'})
        mock_cmd.assert_called_once_with(['systemctl', 'is-active', '--', 'ssh.service'])

    def test_snapshot_handles_empty_or_missing_proc_files(self):
        disk_usage = MagicMock(total=1000, used=250, free=750)
        with (
            patch.object(dashboard.shutil, 'disk_usage', return_value=disk_usage),
            patch.object(dashboard.Path, 'read_text', return_value=''),
            patch.object(dashboard.os, 'getloadavg', return_value=[1.0, 0.5, 0.25]),
            patch.object(dashboard, 'services_info', return_value=[]),
            patch.object(
                dashboard,
                'containers_info',
                return_value={'available': False, 'items': [], 'note': 'unavailable'},
            ),
        ):
            snap = dashboard.snapshot('/', [])
        self.assertIsNone(snap['memory'])
        self.assertIsNone(snap['uptime_seconds'])
        self.assertEqual(snap['load'], [1.0, 0.5, 0.25])
        self.assertEqual(snap['disk']['percent'], 25.0)

    def test_snapshot_keeps_proc_metrics_independent(self):
        disk_usage = MagicMock(total=1000, used=250, free=750)
        proc_samples = (
            (
                {
                    'meminfo': 'MemTotal: 1000 kB\nMemAvailable: 400 kB\n',
                    'uptime': 'not-a-number 100.0\n',
                },
                {
                    'memory': {'total': 1024000, 'used': 614400, 'percent': 60.0},
                    'uptime_seconds': None,
                },
            ),
            (
                {
                    'meminfo': 'MemTotal: 0 kB\nMemAvailable: 0 kB\n',
                    'uptime': '42.5 100.0\n',
                },
                {'memory': None, 'uptime_seconds': 42},
            ),
        )

        for proc_files, expected in proc_samples:
            with (
                patch.object(dashboard.shutil, 'disk_usage', return_value=disk_usage),
                patch.object(
                    dashboard.Path,
                    'read_text',
                    side_effect=[
                        proc_files['meminfo'],
                        proc_files['uptime'],
                    ],
                ),
                patch.object(dashboard.os, 'getloadavg', return_value=[1.0, 0.5, 0.25]),
                patch.object(dashboard, 'services_info', return_value=[]),
                patch.object(
                    dashboard,
                    'containers_info',
                    return_value={'available': False, 'items': [], 'note': 'unavailable'},
                ),
            ):
                snap = dashboard.snapshot('/', [])

            for key, value in expected.items():
                self.assertEqual(snap[key], value)
            self.assertEqual(snap['load'], [1.0, 0.5, 0.25])

    def test_collector_demo_mode_and_error_recovery(self):
        collector = dashboard.Collector(15, '/', [], demo=True)
        collector.collect_once()
        data = collector.snapshot_copy()
        self.assertIsNotNone(data)
        self.assertTrue(data['demo'])
        self.assertEqual(data['interval_seconds'], 15)

        failing = dashboard.Collector(15, '/definitely-missing-disk-path-xyz', [], demo=False)
        failing.collect_once()
        err_data = failing.snapshot_copy()
        self.assertIn('error', err_data)

    def test_http_json_and_no_arbitrary_file_serving(self):
        collector = dashboard.Collector(15, '/', [], True)
        collector.data = json.loads(
            (Path(dashboard.__file__).parent / 'demo.json').read_text(encoding='utf-8')
        )
        server, thread = self._start_server(collector)
        try:
            with urlopen(f'http://127.0.0.1:{server.server_port}/api/health') as response:
                self.assertTrue(json.load(response)['demo'])
            with self.assertRaises(HTTPError) as error:
                urlopen(f'http://127.0.0.1:{server.server_port}/demo.json')
            try:
                self.assertEqual(error.exception.code, 404)
            finally:
                error.exception.close()
        finally:
            self._stop_server(server, thread)

    def test_static_assets_and_strict_csp_security_headers(self):
        collector = dashboard.Collector(15, '/', [], True)
        collector.collect_once()
        server, thread = self._start_server(collector)
        try:
            for route, expected_type in [
                ('/', 'text/html'),
                ('/style.css', 'text/css'),
                ('/app.js', 'application/javascript'),
                ('/favicon.svg', 'image/svg+xml'),
            ]:
                with urlopen(f'http://127.0.0.1:{server.server_port}{route}') as resp:
                    body = resp.read().decode('utf-8')
                    self.assertEqual(resp.status, 200)
                    self.assertIn(expected_type, resp.headers.get('Content-Type', ''))
                    self.assertEqual(resp.headers.get('X-Frame-Options'), 'DENY')
                    self.assertEqual(resp.headers.get('X-Content-Type-Options'), 'nosniff')
                    self.assertEqual(resp.headers.get('Referrer-Policy'), 'no-referrer')
                    self.assertEqual(resp.headers.get('Cache-Control'), 'no-store')
                    self.assertEqual(
                        resp.headers.get('Cross-Origin-Resource-Policy'), 'same-origin'
                    )
                    self.assertEqual(
                        resp.headers.get('Cross-Origin-Opener-Policy'), 'same-origin'
                    )
                    self.assertTrue(resp.headers.get('Permissions-Policy'))
                    self.assertEqual(resp.headers.get('Server'), 'linux-health-dashboard')
                    csp = resp.headers.get('Content-Security-Policy', '')
                    self.assertNotIn('unsafe-inline', csp)
                    self.assertIn("script-src 'self'", csp)
                    self.assertIn("style-src 'self'", csp)
                    if route == '/':
                        self.assertNotIn('<style', body.lower())
                        self.assertNotIn('<script>', body.lower())
                        self.assertIn('skip-link', body)
                        self.assertIn('noindex, nofollow', body)
                    if route == '/app.js':
                        self.assertNotIn('innerHTML', body)
                        self.assertNotIn('outerHTML', body)
        finally:
            self._stop_server(server, thread)

    def test_head_requests_return_headers_without_body(self):
        collector = dashboard.Collector(15, '/', [], True)
        collector.collect_once()
        server, thread = self._start_server(collector)
        try:
            conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=5)
            try:
                for path in ('/', '/api/health', '/health'):
                    conn.request('HEAD', path)
                    resp = conn.getresponse()
                    raw = resp.read()
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(raw, b'')
                    self.assertGreater(int(resp.getheader('Content-Length', '0')), 0)
                    self.assertEqual(resp.getheader('X-Frame-Options'), 'DENY')
            finally:
                conn.close()
        finally:
            self._stop_server(server, thread)

    def test_health_readiness_endpoint_states(self):
        collector = dashboard.Collector(15, '/', [], True)
        server, thread = self._start_server(collector)
        try:
            conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=5)
            try:
                conn.request('GET', '/health')
                resp = conn.getresponse()
                payload = json.loads(resp.read().decode('utf-8'))
                self.assertEqual(resp.status, 503)
                self.assertEqual(payload, {'status': 'starting', 'ready': False})

                collector.data = {'error': 'Collection failed'}
                conn.request('GET', '/health')
                resp = conn.getresponse()
                payload = json.loads(resp.read().decode('utf-8'))
                self.assertEqual(resp.status, 503)
                self.assertEqual(payload, {'status': 'degraded', 'ready': False})

                collector.collect_once()
                conn.request('GET', '/health')
                resp = conn.getresponse()
                payload = json.loads(resp.read().decode('utf-8'))
                self.assertEqual(resp.status, 200)
                self.assertEqual(payload, {'status': 'ok', 'ready': True})
            finally:
                conn.close()
        finally:
            self._stop_server(server, thread)

    def test_host_validation_rejects_untrusted_and_duplicate_hosts(self):
        collector = dashboard.Collector(15, '/', [], True)
        collector.collect_once()
        server, thread = self._start_server(collector)
        try:
            # Valid case-insensitive Host header succeeds
            conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=5)
            try:
                conn.request('GET', '/health', headers={'Host': f'LOCALHOST:{server.server_port}'})
                resp = conn.getresponse()
                resp.read()
                self.assertEqual(resp.status, 200)
            finally:
                conn.close()

            # Untrusted Host and duplicate Host headers must be rejected with 403
            for raw_request in (
                b'GET /health HTTP/1.1\r\nHost: evil.example:8765\r\nConnection: close\r\n\r\n',
                (
                    f'GET /health HTTP/1.1\r\nHost: localhost:{server.server_port}\r\n'
                    f'Host: evil.example\r\nConnection: close\r\n\r\n'
                ).encode('ascii'),
                b'GET /health HTTP/1.1\r\nHost: localhost:9999\r\nConnection: close\r\n\r\n',
            ):
                with socket.create_connection(('127.0.0.1', server.server_port), timeout=5) as sock:
                    sock.sendall(raw_request)
                    response_bytes = b''
                    while chunk := sock.recv(4096):
                        response_bytes += chunk
                text = response_bytes.decode('utf-8')
                self.assertTrue(text.startswith('HTTP/1.1 403 '), text)
                self.assertIn('X-Content-Type-Options: nosniff', text)
                self.assertNotIn('Python/', text)
        finally:
            self._stop_server(server, thread)

    def test_unsupported_http_method_returns_405_with_allow(self):
        collector = dashboard.Collector(15, '/', [], True)
        collector.collect_once()
        server, thread = self._start_server(collector)
        try:
            conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=5)
            try:
                conn.request('POST', '/api/health')
                resp = conn.getresponse()
                body = resp.read()
                self.assertEqual(resp.status, 405)
                self.assertEqual(resp.getheader('Allow'), 'GET, HEAD')
                self.assertEqual(body, b'Method Not Allowed')
            finally:
                conn.close()
        finally:
            self._stop_server(server, thread)

    def test_concurrency_limit_returns_503_when_saturated(self):
        entered = threading.Event()
        release = threading.Event()

        class SlowCollector(dashboard.Collector):
            def snapshot_copy(self):
                entered.set()
                release.wait(timeout=3)
                return super().snapshot_copy()

        collector = SlowCollector(15, '/', [], True)
        collector.collect_once()
        server, thread = self._start_server(collector, max_connections=1)
        try:
            def _slow_call():
                conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=5)
                try:
                    conn.request('GET', '/health')
                    resp = conn.getresponse()
                    resp.read()
                finally:
                    conn.close()

            worker = threading.Thread(target=_slow_call, daemon=True)
            worker.start()
            self.assertTrue(entered.wait(timeout=3))

            conn2 = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=5)
            try:
                conn2.request('GET', '/health')
                resp2 = conn2.getresponse()
                body2 = resp2.read()
                self.assertEqual(resp2.status, 503)
                self.assertIn(b'Server busy', body2)
            finally:
                conn2.close()
            release.set()
            worker.join(timeout=5)
        finally:
            release.set()
            self._stop_server(server, thread)

    def test_parse_args_validates_bounds_and_env(self):
        with patch.dict(
            os.environ,
            {
                'LHD_PORT': '9001',
                'LHD_DISK': '/tmp',
                'LHD_INTERVAL': '20',
                'LHD_SERVICES': 'docker.service, ssh.service',
                'LHD_DEMO': 'true',
                'LHD_MAX_CONNECTIONS': '16',
            },
            clear=False,
        ):
            args = dashboard.parse_args([])
            self.assertEqual(args.port, 9001)
            self.assertEqual(args.disk, '/tmp')
            self.assertEqual(args.interval, 20)
            self.assertEqual(args.services, ['docker.service', 'ssh.service'])
            self.assertTrue(args.demo)
            self.assertEqual(args.max_connections, 16)

        for bad_argv in (
            ['--port', '0'],
            ['--port', '70000'],
            ['--interval', '4'],
            ['--services', '../evil.service'],
            ['--services', *(f's{i}.service' for i in range(9))],
            ['--max-connections', '0'],
        ):
            with (
                contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit),
            ):
                dashboard.parse_args(bad_argv)

        with (
            patch.dict(os.environ, {'LHD_PORT': 'not-an-int'}, clear=False),
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit),
        ):
            dashboard.parse_args([])

    def test_run_server_graceful_stop_event(self):
        collector = dashboard.Collector(15, '/', [], True)
        stop_event = threading.Event()
        port = _free_port()
        stdout_buf = io.StringIO()

        def _run() -> None:
            with contextlib.redirect_stdout(stdout_buf):
                dashboard.run_server(collector, port, 8, stop_event)

        runner = threading.Thread(target=_run, daemon=True)
        runner.start()
        deadline = time.monotonic() + 5
        ready = False
        while time.monotonic() < deadline:
            try:
                with urlopen(f'http://127.0.0.1:{port}/health', timeout=1) as resp:
                    if resp.status == 200:
                        ready = True
                        break
            except OSError:
                time.sleep(0.05)
        self.assertTrue(ready)
        stop_event.set()
        runner.join(timeout=5)
        self.assertFalse(runner.is_alive())
        self.assertIn(f'http://127.0.0.1:{port}', stdout_buf.getvalue())

    def test_subprocess_graceful_sigterm_shutdown(self):
        port = _free_port()
        proc = subprocess.Popen(
            [
                sys.executable,
                str(Path(dashboard.__file__).resolve()),
                '--demo',
                '--port',
                str(port),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            deadline = time.monotonic() + 5
            ready = False
            while time.monotonic() < deadline:
                try:
                    with urlopen(f'http://127.0.0.1:{port}/health', timeout=1) as resp:
                        if resp.status == 200:
                            ready = True
                            break
                except OSError:
                    time.sleep(0.05)
            self.assertTrue(ready, 'Dashboard process did not become ready in time')
            proc.send_signal(signal.SIGTERM)
            exit_code = proc.wait(timeout=5)
            self.assertEqual(exit_code, 0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()


if __name__ == '__main__':
    unittest.main()
