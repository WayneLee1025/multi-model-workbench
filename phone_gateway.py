"""Owner-only loopback bridge for Tailscale Serve HTTPS."""

import argparse
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

APP_PORT = 8775
BRIDGE_PORT = 18775
HTTPS_PORT = 8444


class Gateway(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def relay(self):
        origin = self.server.remote_origin
        if self.headers.get_all('Tailscale-User-Login') != [self.server.owner]:
            return self.send_error(403, 'Paired account required')
        if self.headers.get('Host') not in (origin.removeprefix('https://'), f'127.0.0.1:{self.server.server_port}'):
            return self.send_error(403)
        if self.command != 'GET' and self.headers.get_all('Origin') != [origin]:
            return self.send_error(403, 'Origin mismatch')
        if not self.path.startswith('/') or self.path.startswith('//') or self.headers.get('Transfer-Encoding'):
            return self.send_error(400)
        try:
            lengths = self.headers.get_all('Content-Length') or ['0']
            if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit():
                return self.send_error(400)
            size = int(lengths[0])
            if size > 160000:
                return self.send_error(413)
        except ValueError:
            return self.send_error(400)
        local = f'127.0.0.1:{APP_PORT}'
        upstream = http.client.HTTPConnection('127.0.0.1', APP_PORT, timeout=40)
        try:
            headers = {'Host': local, 'Origin': 'http://' + local, 'Content-Type': 'application/json'}
            upstream.request(self.command, self.path, self.rfile.read(size) if size else None, headers)
            reply = upstream.getresponse()
            data = reply.read()
        except (OSError, http.client.HTTPException):
            return self.send_error(502, 'Start Agent Desk on the PC')
        finally:
            upstream.close()
        self.send_response(reply.status)
        for name in ('Content-Type', 'Content-Security-Policy', 'X-Content-Type-Options'):
            if reply.getheader(name):
                self.send_header(name, reply.getheader(name))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_DELETE = relay


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--enable', action='store_true', help='Enable private HTTPS for this bridge')
    args = parser.parse_args()
    cli = shutil.which('tailscale') or str(Path(os.environ['ProgramFiles']) / 'Tailscale/tailscale.exe')
    if not Path(cli).is_file():
        raise SystemExit('Install Tailscale on Windows first.')
    def get_status():
        probe = subprocess.run([cli, 'status', '--json'], capture_output=True, encoding='utf-8', timeout=15)
        try:
            return json.loads(probe.stdout)
        except ValueError:
            raise SystemExit('Open the Tailscale app and check the Windows service.') from None
    status = get_status()
    if status.get('BackendState') == 'NeedsLogin' and args.enable:
        subprocess.run([cli, 'login'], check=True)
        status = get_status()
    if status.get('BackendState') != 'Running':
        raise SystemExit('Complete Tailscale login first.')
    node = status['Self']
    owner = status['User'][str(node['UserID'])]['LoginName']
    dns = node['DNSName'].rstrip('.').lower()
    if not owner or not re.fullmatch(r'[a-z0-9.-]+\.ts\.net', dns):
        raise SystemExit('A personal account and a Tailscale DNS name are required.')
    host = f'{dns}:{HTTPS_PORT}'
    upstream = f'http://127.0.0.1:{BRIDGE_PORT}'
    with ThreadingHTTPServer(('127.0.0.1', BRIDGE_PORT), Gateway) as service:
        service.owner = owner
        service.remote_origin = 'https://' + host
        if args.enable:
            config = json.loads(subprocess.check_output([cli, 'serve', 'status', '--json'], encoding='utf-8')) or {}
            web = config.get('Web', {}).get(host, {}).get('Handlers', {})
            if config.get('AllowFunnel', {}).get(host):
                raise SystemExit('Choose a private port. Funnel already uses this port.')
            if str(HTTPS_PORT) in config.get('TCP', {}) and web != {'/': {'Proxy': upstream}}:
                raise SystemExit('Another service already uses this port.')
            subprocess.run([cli, 'serve', '--bg', f'--https={HTTPS_PORT}', upstream], check=True)
        print(service.remote_origin, flush=True)
        service.serve_forever()


if __name__ == '__main__':
    main()
