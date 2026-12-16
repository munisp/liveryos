"""Operator-workflow tools (Phase 92) — dispatch-floor features learned
from incumbent platforms (LimoAnywhere comparison, 2026-12):

- duty.py — driver duty status + time clock + automated wake-up calls
- screen_pop.py — incoming-call screen pop (caller-ID → active booking)
- accounting_export.py — QuickBooks / ADP export bridge (file-based)
- airport_ops.py — airport greeter/crew-assignment manifests

Same platform rules as the rest of livery_core: transports are injected,
absence of wiring raises instead of faking, money is integer minor units,
and nothing claims a call/export/manifest was delivered when it wasn't.
"""
