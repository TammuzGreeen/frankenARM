"""UARM-only loopback-published bridge into an existing private Ollama network.

No keys, devices, photographs on disk, Docker socket, or unrelated API routes.
The host binds the published port to loopback only in Compose.
"""
import argparse
import ipaddress
import json
import os
import socket
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


class Bridge(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, upstream, timeout=1200):
        parsed = urlsplit(upstream)
        if (parsed.scheme != 'http' or not parsed.hostname or not parsed.port or
                parsed.username or parsed.password or parsed.path not in ('', '/') or
                parsed.query or parsed.fragment):
            raise ValueError('invalid internal Ollama upstream')
        addresses = socket.getaddrinfo(parsed.hostname, parsed.port, type=socket.SOCK_STREAM)
        if not addresses or any(not (ipaddress.ip_address(item[4][0]).is_private or
                                     ipaddress.ip_address(item[4][0]).is_loopback)
                                for item in addresses):
            raise ValueError('Ollama upstream must resolve exclusively to private addresses')
        self.upstream, self.timeout = upstream.rstrip('/'), timeout
        super().__init__(address, Handler)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != '/api/tags':
            self.send_error(404)
            return
        self._forward('GET')

    def do_POST(self):
        if self.path != '/api/chat':
            self.send_error(404)
            return
        self._forward('POST')

    def _forward(self, method):
        try:
            length = int(self.headers.get('Content-Length', '-1')) if method == 'POST' else 0
            if not 0 <= length <= 24 * 1024 * 1024:
                raise ValueError('invalid request size')
            data = self.rfile.read(length) if length else None
            req = urllib.request.Request(self.server.upstream + self.path, data=data,
                                          headers={'Content-Type': 'application/json'}, method=method)
            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, *args):
                    raise ValueError('Ollama redirected local request')
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
            with opener.open(req, timeout=self.server.timeout) as response:
                body = response.read(1024 * 1024 + 1)
                if len(body) > 1024 * 1024:
                    raise ValueError('oversized Ollama response')
                code = response.status
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (OSError, ValueError) as exc:
            if isinstance(exc, TimeoutError) or isinstance(getattr(exc, 'reason', None), TimeoutError):
                self.send_error(504, 'local Ollama did not answer in time')
            else:
                self.send_error(502, 'local Ollama unavailable')

    def log_message(self, *_):
        pass  # Never log images, prompts, URLs, model responses or credentials.


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=int(os.environ.get('UARM_OLLAMA_BRIDGE_PORT', '18738')))
    args = parser.parse_args()
    upstream = os.environ.get('UARM_OLLAMA_UPSTREAM', '')
    if not upstream:
        parser.error('UARM_OLLAMA_UPSTREAM is required')
    timeout = int(os.environ.get('UARM_OLLAMA_BRIDGE_TIMEOUT') or 1200)
    with Bridge(('0.0.0.0', args.port), upstream, timeout=timeout) as server:
        server.serve_forever()


if __name__ == '__main__':
    main()
