#!/usr/bin/env python3
"""Operator-run, no-echo UARM Web authentication check. Never writes secrets."""
import argparse
import base64
import getpass
import sys
import urllib.error
import urllib.request
from urllib.parse import urlsplit


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


def check(url, username, password):
    parts = urlsplit(url)
    if (parts.scheme not in ('http', 'https') or not parts.hostname or
            parts.username or parts.password or parts.query or parts.fragment or
            parts.path != '/api/status'):
        raise ValueError('an explicit UARM /api/status URL is required')
    token = base64.b64encode((username + ':' + password).encode('utf-8')).decode('ascii')
    request = urllib.request.Request(url, headers={'Authorization': 'Basic ' + token}, method='GET')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
    try:
        with opener.open(request, timeout=10) as response:
            return response.status, response.status == 200
    except urllib.error.HTTPError as error:
        status = error.code
        error.close()
        return status, False
    except (OSError, ValueError):
        return None, False


def main():
    parser = argparse.ArgumentParser(description='Check UARM authentication without storing the password')
    parser.add_argument('--url', default='http://192.168.9.119:18736/api/status',
                        help='exact trusted UARM status URL (no redirects followed)')
    parser.add_argument('--user', default='uarm')
    parser.add_argument('--allow-http-lan', action='store_true',
                        help='acknowledge that HTTP Basic is unencrypted on the LAN')
    args = parser.parse_args()
    url = urlsplit(args.url)
    if (url.scheme == 'http' and url.hostname not in ('127.0.0.1', '::1', 'localhost')
            and not args.allow_http_lan):
        parser.error('HTTP Basic over LAN is unencrypted; use TLS or explicitly pass --allow-http-lan')
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        parser.error('run interactively in a local terminal; password input must not be piped')
    try:
        if not args.user or ':' in args.user:
            raise ValueError('invalid username')
        password = getpass.getpass('UARM Web password (not echoed): ')
        status, success = check(args.url, args.user, password)
    except (ValueError, EOFError, KeyboardInterrupt):
        status, success = None, False
    print(f'HTTP status: {status if status is not None else "unavailable"}')
    print(f'Authentication succeeded: {str(success).lower()}')
    return 0 if success else 1


if __name__ == '__main__':
    sys.exit(main())
