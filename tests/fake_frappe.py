"""A minimal in-memory bench — enough frappe for the Phase AM adapters
to run their REAL code paths in pytest (get_doc/insert/save/get_all/
db.get_value/conf/logger). Not a mock of our logic: the logic under test
is livery_core's; this is the database it sits on.

Semantics mirrored:
- get_doc(dict) -> new doc; get_doc(doctype, name) -> existing or None
- insert/save persist into the store; unique fields enforced
- get_all(doctype, filters=..., pluck="name") with the operators the
  outbox uses: =, in, <=, and None/"" empties
"""

from __future__ import annotations

import copy
import threading
from collections import defaultdict
from datetime import datetime


class _Logger:
    def __init__(self, sink, name):
        self._sink, self._name = sink, name

    def info(self, msg):
        self._sink.append(("info", self._name, msg))

    def error(self, msg):
        self._sink.append(("error", self._name, msg))


class _DB:
    def __init__(self, fake):
        self._f = fake

    def get_value(self, doctype, name, fieldname):
        doc = self._f._store.get((doctype, name))
        return getattr(doc, fieldname, None) if doc else None

    def set_value(self, doctype, name, fieldname, value):
        with self._f._lock:
            doc = self._f._store.get((doctype, name))
            if doc:
                setattr(doc, fieldname, value)
                self._f._store[(doctype, name)] = copy.deepcopy(doc)


class FakeDoc:
    def __init__(self, fake, data, is_new=True):
        object.__setattr__(self, "_fake", fake)
        object.__setattr__(self, "_is_new", is_new)
        for k, v in data.items():
            setattr(self, k, v)

    def is_new(self):
        return self._is_new

    def __deepcopy__(self, memo):
        clone = FakeDoc(self._fake, {}, is_new=self._is_new)
        for k, v in self.__dict__.items():
            if k != "_fake":
                setattr(clone, k, copy.deepcopy(v, memo))
        return clone

    def insert(self, ignore_permissions=False):
        dt = self.doctype
        name = getattr(self, "name", None)
        if name is None:
            # autoname: field:event_id for the outbox, else counter
            with self._fake._lock:
                name = getattr(self, "event_id", None) or \
                    f"{dt.replace(' ', '-').upper()}-{len(self._fake._store) + 1:05d}"
            self.name = name
        with self._fake._lock:
            if (dt, name) in self._fake._store:
                raise frappe.DuplicateEntryError(f"{dt} {name} exists")
            # unique field enforcement (livery_booking_id on Livery Ride)
            if dt == "Livery Ride" and getattr(self, "livery_booking_id", None):
                for (d, _), doc in self._fake._store.items():
                    if d == dt and getattr(doc, "livery_booking_id", None) == \
                            self.livery_booking_id:
                        raise frappe.DuplicateEntryError(
                            f"duplicate livery_booking_id {self.livery_booking_id}")
            # run the document class validate hook like a bench would
            self._run_validate()
            object.__setattr__(self, "_is_new", False)
            # persist a SNAPSHOT — the store must hold committed state, not a
            # live reference, or transition validation compares doc to itself
            self._fake._store[(dt, name)] = copy.deepcopy(self)
        return self

    def save(self, ignore_permissions=False):
        self._run_validate()
        with self._fake._lock:
            self._fake._store[(self.doctype, self.name)] = copy.deepcopy(self)
        return self

    def _run_validate(self):
        if self.doctype == "Livery Ride":
            from livery_core.dispatch.doctype.livery_ride.livery_ride \
                import LiveryRide, assert_transition
            if self.is_new():
                if self.status != "QUOTED":
                    raise ValueError("A ride is born QUOTED")
            else:
                prev = self._fake._store.get(("Livery Ride", self.name))
                if prev is not None and prev.status != self.status:
                    assert_transition(prev.status, self.status)


class frappe:  # noqa: N801 — mirrors the bench module name
    """Drop-in for the frappe module, injected as fr=fake_instance."""

    class DuplicateEntryError(Exception):
        pass

    class _Throw(Exception):
        pass

    def __init__(self, site="lisboa-prime", conf=None):
        self._store = {}
        self._lock = threading.Lock()
        self.conf = conf or {}
        self.local = type("local", (), {"site": site})()
        self.logs = []
        self.db = _DB(self)

    # module-level API -------------------------------------------------
    def get_doc(self, arg, name=None):
        if isinstance(arg, dict):
            return FakeDoc(self, copy.deepcopy(arg))
        with self._lock:
            doc = self._store.get((arg, name))
        return doc  # None when missing — callers handle

    def get_all(self, doctype, filters=None, pluck=None, limit=None):
        out = []
        with self._lock:
            items = list(self._store.items())
        for (dt, name), doc in items:
            if dt != doctype:
                continue
            if self._match(doc, filters or {}):
                out.append(getattr(doc, pluck) if pluck else doc)
                if limit and len(out) >= limit:
                    break
        return out

    def _match(self, doc, filters):
        for field, cond in filters.items():
            val = getattr(doc, field, None)
            if isinstance(cond, (list, tuple)) and len(cond) == 2 and \
                    isinstance(cond[0], str) and cond[0] in ("in", "<="):
                op, operand = cond
                if op == "in":
                    if val not in operand:
                        return False
                elif op == "<=":
                    if val is None or str(val) > str(operand):
                        return False
            elif val != cond:
                return False
        return True

    def logger(self, name):
        return _Logger(self.logs, name)

    @staticmethod
    def throw(msg):
        raise frappe._Throw(msg)


def make_frappe(site="lisboa-prime", conf=None) -> frappe:
    return frappe(site=site, conf=conf)
