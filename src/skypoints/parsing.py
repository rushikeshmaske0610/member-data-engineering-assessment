"""Readers for the two source feeds. Parsing is deliberately forgiving (it never
raises on a bad row); judging a row is the validation layer's job."""
from __future__ import annotations

import json
import re
from datetime import date, datetime
from pathlib import Path
from typing import Iterator

from .models import ERROR, Issue, RawRecord

# header name in file -> canonical column name
HEADER_MAP = {
    "member_name": "member_name", "member_id": "member_id",
    "enrollment_date": "enrollment_date", "last_flight_date": "last_flight_date",
    "tier_code": "tier_code", "agent_name": "agent_name", "state": "state",
    "country": "country", "county": "country",     # staging sheet typo "County"
    "post_code": "post_code", "dob": "dob", "is_active": "is_active",
}
EXPECTED_COLUMNS = ["member_name", "member_id", "enrollment_date", "tier_code", "country"]


def file_date_from_name(path: str | Path) -> date | None:
    m = re.search(r"(\d{8})", Path(path).name)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%Y%m%d").date()
    except ValueError:
        return None


def parse_member_file(path: str | Path) -> tuple[list[str], list[RawRecord], list[Issue]]:
    """Return (canonical header columns, detail records, file-level issues).

    Tolerates a header that was wrapped over two lines (as in the design doc)
    by joining every line between |H| and the first |D| line.
    """
    issues: list[Issue] = []
    header_parts: list[str] = []
    records: list[RawRecord] = []
    seen_detail = False
    with open(path, encoding="utf-8-sig") as fh:
        for n, line in enumerate(fh, start=1):
            line = line.rstrip("\r\n")
            if not line.strip():
                continue
            if line.startswith("|D|"):
                seen_detail = True
                parts = line.split("|")[2:]
                records.append(RawRecord(n, {"__parts__": parts}, line))  # resolved below
            elif line.startswith("|H|") or (header_parts and not seen_detail):
                header_parts.append(line)
            else:
                issues.append(Issue("unknown_record_type", ERROR, "line is neither header nor detail",
                                    n, None, line[:60]))
    header_line = "".join(header_parts)
    names = [h.strip() for h in header_line.split("|")[2:]]
    columns = []
    for name in names:
        canon = HEADER_MAP.get(name.lower())
        if canon is None:
            issues.append(Issue("unknown_header_column", "WARN", f"unmapped header column '{name}'"))
            canon = f"_unmapped_{name.lower()}"
        columns.append(canon)
    if not header_parts:
        issues.append(Issue("missing_header", ERROR, "no |H| header record found"))
    missing = [c for c in EXPECTED_COLUMNS if c not in columns]
    if missing:
        issues.append(Issue("missing_header_columns", ERROR, f"header lacks required columns {missing}"))
    if "post_code" not in columns:
        issues.append(Issue("schema_drift_post_code", "WARN",
                            "spec lists Post Code (11 columns) but header has none; post_code left NULL"))
    # Bind values to header names; column-count mismatches are marked for rejection.
    resolved: list[RawRecord] = []
    for r in records:
        parts = r.fields["__parts__"]
        if len(parts) != len(columns):
            r.fields = {"__bad_column_count__": f"{len(parts)} != {len(columns)}"}
        else:
            r.fields = {c: p.strip() for c, p in zip(columns, parts)}
        resolved.append(r)
    return columns, resolved, issues


def parse_redemption_feed(path: str | Path) -> Iterator[tuple[int, dict | None, str]]:
    """Yield (line_no, document | None, raw). Accepts NDJSON (one doc per line),
    a single JSON document, or a JSON array of documents."""
    text = Path(path).read_text(encoding="utf-8-sig")
    stripped = text.lstrip()
    if stripped.startswith("["):
        try:
            for i, doc in enumerate(json.loads(text), start=1):
                yield i, doc, json.dumps(doc)[:200]
            return
        except json.JSONDecodeError:
            pass
    try:                                        # one pretty-printed document
        yield 1, json.loads(text), text[:200]
        return
    except json.JSONDecodeError:
        pass
    for n, line in enumerate(text.splitlines(), start=1):   # NDJSON
        if not line.strip():
            continue
        try:
            yield n, json.loads(line), line[:200]
        except json.JSONDecodeError:
            yield n, None, line[:200]
