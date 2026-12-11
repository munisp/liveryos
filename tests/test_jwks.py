"""JWKS federation verifier tests — RS256 verified in-process, fail-closed.

The embedded keypair is TEST-ONLY (generated for this suite, used nowhere
else). Signing here is pure Python too: the suite proves the seam without
needing cryptography/PyJWT in CI.
"""

import base64
import hashlib
import json
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "livery_core"))

from livery_core.bridge import (  # noqa: E402
    BridgeError, ConciergeBridge, FederationError, JwksVerifier)
from livery_core.bridge.jwks import rs256_verify  # noqa: E402
from livery_core.onboarding.apikeys import ApiKeyStore  # noqa: E402

# TEST-ONLY keypair (openssl-generated for this suite; never used elsewhere)
N = 23555214382157969404544217586403132773553800535200640351897743075238246256835888186438593662905277132553872949885737781275045433910031236867968401453170395866823847672004009374078628995790828276755977534653817148699504693128283233701308703586294615368855394487803292956342764974282806155537833118996416875083645669018692414844505919463286010455525659635022575492475742080184438805816359391289885051122895102132062979357045119402967650446874097911134777878301171136294727522447521895444969461107418078568683904385995011468224454828399679635888983067626287249620783881622262302855912936612919275072654217081446942371253
E = 65537
D = 2779833023104586338512536656661709105602308341690580170616066029565915530340616265711929033024476855249016461886472792999779058352055466282345615590264783774554562214584082419113899572923618926705523891044696664209975192224658202240785309683267453940774979550746793697416635335800338640897027416582968967394194255812922501344273861370755790782846280655204637809729249150065408265474540404374156635536062814199033995662402635180610399835105863509008926390116540939496527944929738694317061528441164026254501115000049833469021930516577797118894848528441817346945663529519713317635934374906553938994486582828379821210225
# a second, unrelated modulus — tokens signed with the wrong key must fail
WRONG_N = 24353186442005549671083557514008817467163743777909077283818230700445093333587137481231033410389126289031822649934581879258596112576899633337809847284820749603260461318048826426966943192148532972191836902954180627755063880277537886865646335772329190750122145950098145873943359371838486488282608394974372485267114235940780050878650527808166570052291986935661181178648536079663278640550270872974069086780840639205048147287470366129634006039981766137429130931714653896125513255727208435010744051749963942859212615650676703831372827521496280998013207500935937935136637660670529438407167010228072243313195286938975044136871
KID = "test-realm-key-1"
JWKS = {"keys": [{
    "kty": "RSA", "kid": KID, "alg": "RS256", "use": "sig",
    "n": base64.urlsafe_b64encode(
        N.to_bytes((N.bit_length() + 7) // 8, "big")).rstrip(b"=").decode(),
    "e": base64.urlsafe_b64encode(b"\x01\x00\x01").rstrip(b"=").decode(),
}]}
ISSUER = "https://keycloak.liveryos.example/realms/lisboa_prime"
NOW = 1765450000  # fixed clock for determinism


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def sign_rs256(message: bytes, d: int = D, n: int = N) -> bytes:
    k = (n.bit_length() + 7) // 8
    t = bytes.fromhex("3031300d060960864801650304020105000420") + \
        hashlib.sha256(message).digest()
    ps = b"\xff" * (k - len(t) - 3)
    em = b"\x00\x01" + ps + b"\x00" + t
    s = pow(int.from_bytes(em, "big"), d, n)
    return s.to_bytes(k, "big")


def make_token(claims: dict, *, header: dict = None, d: int = D,
               sign: bool = True) -> str:
    hdr = {"alg": "RS256", "typ": "JWT", "kid": KID}
    if header:
        hdr.update(header)
    h = _b64(json.dumps(hdr, separators=(",", ":")).encode())
    p = _b64(json.dumps(claims, separators=(",", ":")).encode())
    if not sign:
        return f"{h}.{p}."
    return f"{h}.{p}.{_b64(sign_rs256(f'{h}.{p}'.encode(), d=d))}"


def valid_claims(**over):
    claims = {
        "iss": ISSUER, "sub": "ce-service-account",
        "aud": "liveryos", "role": "demand_partner",
        "org_id": "ce-org-0001", "org_name": "Concierge Engine",
        "iat": NOW - 60, "exp": NOW + 300, "kid": KID,
    }
    claims.update(over)
    return claims


def verifier(fetch=None, now=lambda: NOW):
    calls = []

    def tracking_fetch(url):
        calls.append(url)
        return fetch(url) if fetch else JWKS

    v = JwksVerifier("https://keycloak.liveryos.example/realms/lisboa_prime"
                     "/protocol/openid-connect/certs",
                     fetch=tracking_fetch, now=now)
    return v, calls


def test_valid_token_verifies():
    v, _ = verifier()
    claims = v.verify(make_token(valid_claims()))
    assert claims["org_id"] == "ce-org-0001"
    assert claims["role"] == "demand_partner"


def test_tampered_payload_rejected():
    v, _ = verifier()
    token = make_token(valid_claims())
    h, p, s = token.split(".")
    forged = json.loads(base64.urlsafe_b64decode(p + "=="))
    forged["org_id"] = "attacker-org"
    p2 = _b64(json.dumps(forged).encode())
    with pytest.raises(FederationError, match="signature"):
        v.verify(f"{h}.{p2}.{s}")


def test_wrong_key_rejected():
    v, _ = verifier()
    token = make_token(valid_claims(), d=WRONG_N - 2)  # nonsense d
    with pytest.raises(FederationError, match="signature"):
        v.verify(token)


def test_alg_none_and_confusion_rejected():
    v, _ = verifier()
    token = make_token(valid_claims(), header={"alg": "none"}, sign=False)
    with pytest.raises(FederationError, match="RS256 only"):
        v.verify(token)
    hs = make_token(valid_claims(), header={"alg": "HS256"})
    with pytest.raises(FederationError, match="RS256 only"):
        v.verify(hs)


def test_expired_and_future_and_long_lived_rejected():
    v, _ = verifier()
    with pytest.raises(FederationError, match="expired"):
        v.verify(make_token(valid_claims(iat=NOW - 4000, exp=NOW - 100)))
    with pytest.raises(FederationError, match="future"):
        v.verify(make_token(valid_claims(iat=NOW + 120)))
    with pytest.raises(FederationError, match="lifetime"):
        v.verify(make_token(valid_claims(iat=NOW - 60, exp=NOW + 7200)))
    with pytest.raises(FederationError, match="nbf"):
        v.verify(make_token(valid_claims(nbf=NOW + 120)))


def test_unknown_kid_refreshes_once_then_fails_closed():
    rotated = {"keys": [dict(JWKS["keys"][0], kid="test-realm-key-2")]}
    v, calls = verifier(fetch=lambda url: rotated)
    with pytest.raises(FederationError, match="unknown kid"):
        v.verify(make_token(valid_claims()))
    assert len(calls) == 2  # initial load + exactly one refresh


def test_jwks_without_keys_fails_closed():
    v, _ = verifier(fetch=lambda url: {"keys": []})
    with pytest.raises(FederationError, match="no keys"):
        v.verify(make_token(valid_claims()))


def test_rs256_primitive_consistent():
    msg = b"liveryos federation test vector"
    sig = sign_rs256(msg)
    assert rs256_verify(N, E, sig, msg)
    assert not rs256_verify(N, E, sig, msg + b"!")
    assert not rs256_verify(WRONG_N, E, sig, msg)


def test_end_to_end_demand_partner_onboarding_with_real_signature():
    """JwksVerifier plugs into ConciergeBridge as the claims_verifier:
    a properly signed CE token onboards; a forged one never does."""
    v, _ = verifier()
    bridge = ConciergeBridge(
        api_keys=ApiKeyStore(), base_url="https://liveryos.example",
        allowed_issuers=frozenset({ISSUER}),
        tenant_status=lambda tenant: "live",
        claims_verifier=v.verify)
    onboarded = bridge.onboard_demand_partner(
        tenant="lisboa_prime", market="PT",
        ce_token=make_token(valid_claims()), ce_org_name="Concierge Engine",
        split_pct=Decimal("12.5"),
        now=datetime.fromtimestamp(NOW, tz=timezone.utc))
    assert onboarded.partner.partner_ref == "ce:ce-org-0001"
    assert onboarded.direction == "farm_in"

    forged = make_token(valid_claims(org_id="attacker-org"))
    h, p, s = forged.split(".")
    evil = json.loads(base64.urlsafe_b64decode(p + "=="))
    evil["org_id"] = "attacker-org-2"
    p2 = _b64(json.dumps(evil).encode())
    with pytest.raises(FederationError, match="signature"):
        bridge.onboard_demand_partner(
            tenant="lisboa_prime", market="PT", ce_token=f"{h}.{p2}.{s}",
            ce_org_name="Evil", split_pct=Decimal("50"),
            now=datetime.fromtimestamp(NOW, tz=timezone.utc))
