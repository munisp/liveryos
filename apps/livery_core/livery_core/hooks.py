"""Frappe hooks — thin wiring only. Business rules live in framework-free modules."""

app_name = "livery_core"
app_title = "LiveryOS Core"
app_publisher = "LiveryOS"
app_description = "Custom operational core: rate engine, dispatch board, affiliate engine, GA transition adapter"
app_email = "ops@liveryos.local"
app_license = "Proprietary"  # custom app — separately licensable from GPL-3.0 ERPNext (report Ch. 9 §9.2.1; counsel flag open)

required_apps = ["erpnext"]

# DocType CRUD events → domain events (report Ch. 5 §5.2.3 event catalog).
# Adapter modules translate DocType payloads into the canonical event shapes
# (booking.created, trip.assigned, trip.status_changed, invoice.paid) and push
# them onto the outbound webhook layer. No rules here.
doc_events = {
    "Sales Order": {
        "on_submit": "livery_core.adapters.booking_events.on_submit",
        "on_cancel": "livery_core.adapters.booking_events.on_cancel",
    },
    "Sales Invoice": {
        "on_submit": "livery_core.adapters.billing_events.on_submit",
    },
    "Payment Entry": {
        "on_submit": "livery_core.adapters.billing_events.on_payment",
    },
    "Livery Ride": {
        # dispatch lifecycle → trip.status_changed / trip.assigned for
        # subscribers (CE projection, boards, passenger tracking)
        "on_update": "livery_core.adapters.ride_events.on_update",
    },
}

# Scheduled jobs (report Ch. 2 §2.2.8 — ERPNext's scheduler is Class A substrate)
scheduler_events = {
    "cron": {
        # Phase AM: outbox drain — at-least-once delivery to CE with
        # backoff + dead-letter. Every 5 minutes plus on-demand.
        "*/5 * * * *": [
            "livery_core.adapters.frappe_outbox.dispatch_pending",
        ],
        # Phase AQ: weekly affiliate settlement statements — Monday 03:00,
        # emitted as affiliate.statement_ready events on the outbox.
        "0 3 * * MON": [
            "livery_core.api.statement_api.weekly_statements",
        ],
    },
    "hourly": [
        "livery_core.adapters.position_ingest.poll_traccar_fallback",  # fallback only; webhooks are primary
    ],
    "daily": [
        "livery_core.adapters.compliance.check_chauffeur_expiry",      # gap item 12: licence/medical expiry alerts
    ],
}

# Phase AM: the livery_* fields the adapters read on standard doctypes.
# Installed by `bench --site … migrate` (fixtures sync), never by hand.
fixtures = ["Custom Field"]
