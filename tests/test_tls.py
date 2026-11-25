"""Mise against a real HTTPS server with a self-signed certificate."""

import http.server
import json
import shutil
import ssl
import subprocess
import threading

import pytest

from mise.config import ConfigError, Settings
from mise.mealie import MealieClient, MealieError

pytestmark = pytest.mark.skipif(not shutil.which("openssl"), reason="needs openssl to make a certificate")


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body = json.dumps({"id": "u1", "fullName": "Ryan", "householdSlug": "home"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def self_signed(tmp_path_factory):
    d = tmp_path_factory.mktemp("tls")
    cert, key = d / "cert.pem", d / "key.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=127.0.0.1",
         "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", str(key), "-out", str(cert)],
        check=True, capture_output=True,
    )
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"https://127.0.0.1:{server.server_address[1]}", str(cert)
    server.shutdown()


def test_self_signed_rejected_by_default(self_signed):
    url, _ = self_signed
    with pytest.raises(MealieError, match="MEALIE_CA_FILE"):
        MealieClient(url, "t", verify=Settings(mealie_url=url).mealie_verify).me()


def test_verify_off_accepts_self_signed(self_signed, monkeypatch):
    url, _ = self_signed
    monkeypatch.setenv("MEALIE_VERIFY_TLS", "false")
    assert MealieClient(url, "t", verify=Settings().mealie_verify).me()["fullName"] == "Ryan"


def test_ca_file_trusts_self_signed(self_signed, monkeypatch):
    url, cert = self_signed
    monkeypatch.setenv("MEALIE_CA_FILE", cert)
    client = MealieClient(url, "t", verify=Settings().mealie_verify)
    assert client.me()["fullName"] == "Ryan"
    # Clients acting as a person keep the same trust.
    assert client.with_token("other").me()["fullName"] == "Ryan"


def test_bad_ca_file_is_config_error(tmp_path, monkeypatch):
    monkeypatch.setenv("MEALIE_CA_FILE", str(tmp_path / "missing.pem"))
    with pytest.raises(ConfigError, match="MEALIE_CA_FILE"):
        Settings().mealie_verify
