from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Dict, Optional


class FileStatus(str, Enum):
    UPLOADED = "uploaded"
    PROCESSING = "processing"
    PROCESSED = "processed"
    COMPLETED = "completed"  # Backward compatibility with already saved statuses.
    INVALID = "invalid"
    FAILED = "failed"


@dataclass
class ExcelFile:
    id: int
    title: str
    storage_id: str
    status: FileStatus
    metadata: Dict[str, Any] = field(default_factory=dict)
    updated_at: datetime = field(default_factory=datetime.utcnow)
    semester_id: Optional[int] = None
    created_at: datetime = field(default_factory=datetime.utcnow)

    def mark_processing(self) -> None:
        self.status = FileStatus.PROCESSING
        self.updated_at = datetime.utcnow()

    def mark_processed(self, *, short_title: str, analysis_result: Dict[str, Any]) -> None:
        self.title = short_title
        self.status = FileStatus.PROCESSED
        self.metadata.update(analysis_result)
        self.updated_at = datetime.utcnow()

    def invalidate(self, *, reason: str, replaced_by_file_id: int) -> None:
        self.status = FileStatus.INVALID
        self.metadata["invalid_reason"] = reason
        self.metadata["replaced_by_file_id"] = replaced_by_file_id
        self.updated_at = datetime.utcnow()

    def fail(self, error: str) -> None:
        self.status = FileStatus.FAILED
        self.metadata["error"] = error
        self.updated_at = datetime.utcnow()
