"""Restore the exact archived workbook bytes for an uploaded file ID.

Example: python -m src.scripts.restore_source_archive 42 ./restored.xlsx
The destination must not already exist.
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

from sqlalchemy import text

from run import SessionLocal


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file_id", type=int)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args(argv)
    with SessionLocal() as session:
        row = session.execute(text("""
            SELECT a.content_sha256, b.content
            FROM excel_processor_source_workbooks a
            JOIN excel_processor_source_blobs b ON b.content_sha256 = a.content_sha256
            WHERE a.file_id = :file_id
        """), {"file_id": args.file_id}).first()
    if row is None:
        print("No exact-byte archive exists for that file ID.", file=sys.stderr)
        return 1
    content = bytes(row.content)
    if hashlib.sha256(content).hexdigest() != row.content_sha256:
        print("Archived workbook checksum mismatch; file was not written.", file=sys.stderr)
        return 1
    try:
        with args.destination.open("xb") as output:
            output.write(content)
    except OSError as exc:
        print(f"Could not write destination: {type(exc).__name__}", file=sys.stderr)
        return 1
    print(f"Restored archived workbook {args.file_id} ({len(content)} bytes).")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
