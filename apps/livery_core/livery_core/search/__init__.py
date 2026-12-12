"""Search subsystem — tenant-scoped, role-aware, DB-backed.

Honest: no external search infrastructure; ranking and filtering happen
in-memory over tenant-scoped document sets fetched via frappe.get_all.
SQL-safe: user input is never string-interpolated into queries.
"""

from .engine import SearchEngine, SearchPermissionError, parse_query

__all__ = ["SearchEngine", "SearchPermissionError", "parse_query"]
