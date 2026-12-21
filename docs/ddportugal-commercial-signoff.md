# DDPortugal — §6 commercial sign-off sheet

Per BRD §6, the platform hard-codes no commercial assumptions. The
following policy objects are live in code; DDPortugal must approve the
VALUES before the operational release. Each row names the code object,
the fields awaiting sign-off, and the current default.

## SIGN-OFF items

| # | Code object | Fields requiring DDPortugal values | Default in code |
|---|---|---|---|
| 1 | `ContributionPolicy` (profitability/contribution.py) | `version`, `direct_categories` (which cost categories count as direct), `commission_base` (`gross_before_discount` \| `net_after_discount`) | version `ddpt-2026-01`, all transport cost categories direct, gross-before-discount |
| 2 | `CancellationPolicy` (dispatch/cancellation.py) | `free_until_hours`, `late_fee_type` + `late_fee_value`, `no_show_fee_type` + `no_show_fee_value` | 24h free window; 50% late; 100% no-show |
| 3 | `PartnerPolicy.credit_limit_minor` (partner_policy.py) | per-partner credit limit (monthly account) and booking cut-off minutes | unlimited / none until set |
| 4 | Commission base & demand rules (attribution.py) | confirm that only `platform_generated` and `partner_referred` demand attracts demand-generation commission; `existing_business` and `unknown` do not | enforced in code per BRD §6 |
| 5 | `IncentiveProgram` + `GrowthTier` (incentives.py) | per-partner baseline, annual target, tier thresholds (bp growth), service-credit amounts and expiry | example tiers 10/25/50% |
| 6 | `OverheadPool` + `AllocationMethod` (profitability/allocation.py) | which overheads are allocated, the period, and the method (`per_booking` \| `per_hour` \| `per_km`) | none — allocation runs only with a signed-off pool |
| 7 | VAT rates (concierge-engine tax.go / pt_invoicing.py) | PT VAT rates per service category (transport 6% vs 23% where applicable) and rounding rule | rates carried per invoice line; per-line rounding |
| 8 | Pricing rules catalog (rate_engine) | fixed route / distance / duration / hourly disposal basis per service, vehicle category surcharges, seasonality windows | reproducible via `parity_replay` |

## Process

1. DDPortugal fills the value column for items 1–8 (workshop with NewWave).
2. Values are entered as DATA (policy objects), each change audited
   (actor, time, reason) per NFR-04.
3. Acceptance re-runs `scripts/dd_acceptance.py` — the report must stay
   green with the signed-off values.

Signed (DDPortugal): ____________________  Date: ____________
Signed (NewWave):    ____________________  Date: ____________
