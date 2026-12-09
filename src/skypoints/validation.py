"""Data-quality rules.

Design: every rule emits an Issue with a stable rule id, a severity and the
offending value. ERROR => row is quarantined (with reason) and never loaded.
WARN => row loads but is counted in the DQ report. Nothing is silently dropped,
nothing is silently "fixed" except documented, deterministic repairs
(e.g. restoring a DOB leading zero), and every repair is itself reported.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime

from .countries import normalise_country
from .models import ERROR, WARN, Issue, Member, RawRecord, Redemption

# Field lengths straight from the design doc's detail-record spec
MAX_LEN = {"member_name": 255, "member_id": 18, "tier_code": 5, "agent_name": 255,
           "state": 5, "country": 5, "is_active": 1}


@dataclass
class DQConfig:
    valid_tiers: frozenset = frozenset({"GLD", "SLV", "PLT", "BRZ"})
    valid_active_flags: frozenset = frozenset({"A", "I"})
    # Sample IDs are 6 digits except 22345 / 2256 -> suspicious truncation (leading zeros lost?)
    expected_member_id_len: int = 6
    dob_format: str = "%d%m%Y"                 # sample "03051985" -> 3 May 1985 (assumption, see docs)
    max_age: int = 120
    valid_txn_status: frozenset = frozenset({"COMPLETED", "PENDING", "CANCELLED", "REVERSED"})
    max_reject_rate: float = 0.05              # circuit breaker: fail the batch above this


def _parse_date(value: str | None, fmt: str = "%Y%m%d") -> date | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, fmt).date()
    except ValueError:
        return None


def validate_member(rec: RawRecord, file_date: date, cfg: DQConfig) -> tuple[Member | None, list[Issue]]:
    issues: list[Issue] = []
    f = rec.fields
    key = f.get("member_id")

    def add(rule, sev, msg, value=None):
        issues.append(Issue(rule, sev, msg, rec.line_no, key, value))

    if "__bad_column_count__" in f:
        add("column_count_mismatch", ERROR, f"column count {f['__bad_column_count__']}", rec.raw[:80])
        return None, issues

    # 1. mandatory fields (spec: name, member id, enrollment date)
    for col in ("member_name", "member_id", "enrollment_date"):
        if not f.get(col):
            add(f"mandatory_{col}", ERROR, f"{col} is mandatory")

    # 2. length limits from the spec
    for col, limit in MAX_LEN.items():
        v = f.get(col, "")
        if len(v) > limit:
            add(f"max_length_{col}", ERROR, f"{col} longer than {limit}", v[:30])

    # 3. member id shape
    mid = f.get("member_id", "")
    if mid and not re.fullmatch(r"\d+", mid):
        add("member_id_not_numeric", ERROR, "member_id must be digits only", mid)
    elif mid and len(mid) != cfg.expected_member_id_len:
        add("member_id_length_outlier", WARN,
            f"member_id length {len(mid)} != expected {cfg.expected_member_id_len} (truncated / leading zeros lost?)", mid)

    # 4. dates
    enroll = _parse_date(f.get("enrollment_date"))
    if f.get("enrollment_date") and enroll is None:
        add("invalid_enrollment_date", ERROR, "not a valid YYYYMMDD date", f["enrollment_date"])
    last_flight = _parse_date(f.get("last_flight_date"))
    if f.get("last_flight_date") and last_flight is None:
        add("invalid_last_flight_date", ERROR, "not a valid YYYYMMDD date", f["last_flight_date"])
    if enroll and enroll > file_date:
        add("enrollment_in_future", ERROR, "enrollment date after file date", f["enrollment_date"])
    if last_flight and last_flight > file_date:
        add("last_flight_in_future", ERROR, "last flight after file date", f["last_flight_date"])
    if enroll and last_flight and last_flight < enroll:
        add("flight_before_enrollment", WARN, "last flight precedes enrollment", f["last_flight_date"])

    # 5. DOB: repair a lost leading zero (3051985 -> 03051985) but report the repair
    dob_raw = f.get("dob", "")
    if dob_raw and len(dob_raw) == 7 and dob_raw.isdigit():
        add("dob_leading_zero_repaired", WARN, "DOB had 7 digits; padded to 8", dob_raw)
        dob_raw = dob_raw.zfill(8)
    dob = _parse_date(dob_raw, cfg.dob_format)
    if dob_raw and dob is None:
        add("invalid_dob", ERROR, f"DOB does not match {cfg.dob_format}", dob_raw)
    if dob:
        if dob >= file_date:
            add("dob_in_future", ERROR, "DOB is not in the past", dob_raw)
        elif (file_date.year - dob.year) > cfg.max_age:
            add("dob_implausible_age", ERROR, f"age above {cfg.max_age}", dob_raw)
        if enroll and dob > enroll:
            add("dob_after_enrollment", ERROR, "DOB after enrollment date", dob_raw)

    # 6. enumerations
    tier = f.get("tier_code", "").upper()
    if tier and tier not in cfg.valid_tiers:
        add("unknown_tier_code", WARN, "tier not in reference list", tier)
    active = f.get("is_active", "").upper()
    if active and active not in cfg.valid_active_flags:
        add("invalid_active_flag", ERROR, "Is_Active must be A or I", active)

    # 7. country must be routable (otherwise there is no target table)
    country_raw = f.get("country", "").upper()
    iso2 = normalise_country(country_raw)
    if not country_raw:
        add("mandatory_country", ERROR, "country required to route the record")
    elif iso2 is None:
        add("unknown_country", ERROR, "country not in reference table", country_raw)
    elif country_raw != iso2:
        add("country_code_normalised", WARN, f"'{country_raw}' normalised to '{iso2}'", country_raw)

    # 8. post code (spec: INT, max 5)
    pc = f.get("post_code", "")
    if pc and not re.fullmatch(r"\d{1,5}", pc):
        add("invalid_post_code", ERROR, "post code must be up to 5 digits", pc)

    if any(i.severity == ERROR for i in issues):
        return None, issues

    return Member(
        member_name=f["member_name"], member_id=mid, enrollment_date=enroll,
        last_flight_date=last_flight, tier_code=tier or None,
        agent_name=f.get("agent_name") or None, state=(f.get("state") or "").upper() or None,
        country_raw=country_raw, country_code=iso2,
        post_code=int(pc) if pc else None, dob=dob, is_active=active or None,
        file_date=file_date, line_no=rec.line_no,
    ), issues


def validate_redemption_doc(line_no: int, doc: dict | None, cfg: DQConfig, raw: str = ""
                            ) -> tuple[list[Redemption], list[Issue]]:
    """Validate one JSON document and return its valid redemption rows.
    A bad redemption is rejected individually; the rest of the document still loads."""
    issues: list[Issue] = []
    if not isinstance(doc, dict):
        return [], [Issue("invalid_json", ERROR, "document is not a JSON object", line_no, None, raw[:60])]
    mid = str(doc.get("member_id") or "").strip()
    if not mid:
        return [], [Issue("mandatory_member_id", ERROR, "member_id missing", line_no, None)]
    feed_date = _parse_date(str(doc.get("feed_date") or ""))
    if feed_date is None:
        return [], [Issue("invalid_feed_date", ERROR, "feed_date invalid", line_no, mid, str(doc.get("feed_date")))]
    reds = doc.get("redemptions")
    if not isinstance(reds, list):
        return [], [Issue("redemptions_not_list", ERROR, "'redemptions' must be an array", line_no, mid)]
    if not reds:
        issues.append(Issue("empty_redemptions", WARN, "document has no redemptions", line_no, mid))

    out: list[Redemption] = []
    for i, t in enumerate(reds):
        tid = str((t or {}).get("txn_id") or "").strip() if isinstance(t, dict) else ""
        errs = []
        if not tid:
            errs.append(("mandatory_txn_id", "txn_id missing", None))
        txn_date = _parse_date(str(t.get("txn_date") or "")) if isinstance(t, dict) else None
        if txn_date is None:
            errs.append(("invalid_txn_date", "txn_date invalid", str(t.get("txn_date")) if isinstance(t, dict) else None))
        elif txn_date > feed_date:
            errs.append(("txn_after_feed_date", "txn_date after feed_date", str(t.get("txn_date"))))
        miles = t.get("miles_redeemed") if isinstance(t, dict) else None
        if isinstance(miles, bool) or not isinstance(miles, int) or miles <= 0:
            errs.append(("invalid_miles", "miles_redeemed must be a positive integer", str(miles)))
        status = str(t.get("status") or "").upper() if isinstance(t, dict) else ""
        if status not in cfg.valid_txn_status:
            errs.append(("invalid_txn_status", "status not in reference list", status))
        partner = str(t.get("partner") or "").strip() if isinstance(t, dict) else ""
        if not partner:
            errs.append(("mandatory_partner", "partner missing", None))
        for rule, msg, val in errs:
            issues.append(Issue(rule, ERROR, f"{msg} (redemption #{i})", line_no, tid or mid, val))
        if not errs:
            out.append(Redemption(tid, mid, txn_date, partner, miles, status, feed_date, line_no))
    return out, issues


def check_member_id_uniqueness(members: list[Member]) -> list[Issue]:
    """Key-column uniqueness. NOTE: the design doc flags *Member Name* as the key
    column, but names are not unique (two 'Elena's are two people). Member ID is
    the true business key; see docs/design.md."""
    seen: dict[str, int] = {}
    issues = []
    for m in members:
        seen[m.member_id] = seen.get(m.member_id, 0) + 1
    for mid, n in seen.items():
        if n > 1:
            issues.append(Issue("duplicate_member_id", WARN,
                                f"{n} records for the same member in one file; latest wins", None, mid))
    return issues


def check_cross_country_name_ambiguity(members: list[Member]) -> list[Issue]:
    """Spec marks Member Name as the key; flag names shared by different member ids."""
    by_name: dict[str, set[str]] = {}
    for m in members:
        by_name.setdefault(m.member_name.lower(), set()).add(m.member_id)
    return [Issue("shared_member_name", WARN, f"name used by {len(ids)} member ids; unsafe as key",
                  None, None, name) for name, ids in by_name.items() if len(ids) > 1]
