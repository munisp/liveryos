"""Livery Event Outbox — document class (Phase AM).

Append-only delivery queue. Producers insert; the scheduled dispatcher
(adapters/frappe_outbox.dispatch_pending) owns every status transition.
No business rules here — validation lives in the dispatcher tests.
"""

from __future__ import annotations

try:
    from frappe.model.document import Document  # noqa: PLC0415 bench only
except ImportError:  # pytest without a bench — the JSON is what matters
    class Document:  # type: ignore[no-redef]
        pass


class LiveryEventOutbox(Document):
    def before_insert(self):  # pragma: no cover — bench only
        # the queue is append-only: nobody edits someone else's row
        if self.status not in (None, "Pending"):
            raise ValueError("outbox rows are born Pending — never "
                             "pre-published")
