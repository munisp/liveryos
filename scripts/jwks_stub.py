"""Dev JWKS stub — serves the embedded test RSA public key as a JWKS.

ONLY for local pair tests: the signing key is the checked-in test keypair
(tests/test_jwks.py), never a real realm key. Production uses Keycloak.

    python3 scripts/jwks_stub.py [port]   # default 8180
"""

import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]
                       / "apps" / "livery_core"))

import test_jwks  # noqa: E402

import base64  # noqa: E402


def jwks():
    def b64int(x):
        raw = x.to_bytes((x.bit_length() + 7) // 8, "big")
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    return {"keys": [{
        "kty": "RSA", "kid": test_jwks.KID, "use": "sig", "alg": "RS256",
        "n": b64int(test_jwks.N), "e": b64int(test_jwks.E)}]}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps(jwks()).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8180
    print(f"jwks stub on :{port} kid={test_jwks.KID}", flush=True)
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()
