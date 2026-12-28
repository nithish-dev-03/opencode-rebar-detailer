#!/usr/bin/env python3
"""Backward-compatible CLI wrapper around the non-destructive dxf_repair_service.

Input files are NEVER modified or overwritten. Delegates all preflight,
recovery, controlled reconstruction, and preservation auditing to
``dxf_repair_service.repair_dxf``.

Usage:
    python3 repair_structural_dxf.py <input.dxf> --output <repaired.dxf> [--report report.json]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from dxf_repair_service import (  # noqa: E402
    RepairReport,
    RepairStatus,
    _read_pairs,
    _split_entities,
    _split_sections,
    repair_dxf,
)

# Backwards-compatible helper aliases
read_pairs = _read_pairs
split_sections = _split_sections
split_entities = _split_entities


def repair(input_dxf, output_dxf, report_path=None):
    """Non-destructively repair ``input_dxf`` to a separate ``output_dxf``."""
    rep: RepairReport = repair_dxf(
        input_dxf=input_dxf,
        output_dxf=output_dxf,
        report_path=report_path,
    )
    data = rep.to_dict()
    # Legacy summary fields kept for backward compatibility
    data.setdefault("input_dxf", data["original_path"])
    data.setdefault("output_dxf", data["repaired_path"])
    data.setdefault(
        "repaired",
        rep.status in {
            RepairStatus.VALID.value,
            RepairStatus.RECOVERABLE.value,
            RepairStatus.REPAIRED.value,
            RepairStatus.PARTIALLY_RECOVERED.value,
        },
    )
    data.setdefault("entity_counts", (rep.repaired_summary or {}).get("modelspace_by_type", {}))
    data.setdefault("layers", (rep.repaired_summary or {}).get("layers", []))
    return data


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("input_dxf")
    ap.add_argument("--output", required=True)
    ap.add_argument("--report", default=None)
    args = ap.parse_args()
    result = repair(args.input_dxf, args.output, args.report)
    print(json.dumps(result, indent=2))
    if result["status"] in {RepairStatus.INVALID.value, RepairStatus.RECOVERY_FAILED.value}:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
