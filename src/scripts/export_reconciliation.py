"""Export unresolved legacy references to a new directory of UTF-8 CSV files.

Run in the processor image after synchronization:
    python -m src.scripts.export_reconciliation /tmp/import-review

The destination directory must not already exist. Source payloads are included
as JSON so reviewers can trace each case back to the archived workbook.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

from sqlalchemy import text

from run import SessionLocal


QUERIES = {
    "pending_assignments.csv": """
        SELECT semester_id, source_file_id, row_position, group_name, reason, detail, source_data
        FROM excel_processor_pending_assignments ORDER BY semester_id, source_file_id, row_position, group_name
    """,
    "pending_room_equipment.csv": """
        SELECT source_file_id, source_row_number, room_code, equipment_code, reason, source_data
        FROM excel_processor_pending_room_equipment ORDER BY source_file_id, source_row_number
    """,
    "legacy_group_mappings.csv": """
        SELECT legacy_id, group_id, source_file_id, source_row_number, speciality_code, admission_year, source_data
        FROM excel_processor_legacy_student_groups ORDER BY legacy_id
    """,
    "placeholder_specialities.csv": """
        SELECT id, faculty_id, name, duration_of_study FROM specialities
        WHERE legacy_placeholder = TRUE ORDER BY id
    """,
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args(argv)
    try:
        args.destination.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        print(f"Cannot create destination: {type(exc).__name__}", file=sys.stderr)
        return 1
    try:
        with SessionLocal() as session:
            for filename, query in QUERIES.items():
                result = session.execute(text(query)).mappings()
                with (args.destination / filename).open("x", encoding="utf-8-sig", newline="") as output:
                    writer = csv.DictWriter(output, fieldnames=list(result.keys()))
                    writer.writeheader()
                    count = 0
                    for row in result:
                        values = dict(row)
                        if "source_data" in values:
                            values["source_data"] = json.dumps(values["source_data"], ensure_ascii=False, sort_keys=True)
                        # Spreadsheet applications treat these prefixes as formulas.
                        values = {key: ("'" + value if isinstance(value, str) and
                                         (value.startswith(("\t", "\r")) or value.lstrip().startswith(("=", "+", "-", "@")))
                                         else value) for key, value in values.items()}
                        writer.writerow(values)
                        count += 1
                print(f"{filename}: {count} rows")
    except Exception as exc:
        print(f"Export failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
