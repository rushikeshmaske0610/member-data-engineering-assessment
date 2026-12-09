from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

ERROR = "ERROR"   # record is quarantined, never reaches a target table
WARN = "WARN"     # record loads, but the issue is reported


@dataclass(frozen=True)
class Issue:
    rule: str
    severity: str
    message: str
    line_no: int | None = None
    key: str | None = None
    value: str | None = None


@dataclass
class RawRecord:
    line_no: int
    fields: dict[str, str]
    raw: str


@dataclass
class Member:
    member_name: str
    member_id: str
    enrollment_date: date
    last_flight_date: date | None
    tier_code: str | None
    agent_name: str | None
    state: str | None
    country_raw: str
    country_code: str
    post_code: int | None
    dob: date | None
    is_active: str | None
    age: int | None = None
    stale_member: bool | None = None
    file_date: date | None = None
    line_no: int = 0


@dataclass
class Redemption:
    txn_id: str
    member_id: str
    txn_date: date
    partner: str
    miles_redeemed: int
    status: str
    feed_date: date
    line_no: int = 0
