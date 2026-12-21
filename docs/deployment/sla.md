# Service availability & performance commitments (NFR-05 / NFR-06)

Proposal for the DDPortugal operational release. These are NewWave's
commitments to document; values below are the proposed targets for
confirmation in the technical-design review.

## Availability (NFR-05)

- **Target:** 99.5% monthly availability for the booking, dispatch and
  tracking surfaces, measured on HTTP 5xx + health-probe failures.
- **Planned maintenance:** a weekly maintenance window Tuesday
  03:00–04:00 WET, announced ≥ 48h in advance; zero-downtime deploys
  are the default — the window is used only for schema migrations that
  need it.
- **Incident response:**
  - P1 (booking/dispatch down, money path affected): acknowledge 15 min,
    workaround 2h, resolution target 8h.
  - P2 (degraded non-core: BI, exports): acknowledge 4h, next business day.
- **Status communication:** incidents posted to the ops channel (n8n
  sidecar flows 01–11 already watch the money, saga, CI and payout
  surfaces — detection is automated, not anecdotal).

## Performance (NFR-06)

- **Targets (p95, production-like hardware per deployment guide):**
  - Booking creation / quote: ≤ 800 ms
  - Dispatch board load (day view, 200 jobs): ≤ 1.5 s
  - Passenger tracking page first load: ≤ 2.0 s on 4G
  - Position ingest → live update fan-out: ≤ 2 s
- **Expected load:** up to 10 concurrent dispatch/ops users, 500
  bookings/day peak season, 60 chauffeurs reporting position at 15 s
  intervals. Architecture headroom (site-per-tenant + CE autoscale)
  covers 10× without redesign (NFR-09).
- **Verification:** targets are checked in the staging smoke and the
  periodic performance runs (concierge-engine `docs/performance/`); a
  regression beyond 2× target pages ops via the n8n CI/staging watch.

## Backup & recovery (NFR-08, cross-reference)

Per `docs/deployment/backup-dr.md`: nightly backups, documented RPO ≤
24 h / RTO ≤ 4 h, restoration tested by `scripts/restore_verify.sh`.

## Honest boundary

These targets become commitments only after sign-off in technical
design and validation against the production-like staging environment.
Nothing above is claimed as measured production evidence yet — the
25k-row scale rehearsal and lifecycle sims are the current evidence
base, and the first live month establishes the real baseline.
