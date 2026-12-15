"""Archive sheets of previously processed spreadsheets still present in storage.

Run inside the processor image after migrations:
    python -m src.scripts.backfill_source_archive

Each file is committed separately. Files already archived are left intact;
missing or unreadable source objects are reported and do not stop the batch.
"""
from __future__ import annotations

import logging

from sqlalchemy import text

from run import SessionLocal, _build_use_case
from src.infrastructure.db.models import ExcelFileModel
from src.infrastructure.source_archive import archive_excel_source

logger = logging.getLogger(__name__)


def main() -> int:
    with SessionLocal() as session:
        ids = session.execute(text("""
            SELECT f.id FROM excel_files f
            WHERE f.status IN ('processed', 'completed', 'invalid')
              AND NOT EXISTS (
                  SELECT 1 FROM excel_processor_source_workbooks a
                  JOIN excel_processor_source_blobs b ON b.content_sha256 = a.content_sha256
                  WHERE a.file_id = f.id
              )
            ORDER BY f.id
        """)).scalars().all()

    archived = failed = 0
    for file_id in ids:
        with SessionLocal() as session:
            record = session.get(ExcelFileModel, file_id)
            if record is None:
                continue
            if (record.title or '').lower().endswith('.geojson') or (record.storage_id or '').lower().endswith('.geojson'):
                continue
            try:
                use_case = _build_use_case(session)
                content = use_case.storage.download_file(record.storage_id)
                analysis = use_case.parser.parse_and_analyze(content)
                short_title = use_case._extract_short_title(analysis)
                archive = archive_excel_source(session, file_id=file_id, structure_code=short_title, content=content)
                record.metadata_ = {**(record.metadata_ or {}), 'source_archive': archive}
                session.commit()
                archived += 1
                logger.info('Archived source file %s (%s sheets).', file_id, len(archive['sheets']))
            except Exception as exc:
                session.rollback()
                failed += 1
                logger.warning('Could not archive source file %s: %s', file_id, type(exc).__name__)
    logger.info('Source archive backfill: archived=%s failed=%s.', archived, failed)
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
