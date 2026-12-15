from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional

from .models import ExcelFile


class IFileRepository(ABC):
    @abstractmethod
    def get_by_id(self, file_id: int) -> Optional[ExcelFile]:
        raise NotImplementedError

    @abstractmethod
    def save(self, file: ExcelFile) -> None:
        raise NotImplementedError

    @abstractmethod
    def find_processed_by_title(self, title: str, exclude_id: int) -> List[ExcelFile]:
        raise NotImplementedError

    @abstractmethod
    def get_latest_processed_by_title(self, title: str) -> Optional[ExcelFile]:
        raise NotImplementedError

    @abstractmethod
    def find_all_processed_by_title(self, title: str) -> List[ExcelFile]:
        """Return ALL processed/completed files for the given structure title, newest first.

        Unlike get_latest_processed_by_title, this returns every surviving file so that
        accumulating structures (e.g. 'hours') can merge rows across multiple uploads.
        """
        raise NotImplementedError


class IStorageService(ABC):
    @abstractmethod
    def download_file(self, storage_id: str) -> bytes:
        raise NotImplementedError


class IExcelParser(ABC):
    @abstractmethod
    def parse_and_analyze(self, file_content: bytes) -> Dict[str, Any]:
        raise NotImplementedError


class IDataSyncService(ABC):
    @abstractmethod
    def sync_from_latest_files(self, target_semester_id: Optional[int] = None) -> Dict[str, Any]:
        raise NotImplementedError

