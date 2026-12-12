"""Real-bench behaviour behind the `fr` seam.

The adapters and API modules are written (and tested, tests/fake_frappe.py)
against two assumptions the real Frappe does not share:

- get_doc(doctype, name) returns None when the record is missing
  (Frappe raises DoesNotExistError);
- get_all(doctype, filters=...) returns whole rows (Frappe returns only
  `name` unless fields/pluck are given).

`bench()` returns the live frappe module with just those two calls adapted.
Everything else is passed straight through.
"""

from __future__ import annotations


class _Bench:
    def __getattr__(self, item):
        import frappe  # noqa: PLC0415 — bench only
        return getattr(frappe, item)

    def get_doc(self, *args, **kwargs):
        import frappe  # noqa: PLC0415
        try:
            return frappe.get_doc(*args, **kwargs)
        except frappe.DoesNotExistError:
            if len(args) == 2 and isinstance(args[0], str) and not kwargs:
                # drop the "not found" message so it never reaches the caller's
                # response for what is a normal "is it there yet?" lookup
                frappe.clear_last_message()
                return None
            raise

    def get_all(self, doctype, *args, **kwargs):
        import frappe  # noqa: PLC0415
        if not args and "fields" not in kwargs and "pluck" not in kwargs:
            kwargs["fields"] = ["*"]
        return frappe.get_all(doctype, *args, **kwargs)


_BENCH = _Bench()


def bench() -> _Bench:
    return _BENCH
