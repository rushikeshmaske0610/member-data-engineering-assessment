"""Aggregates issues into a machine-readable DQ report + a reject file, and
implements the batch circuit breaker."""
from __future__ import annotations

import csv
import json
from collections import Counter
from dataclasses import asdict
from pathlib import Path

from .models import ERROR, WARN, Issue


class DQBatchFailed(RuntimeError):
    """Raised when the reject rate exceeds the configured threshold."""


def build_report(feed: str, total: int, loaded: int, issues: list[Issue], threshold: float) -> dict:
    by_rule: dict[str, Counter] = {}
    for i in issues:
        by_rule.setdefault(i.rule, Counter())[i.severity] += 1
    rejected = len({(i.line_no, i.key) for i in issues if i.severity == ERROR and i.line_no is not None})
    rate = rejected / total if total else 0.0
    return {
        "feed": feed,
        "rows_read": total,
        "rows_loaded": loaded,
        "rows_rejected": rejected,
        "reject_rate": round(rate, 4),
        "threshold": threshold,
        "status": "FAILED" if rate > threshold else ("PASSED_WITH_WARNINGS" if any(
            i.severity == WARN for i in issues) else "PASSED"),
        "errors": sum(1 for i in issues if i.severity == ERROR),
        "warnings": sum(1 for i in issues if i.severity == WARN),
        "by_rule": {r: dict(c) for r, c in sorted(by_rule.items())},
    }


def write_outputs(out_dir: Path, name: str, report: dict, issues: list[Issue]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"dq_report_{name}.json").write_text(json.dumps(report, indent=2))
    with open(out_dir / f"rejects_{name}.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(Issue.__dataclass_fields__))
        w.writeheader()
        for i in issues:
            w.writerow(asdict(i))


def enforce_threshold(report: dict) -> None:
    if report["status"] == "FAILED":
        raise DQBatchFailed(
            f"{report['feed']}: reject rate {report['reject_rate']:.1%} exceeds {report['threshold']:.1%}; "
            "batch NOT promoted to target tables")
