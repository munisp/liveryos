-- 020_profitability_views.sql — DDPortugal BRD FIN-05 / KPI-03 / KPI-07.
--
-- The profitability engine (livery_core/profitability) writes two
-- projections at billing close:
--   livery_booking_contribution — one row per closed booking with the
--     revenue/cost/contribution breakdown and the policy version used
--     (FIN-03: formula is documented and consistent — the version is on
--     every row, so numbers produced under old policies stay
--     distinguishable).
--   livery_vehicle_day — one row per vehicle per day with booked /
--     downtime / available minutes (from fleet.utilisation_report).
-- Metabase reads ONLY the v_bi_* views (read-only boundary service).
-- Currency rows are side-by-side and NEVER summed across currencies.

CREATE TABLE IF NOT EXISTS livery_booking_contribution (
    tenant              text        NOT NULL,
    booking_ref         text        NOT NULL,
    closed_on           date        NOT NULL,
    currency            text        NOT NULL,
    revenue_minor       bigint      NOT NULL,
    commission_minor    bigint      NOT NULL DEFAULT 0,
    discounts_minor     bigint      NOT NULL DEFAULT 0,
    direct_costs_minor  bigint      NOT NULL DEFAULT 0,
    allocated_minor     bigint      NOT NULL DEFAULT 0,
    contribution_minor  bigint      NOT NULL,
    margin_pct          numeric(7,2) NOT NULL,
    policy_version      text        NOT NULL,
    partner_ref         text        NOT NULL DEFAULT '',
    channel             text        NOT NULL DEFAULT '',
    demand_origin       text        NOT NULL DEFAULT 'unknown',
    vehicle_ref         text        NOT NULL DEFAULT '',
    chauffeur_ref       text        NOT NULL DEFAULT '',
    PRIMARY KEY (tenant, booking_ref)
);

CREATE TABLE IF NOT EXISTS livery_vehicle_day (
    tenant              text        NOT NULL,
    vehicle_ref         text        NOT NULL,
    day                 date        NOT NULL,
    booked_minutes      integer     NOT NULL DEFAULT 0,
    downtime_minutes    integer     NOT NULL DEFAULT 0,
    available_minutes   integer     NOT NULL DEFAULT 0,
    utilisation_pct     numeric(5,2) NOT NULL DEFAULT 0,
    PRIMARY KEY (tenant, vehicle_ref, day)
);

-- FIN-05: revenue AND contribution by partner / channel / vehicle /
-- chauffeur / period. Direct and allocated costs stay distinguishable
-- (FIN-04) — they are separate columns, never pre-merged.
CREATE OR REPLACE VIEW v_bi_contribution_by_partner AS
SELECT tenant, partner_ref, currency,
       date_trunc('month', closed_on)::date AS month,
       count(*)                              AS bookings,
       sum(revenue_minor)                    AS revenue_minor,
       sum(commission_minor)                 AS commission_minor,
       sum(direct_costs_minor)               AS direct_costs_minor,
       sum(allocated_minor)                  AS allocated_minor,
       sum(contribution_minor)               AS contribution_minor,
       round(avg(margin_pct), 2)             AS avg_margin_pct
FROM livery_booking_contribution
GROUP BY tenant, partner_ref, currency, month;

CREATE OR REPLACE VIEW v_bi_contribution_by_channel AS
SELECT tenant, channel, demand_origin, currency,
       date_trunc('month', closed_on)::date AS month,
       count(*)                              AS bookings,
       sum(revenue_minor)                    AS revenue_minor,
       sum(contribution_minor)               AS contribution_minor
FROM livery_booking_contribution
GROUP BY tenant, channel, demand_origin, currency, month;

-- BRD §6 commercial control made visible: commission-eligible demand
-- vs existing business, side by side, auditable per row upstream.
CREATE OR REPLACE VIEW v_bi_demand_attribution AS
SELECT tenant, demand_origin, currency,
       date_trunc('month', closed_on)::date AS month,
       count(*)                              AS bookings,
       sum(revenue_minor)                    AS revenue_minor
FROM livery_booking_contribution
GROUP BY tenant, demand_origin, currency, month;

-- KPI-07: fleet utilisation and downtime.
CREATE OR REPLACE VIEW v_bi_vehicle_utilisation AS
SELECT tenant, vehicle_ref,
       date_trunc('month', day)::date AS month,
       sum(booked_minutes)             AS booked_minutes,
       sum(downtime_minutes)           AS downtime_minutes,
       sum(available_minutes)          AS available_minutes,
       round(avg(utilisation_pct), 2)  AS avg_utilisation_pct
FROM livery_vehicle_day
GROUP BY tenant, vehicle_ref, month;
