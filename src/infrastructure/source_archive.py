"""Transactional archive of every sheet in an uploaded legacy workbook.

Cells are stored by position so duplicate or empty column names remain distinct.
The content-addressed blob preserves formatting, formulas and exact bytes.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

import pandas as pd
from sqlalchemy import text
from sqlalchemy.orm import Session


def _json_cell(value: Any) -> Any:
    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if hasattr(value, "item"):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def archive_excel_source(session: Session, *, file_id: int, structure_code: str, content: bytes) -> dict[str, Any]:
    """Replace a file's archive inside the caller's transaction; return row counts."""
    sha256 = hashlib.sha256(content).hexdigest()
    with pd.ExcelFile(io.BytesIO(content)) as workbook:
        session.execute(text("""
            INSERT INTO excel_processor_source_blobs (content_sha256, content, size_bytes)
            VALUES (:sha256, :content, :size_bytes)
            ON CONFLICT (content_sha256) DO NOTHING
        """), {"sha256": sha256, "content": content, "size_bytes": len(content)})
        session.execute(text("DELETE FROM excel_processor_source_workbooks WHERE file_id = :file_id"), {"file_id": file_id})
        session.execute(text("""
            INSERT INTO excel_processor_source_workbooks
              (file_id, structure_code, content_sha256, sheet_count)
            VALUES (:file_id, :structure_code, :content_sha256, :sheet_count)
        """), {
            "file_id": file_id,
            "structure_code": structure_code,
            "content_sha256": sha256,
            "sheet_count": len(workbook.sheet_names),
        })
        insert = text("""
            INSERT INTO excel_processor_source_rows
              (file_id, sheet_index, sheet_name, row_number, cells)
            VALUES (:file_id, :sheet_index, :sheet_name, :row_number, CAST(:cells AS jsonb))
        """)
        sheets = []
        for sheet_index, sheet_name in enumerate(workbook.sheet_names):
            frame = workbook.parse(sheet_name, header=None, dtype=object)
            batch = []
            for row_number, cells in enumerate(frame.itertuples(index=False, name=None), start=1):
                batch.append({
                    "file_id": file_id,
                    "sheet_index": sheet_index,
                    "sheet_name": str(sheet_name),
                    "row_number": row_number,
                    "cells": json.dumps([_json_cell(v) for v in cells], ensure_ascii=False, allow_nan=False),
                })
                if len(batch) >= 1000:
                    session.execute(insert, batch)
                    batch.clear()
            if batch:
                session.execute(insert, batch)
            sheets.append({"name": str(sheet_name), "rows": len(frame), "columns": len(frame.columns)})
    return {"sha256": sha256, "sheets": sheets}
