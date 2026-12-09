"""Derived columns and the 'latest record wins' rule."""
from __future__ import annotations

from datetime import date

from .models import Member

STALE_DAYS = 90


def compute_age(dob: date | None, as_of: date) -> int | None:
    if dob is None:
        return None
    return as_of.year - dob.year - ((as_of.month, as_of.day) < (dob.month, dob.day))


def is_stale(last_flight: date | None, enrollment: date, as_of: date) -> bool:
    """Days since last flight > 90. A member who never flew is measured from
    enrollment, so a brand-new member is not instantly 'stale'."""
    anchor = last_flight or enrollment
    return (as_of - anchor).days > STALE_DAYS


def enrich(m: Member, as_of: date) -> Member:
    m.age = compute_age(m.dob, as_of)
    m.stale_member = is_stale(m.last_flight_date, m.enrollment_date, as_of)
    return m


def latest_record_wins(members: list[Member]) -> list[Member]:
    """One row per member_id. Order: file_date, then last_flight_date, then position
    in file (later line wins). Deterministic, so reruns give identical output."""
    best: dict[str, Member] = {}
    for m in members:
        cur = best.get(m.member_id)
        if cur is None or _rank(m) >= _rank(cur):
            best[m.member_id] = m
    return list(best.values())


def _rank(m: Member):
    return (m.file_date or date.min, m.last_flight_date or date.min, m.line_no)
