#!/usr/bin/env python3
"""Live checks. Run as root on the server; only sanitized results are printed."""
import base64
import json
from pathlib import Path
import socket
import ssl
import subprocess
import sys

TOKEN = json.loads(Path('/etc/codex-egress/client.json').read_text())['token']


def connect(host, port=443, password=TOKEN):
    connection = socket.create_connection(('127.0.0.1', 17891), timeout=12)
    connection.settimeout(15)
    header = ''
    if password is not None:
        credential = base64.b64encode(('codex:' + password).encode()).decode()
        header = 'Proxy-Authorization: Basic ' + credential + '\r\n'
    connection.sendall((f'CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n' + header + '\r\n').encode())
    response = b''
    while not response.endswith(b'\r\n\r\n') and len(response) < 16384:
        byte = connection.recv(1)
        if not byte:
            break
        response += byte
    return connection, response.split(b'\r\n')[0].decode(errors='replace')


def https_status(host, port=443, path='/'):
    raw, response = connect(host, port)
    try:
        if ' 200 ' not in response:
            return {'connected': False, 'proxyStatus': response[:80]}
        with ssl.create_default_context().wrap_socket(raw, server_hostname=host) as secure:
            secure.sendall(f'GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n'.encode())
            data = secure.recv(1024).split(b'\r\n')[0].decode(errors='replace')
            return {'connected': bool(data), 'tlsVerified': True, 'httpStatus': data[:80]}
    except Exception as exc:
        return {'connected': False, 'errorType': type(exc).__name__}
    finally:
        raw.close()


def main():
    checks = {}
    for name, password in [('noAuth', None), ('wrongAuth', 'invalid-test-password')]:
        sock, status = connect('chatgpt.com', password=password)
        sock.close()
        checks[name] = {'rejected': ' 407 ' in status or ' 403 ' in status, 'status': status}
    checks['official'] = https_status('chatgpt.com', path='/backend-api/codex/models?client_version=0.150.1')
    for name, host, port in [('otherDomain', 'example.com', 443), ('suffixTrick', 'chatgpt.com.example.com', 443), ('privateIP', '127.0.0.1', 443), ('publicIP', '1.1.1.1', 443), ('wrongPort', 'chatgpt.com', 80)]:
        checks[name] = https_status(host, port)
    checks['serviceActive'] = subprocess.run(['systemctl', 'is-active', '--quiet', 'codex-egress.service']).returncode == 0
    checks['serviceEnabled'] = subprocess.run(['systemctl', 'is-enabled', '--quiet', 'codex-egress.service']).returncode == 0
    checks['ordinaryUserCannotReadSecrets'] = all(subprocess.run(['runuser', '-u', 'qqcodex', '--', 'test', '-r', p]).returncode != 0 for p in ('/etc/codex-egress/config.json', '/etc/codex-egress/client.json'))
    checks['allPassed'] = (
        all(checks[x]['rejected'] for x in ('noAuth', 'wrongAuth'))
        and checks['official'].get('tlsVerified', False)
        and ' 401 ' in checks['official'].get('httpStatus', '')
        and all(not checks[x]['connected'] for x in ('otherDomain', 'suffixTrick', 'privateIP', 'publicIP', 'wrongPort'))
        and all(checks[x] for x in ('serviceActive', 'serviceEnabled', 'ordinaryUserCannotReadSecrets'))
    )
    print(json.dumps(checks, indent=2))
    return 0 if checks['allPassed'] else 1


if __name__ == '__main__':
    sys.exit(main())
