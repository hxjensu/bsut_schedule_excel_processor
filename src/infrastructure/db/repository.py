from typing import List, Optional

from sqlalchemy import desc
from sqlalchemy.orm import Session

from src.domain.models import ExcelFile, FileStatus
from src.domain.ports import IFileRepository

from .models import ExcelFileModel


class SqlAlchemyRepository(IFileRepository):
    def __init__(self, session: Session):
        self.session = session

    def get_by_id(self, file_id: int) -> Optional[ExcelFile]:
        query = self.session.query(ExcelFileModel).filter_by(id=file_id)
        if self.session.get_bind().dialect.name == "postgresql":
            # Pub/sub broadcasts to every worker. Only one transaction may
            # process a file; the others leave the locked record alone.
            query = query.with_for_update(skip_locked=True)
        record = query.first()
        return record.to_domain() if record else None

    def save(self, file: ExcelFile) -> None:
        # In real DDD projects this is typically part of UnitOfWork.
        record = self.session.query(ExcelFileModel).filter_by(id=file.id).first()
        if record:
            record.title = file.title
            record.status = file.status.value
            record.metadata_ = file.metadata
            record.updated_at = file.updated_at
            self.session.flush()

    def find_processed_by_title(self, title: str, exclude_id: int) -> List[ExcelFile]:
        rows = (
            self.session.query(ExcelFileModel)
            .filter(ExcelFileModel.title == title)
            .filter(ExcelFileModel.id != exclude_id)
            .filter(
                ExcelFileModel.status.in_(
                    [FileStatus.PROCESSED.value, FileStatus.COMPLETED.value]
                )
            )
            .order_by(desc(ExcelFileModel.created_at), desc(ExcelFileModel.id))
            .all()
        )
        return [row.to_domain() for row in rows]

    def get_latest_processed_by_title(self, title: str) -> Optional[ExcelFile]:
        row = (
            self.session.query(ExcelFileModel)
            .filter(ExcelFileModel.title == title)
            .filter(
                ExcelFileModel.status.in_(
                    [FileStatus.PROCESSED.value, FileStatus.COMPLETED.value]
                )
            )
            .order_by(desc(ExcelFileModel.created_at), desc(ExcelFileModel.id))
            .first()
        )
        return row.to_domain() if row else None

    def find_all_processed_by_title(self, title: str) -> List[ExcelFile]:
        """Return surviving snapshots and historically superseded accumulating files.

        Older processor versions incorrectly invalidated year-specific hours and
        semester-specific distributions. Only the explicit supersession reason is
        replayable; other invalid files remain excluded. Upload order, not status
        update time, determines which overlapping row wins.
        """
        accumulating = {"hours", "hours_cohort", "sp_sp_spec", "workloads"}
        statuses = [FileStatus.PROCESSED.value, FileStatus.COMPLETED.value]
        if title in accumulating:
            statuses.append(FileStatus.INVALID.value)
        rows = (
            self.session.query(ExcelFileModel)
            .filter(ExcelFileModel.title == title)
            .filter(ExcelFileModel.status.in_(statuses))
            .order_by(desc(ExcelFileModel.created_at), desc(ExcelFileModel.id))
            .all()
        )
        result = []
        for row in rows:
            if row.status == FileStatus.INVALID.value:
                metadata = row.metadata_ if isinstance(row.metadata_, dict) else {}
                if metadata.get("invalid_reason") != "Superseded by newer upload":
                    continue
            result.append(row.to_domain())
        return result
