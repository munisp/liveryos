"""Frappe hooks — thin wiring only. Business rules live in framework-free modules."""

app_name = "livery_core"
app_title = "LiveryOS Core"
app_publisher = "LiveryOS"
app_description = "Custom operational core: rate engine, dispatch board, affiliate engine, GA transition adapter"
app_email = "ops@liveryos.local"
app_license = "Proprietary"  # custom app — separately licensable from GPL-3.0 ERPNext (report Ch. 9 §9.2.1; counsel flag open)

required_apps = ["erpnext"]

# LiveryOS look: name, logo and colours on the sign-in page and in the back
# office, plus a LiveryOS home workspace (dispatch/workspace/liveryos).
app_logo_url = "/assets/livery_core/images/liveryos-mark.svg"
# Bump the number in the CSS file names on every change: Cloudflare caches /assets by path.
app_include_css = "/assets/livery_core/css/liveryos-desk-2.css"
web_include_css = "/assets/livery_core/css/liveryos-web-3.css"
web_include_js = "/assets/livery_core/js/liveryos-web-1.js"
website_context = {
    "favicon": "/assets/livery_core/images/liveryos-mark.svg",
    "splash_image": "/assets/livery_core/images/liveryos-mark.svg",
}
add_to_apps_screen = [
    {"name": "livery_core", "logo": "/assets/livery_core/images/liveryos-mark.svg", "title": "LiveryOS", "route": "/app/liveryos"}
]
after_migrate = ["livery_core.setup.branding.apply", "livery_core.setup.roles.apply"]

# DocType CRUD events → domain events (report Ch. 5 §5.2.3 event catalog).
# Adapter modules translate DocType payloads into the canonical event shapes
# (booking.created, trip.assigned, trip.status_changed, invoice.paid) and push
# them onto the outbound webhook layer. No rules here.
doc_events = {
    "Sales Order": {
        "on_submit": "livery_core.adapters.booking_events.on_submit",
        "on_cancel": "livery_core.adapters.booking_events.on_cancel",
    },
    # Ride settlement follows the invoice (dispatch/settlement.py): a paid
    # invoice settles its rides, a cancelled payment puts them back to PENDING.
    "Sales Invoice": {
        "on_submit": ["livery_core.adapters.billing_events.on_submit",
                      "livery_core.dispatch.settlement.on_sales_invoice"],
        "on_cancel": "livery_core.dispatch.settlement.on_sales_invoice",
    },
    "Payment Entry": {
        "on_submit": ["livery_core.adapters.billing_events.on_payment",
                      "livery_core.dispatch.settlement.on_payment_entry"],
        "on_cancel": "livery_core.dispatch.settlement.on_payment_entry",
    },
    "Journal Entry": {
        "on_submit": "livery_core.dispatch.settlement.on_journal_entry",
        "on_cancel": "livery_core.dispatch.settlement.on_journal_entry",
    },
    # Payout details: Verification of Payee / NIP name enquiry when a driver's payout account changes.
    "Driver": {
        "validate": "livery_core.dispatch.driver_payouts.validate",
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
            # Instant payouts left REQUESTED (rails down or not configured when asked).
            "livery_core.api.instant_payout_api.process_requested",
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
