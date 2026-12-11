"""Review — the human labeling surface that feeds Jev calibration.

Calibration quality is bounded by label quality. This module is the
discipline layer between the raw decision log and a human reviewer:

- Only ACTIVE stakeholders holding `reviews.label` may see or label
  the queue (owners and dispatchers — the people who know what the
  customer actually wanted).
- Every label requires a named reviewer and a reason. An anonymous
  override is not review; a label without a reason cannot be audited.
- Labels are write-once (enforced by the decision log's guarded SQL);
  a conflict is surfaced to the reviewer, never resolved silently.
- Tenant isolation is absolute: a reviewer can only see and label
  rows for their own tenant.
"""

from .queue import (ReviewQueue, ReviewError, ReviewPermissionError,
                    PendingItem, ReviewStats, REVIEW_LABEL_PERMISSION)

__all__ = [
    "ReviewQueue", "ReviewError", "ReviewPermissionError",
    "PendingItem", "ReviewStats", "REVIEW_LABEL_PERMISSION",
]
