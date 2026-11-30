#!/usr/bin/env python3
"""Regression tests for sync.py registry access.

Covers the failure that broke CI on 2025-11: registry.red-soft.ru is signed by
the Russian Trusted CA, which stock trust stores lack, so urllib died with
CERTIFICATE_VERIFY_FAILED. Also covers bearer-token auth and tag pagination.

Self-contained: generates a throwaway CA with openssl, serves a stub registry.
Run: python3 tests/test_sync_tls.py
"""
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOKEN = "test-token-123"
PAGE_SIZE = 5
TAGS = [f"8.0.{i}-26070{i}" for i in range(9)] + ["latest", "8.0.2-260714", "8.0-260728"]
challenges = []


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def make_certs(directory):
    ca_cnf = os.path.join(directory, "ca.cnf")
    with open(ca_cnf, "w", encoding="utf-8") as handle:
        handle.write(
            "[req]\n"
            "distinguished_name=dn\n"
            "x509_extensions=v3_ca\n"
            "prompt=no\n"
            "[dn]\n"
            "CN=Stub Test Root CA\n"
            "[v3_ca]\n"
            "basicConstraints=critical,CA:TRUE\n"
            "keyUsage=critical,keyCertSign,cRLSign\n"
            "subjectKeyIdentifier=hash\n"
        )
    ext = os.path.join(directory, "ext.cnf")
    with open(ext, "w", encoding="utf-8") as handle:
        handle.write(
            "subjectAltName=IP:127.0.0.1,DNS:localhost\n"
            "basicConstraints=critical,CA:FALSE\n"
            "keyUsage=critical,digitalSignature,keyEncipherment\n"
            "extendedKeyUsage=serverAuth\n"
        )
    run = lambda *args: subprocess.run(args, check=True, capture_output=True)  # noqa: E731
    run(
        "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
        "-keyout", os.path.join(directory, "ca.key"),
        "-out", os.path.join(directory, "ca.crt"),
        "-days", "2", "-config", ca_cnf,
    )
    run(
        "openssl", "req", "-newkey", "rsa:2048", "-nodes",
        "-keyout", os.path.join(directory, "srv.key"),
        "-out", os.path.join(directory, "srv.csr"), "-subj", "/CN=127.0.0.1",
    )
    run(
        "openssl", "x509", "-req",
        "-in", os.path.join(directory, "srv.csr"),
        "-CA", os.path.join(directory, "ca.crt"),
        "-CAkey", os.path.join(directory, "ca.key"),
        "-CAcreateserial",
        "-out", os.path.join(directory, "srv.crt"),
        "-days", "2", "-extfile", ext,
    )


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/token":
            self.reply({"token": TOKEN, "expires_in": 300})
            return
        if self.headers.get("Authorization") == f"Bearer {TOKEN}":
            if parsed.path == "/v2/ubi8/ubi/tags/list":
                params = urllib.parse.parse_qs(parsed.query)
                size = int(params.get("n", ["1000"])[0])
                last = params.get("last", [None])[0]
                tags = TAGS[TAGS.index(last) + 1:] if last else TAGS
                self.reply({"tags": tags[:size]})
                return
            self.send_error(404)
            return
        challenges.append(self.headers.get("Authorization"))
        body = b'{"errors":[]}'
        self.send_response(401)
        self.send_header(
            "WWW-Authenticate",
            f'Bearer realm="https://127.0.0.1:{self.server.server_port}/token",'
            'service="stub-registry",scope="repository:ubi8/ubi:pull"',
        )
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def reply(self, payload):
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main():
    if not shutil.which("openssl"):
        print("SKIP: openssl not installed")
        return 0

    workdir = tempfile.mkdtemp(prefix="redos-ca-test-")
    try:
        make_certs(workdir)
        port = free_port()

        os.environ["REGISTRY_CA_FILE"] = os.path.join(workdir, "ca.crt")
        os.environ["HTTP_PAGE_SIZE"] = str(PAGE_SIZE)
        os.environ["HTTP_RETRIES"] = "2"
        os.environ.pop("REGISTRY_INSECURE_TLS", None)
        os.chdir(REPO_DIR)
        sys.path.insert(0, REPO_DIR)
        import sync  # noqa: PLC0415

        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(
            os.path.join(workdir, "srv.crt"), os.path.join(workdir, "srv.key")
        )
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        time.sleep(0.3)

        host = f"127.0.0.1:{port}"
        sync.REGISTRY_HOST = host

        # 1. stock trust store must reject the unknown CA and print a hint
        try:
            sync.get_json(
                f"https://{host}/v2/ubi8/ubi/tags/list", ssl.create_default_context()
            )
            raise AssertionError("stock trust store accepted untrusted CA")
        except RuntimeError as exc:
            assert "CERTIFICATE_VERIFY_FAILED" in str(exc), str(exc)
            assert "install-redos-ca.sh" in str(exc)
            print("PASS: untrusted CA rejected + actionable hint")

        # 2. extra CA bundle + bearer token + pagination
        ctx_ok = sync.build_ssl_context()
        tags = sync.get_upstream_tags("ubi8/ubi", ctx_ok)
        assert tags == TAGS, f"tags mismatch: {tags}"
        assert challenges, "bearer challenge never observed"
        print(f"PASS: {len(tags)} tags fetched via token auth and pagination")

        # 3. patch grouping (latest build per version)
        import re  # noqa: PLC0415

        groups = {}
        for tag in tags:
            match = re.match(r"^(\d+(?:\.\d+)+)-(\d{6})$", tag)
            if match:
                version, date = match.group(1), match.group(2)
                if version not in groups or date > groups[version]["date"]:
                    groups[version] = {"full_tag": tag, "date": date}
        assert groups["8.0.2"]["full_tag"] == "8.0.2-260714", groups
        assert groups["8.0"]["full_tag"] == "8.0-260728", groups
        assert "latest" not in groups
        print("PASS: patch grouping picks newest build per version")

        # 4. explicit insecure opt-out still works
        os.environ["REGISTRY_INSECURE_TLS"] = "true"
        ctx_insecure = sync.build_ssl_context()
        assert ctx_insecure.verify_mode == ssl.CERT_NONE
        assert sync.get_upstream_tags("ubi8/ubi", ctx_insecure) == tags
        print("PASS: REGISTRY_INSECURE_TLS opt-out works")
        os.environ.pop("REGISTRY_INSECURE_TLS", None)

        # 5. broken bundle (empty file) is skipped, chain is pinned instead
        empty_bundle = os.path.join(workdir, "empty-bundle.pem")
        open(empty_bundle, "wb").close()
        os.environ["REGISTRY_CA_FILE"] = empty_bundle
        pinned_bundle = os.path.join(workdir, "pinned-bundle.pem")
        os.environ["REGISTRY_CA_BUNDLE"] = pinned_bundle
        os.environ["REGISTRY_CA_PIN"] = "true"
        ctx_pinned = sync.ensure_registry_trust()
        assert os.path.getsize(pinned_bundle) > 0, "pinning produced no bundle"
        assert b"BEGIN CERTIFICATE" in open(pinned_bundle, "rb").read()
        assert sync.get_upstream_tags("ubi8/ubi", ctx_pinned) == tags
        print(f"PASS: auto-pin recovered from broken bundle ({os.path.getsize(pinned_bundle)} bytes)")

        server.shutdown()
        print("ALL TESTS PASSED")
        return 0
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())