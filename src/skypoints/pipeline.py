"""CLI: validate -> enrich -> dedupe -> load -> report.

    python -m skypoints.pipeline --members m.txt --redemptions r.json --out out --as-of 2024-01-15
"""
from __future__ import annotations

import argparse
import sys
from datetime import date, datetime
from pathlib import Path

from .dq_report import DQBatchFailed, build_report, enforce_threshold, write_outputs
from .models import ERROR, Issue
from .parsing import file_date_from_name, parse_member_file, parse_redemption_feed
from .transform import enrich, latest_record_wins
from .validation import (DQConfig, check_cross_country_name_ambiguity, check_member_id_uniqueness,
                         validate_member, validate_redemption_doc)
from .warehouse import Warehouse


def run_members(path: str, wh: Warehouse, out: Path, as_of: date | None, cfg: DQConfig) -> dict:
    file_date = as_of or file_date_from_name(path)
    if file_date is None:
        raise ValueError("cannot determine file date: pass --as-of or name the file members_YYYYMMDD.txt")
    columns, records, issues = parse_member_file(path)
    if any(i.severity == ERROR and i.line_no is None for i in issues):   # structural header failure
        report = build_report("members", len(records), 0, issues, cfg.max_reject_rate)
        report["status"] = "FAILED"
        write_outputs(out, "members", report, issues)
        raise DQBatchFailed(f"members: file-level failure: {[i.rule for i in issues if i.severity == ERROR]}")
    good = []
    for rec in records:
        m, row_issues = validate_member(rec, file_date, cfg)
        issues += row_issues
        if m:
            good.append(m)
    issues += check_member_id_uniqueness(good)
    issues += check_cross_country_name_ambiguity(good)
    report = build_report("members", len(records), len(good), issues, cfg.max_reject_rate)
    write_outputs(out, "members", report, issues)
    enforce_threshold(report)                     # circuit breaker: nothing is loaded if the file is too dirty
    final = [enrich(m, file_date) for m in latest_record_wins(good)]
    report["load"] = wh.upsert_members(final)
    return report


def run_redemptions(path: str, wh: Warehouse, out: Path, cfg: DQConfig) -> dict:
    rows, issues, total = [], [], 0
    for line_no, doc, raw in parse_redemption_feed(path):
        total += 1
        r, i = validate_redemption_doc(line_no, doc, cfg, raw)
        rows += r
        issues += i
    known = wh.all_member_ids()                   # referential check against the member master
    for r in rows:
        if r.member_id not in known:
            issues.append(Issue("orphan_redemption", "WARN", "member_id not found in any country table",
                                r.line_no, r.txn_id, r.member_id))
    txn_ids = [r.txn_id for r in rows]
    for t in {t for t in txn_ids if txn_ids.count(t) > 1}:
        issues.append(Issue("duplicate_txn_id", "WARN", "txn_id repeated in feed; newest wins", None, t))
    report = build_report("redemptions", total, len(rows), issues, cfg.max_reject_rate)
    write_outputs(out, "redemptions", report, issues)
    enforce_threshold(report)
    report["load"] = {"upserted": wh.upsert_redemptions(rows)}
    return report


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--members"); p.add_argument("--redemptions")
    p.add_argument("--out", default="out"); p.add_argument("--db", default=":memory:")
    p.add_argument("--as-of", type=lambda s: datetime.strptime(s, "%Y-%m-%d").date())
    p.add_argument("--max-reject-rate", type=float, default=0.05)
    a = p.parse_args(argv)
    cfg = DQConfig(max_reject_rate=a.max_reject_rate)
    out = Path(a.out)
    wh = Warehouse(a.db)
    try:
        if a.members:
            print("members     :", run_members(a.members, wh, out, a.as_of, cfg))
        if a.redemptions:
            print("redemptions :", run_redemptions(a.redemptions, wh, out, cfg))
    except DQBatchFailed as e:
        print("DQ GATE FAILED:", e, file=sys.stderr)
        return 2
    wh.create_member_view()
    if a.db == ":memory:":
        from .countries import all_country_codes, target_table
        for cc in all_country_codes():
            n = wh.db.execute(f"SELECT COUNT(*) FROM {target_table(cc)}").fetchone()[0]
            print(f"  {target_table(cc):22s} {n} rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
