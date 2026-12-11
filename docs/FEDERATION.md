# Federation — CE ↔ LiveryOS via Keycloak

The third leg of the integration seam (farm_in affiliate + event subscriber
are covered by `contracts/ce-liveryos/`). This document describes how
concierge-engine authenticates to LiveryOS tenants.

## Token flow

```
concierge-engine                      Keycloak (liveryos realm)              LiveryOS
      |                                        |                                |
      |-- client_credentials (client_id= ------>|                                |
      |   concierge-engine, secret)             |                                |
      |<-- RS256 JWT (300s) --------------------|                                |
      |    claims: iss, role=demand_partner,    |                                |
      |    org_id, org_name, exp/iat, kid       |                                |
      |------------------------------------------+----------------------------->|
      |                                 Authorization: Bearer <jwt>             |
      |                                                                        |
      |              JwksVerifier: fetch JWKS (kid cache, 1 refresh),           |
      |              verify RS256 in-process, enforce exp/iat/nbf,              |
      |              then validate_federation_claims: issuer allowlist,         |
      |              role, org_id, expiry -> FederationClaims                   |
```

## Components

- **Realm**: `infra/keycloak/realm-liveryos.json`, imported on boot
  (`--import-realm`, mounted from `infra/keycloak/`). Token lifespan 300s —
  short-lived by design; CE refreshes per request batch, never hoards.
- **Client**: `concierge-engine` — confidential, service accounts only
  (no user flows, no implicit, no password grant). Hardcoded-claim mappers
  emit `org_id` / `org_name` / `role` into the access token.
- **Verifier**: `livery_core.bridge.JwksVerifier` — pure-Python RS256
  (PKCS#1 v1.5 + SHA-256), zero dependencies, wired into `ConciergeBridge`
  as `claims_verifier`. Fail-closed everywhere: unknown kid → one JWKS
  refresh → refuse; `alg=none`/HS-confusion → refuse; expired / future /
  >1h lifetime / future-nbf → refuse.

## Honesty notes

- Signature verification is REAL and in-process — not delegated to a
  gateway assumption. A gateway (e.g. an ingress JWT filter) may still
  verify first as defense-in-depth, but LiveryOS never trusts a token on
  structure alone.
- `${CE_CLIENT_SECRET}` is environment-injected; the realm file holds a
  placeholder reference, never a real secret.
- Key rotation: realm keys rotate in Keycloak; verifiers pick up new keys
  on the single-refresh path. Old kids are refused once dropped from JWKS.

## Failure modes

| Failure | Behavior |
|---|---|
| Keycloak unreachable | JWKS fetch raises → onboarding refused (closed) |
| Unknown kid | one refresh, then `FederationError` |
| Tampered claims | RS256 check fails → `FederationError` |
| Expired token | refused at verifier AND at claims validation |
| Non-live tenant | refused by `ConciergeBridge._require_live` regardless of token validity |
