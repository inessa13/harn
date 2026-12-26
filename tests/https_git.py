"""Local smart HTTP backend with a TLS tunnel for Git credential tests."""

import base64
import os
import shutil
import ssl
import subprocess
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlsplit

import pytest


@contextmanager
def https_git(tmp_path, host, username, token):
    if not shutil.which("openssl"):
        pytest.skip("requires openssl to issue a local test certificate")

    cert, key = tmp_path / "cert", tmp_path / "key"
    subprocess.run(["openssl", "req", "-new", "-x509", "-nodes", "-newkey", "rsa:2048", "-days", "1",
                    "-subj", f"/CN={host}", "-addext", f"subjectAltName=DNS:{host}",
                    "-keyout", key, "-out", cert], capture_output=True, check=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    expected = "Basic " + base64.b64encode(f"{username}:{token}".encode()).decode()
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_CONNECT(self):
            # Terminate the test tunnel locally so Git sees the exact production hostname.
            assert self.path == f"{host}:443"
            self.send_response_only(200)
            self.end_headers()
            with context.wrap_socket(self.connection, server_side=True) as tls:
                Handler(tls, self.client_address, self.server)

        def do_GET(self):
            url = urlsplit(self.path)
            auth = self.headers.get("Authorization")
            requests.append((url.path, auth == expected))
            if auth != expected:
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="Git"')
                self.send_header("Content-Length", "0")
                self.end_headers()
            elif self.server.status != 200:
                self.send_response(self.server.status)
                self.send_header("Location", f"https://{host}/other/api.git/info/refs")
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                response = subprocess.check_output(["git", "http-backend"], input=body, env={
                    "PATH": os.defpath, "GIT_PROJECT_ROOT": str(tmp_path), "GIT_HTTP_EXPORT_ALL": "1",
                    "PATH_INFO": url.path, "QUERY_STRING": url.query, "REQUEST_METHOD": self.command,
                    "CONTENT_TYPE": self.headers.get("Content-Type", ""), "REMOTE_USER": "tester",
                })
                self.send_response_only(200)
                self.send_header("Content-Length", str(len(response.split(b"\r\n\r\n", 1)[1])))
                self.flush_headers()
                self.wfile.write(response)

        do_POST = do_GET

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.status = 200
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            yield server, cert, requests
        finally:
            server.shutdown()
            thread.join()


@contextmanager
def bitbucket_endpoint(tmp_path, monkeypatch, token):
    from harn import git_transport

    isolated = git_transport._isolated_environment
    with https_git(tmp_path, "bitbucket.org", "x-bitbucket-api-token-auth", token) as (server, cert, requests):
        def environment():
            return {**isolated(), "GIT_SSL_CAINFO": str(cert), "https_proxy": f"http://127.0.0.1:{server.server_port}"}

        monkeypatch.setattr(git_transport, "_isolated_environment", environment)
        yield server, requests
        assert all(path.startswith("/example/ui.git/") for path, _ in requests)
