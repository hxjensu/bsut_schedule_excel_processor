import io
import logging
import warnings
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd

# openpyxl emits a UserWarning for .xls files that contain header/footer
# metadata it cannot parse. The warning is cosmetic — data reads correctly.
warnings.filterwarnings(
    "ignore",
    message="Cannot parse header or footer",
    category=UserWarning,
)

# xlrd logs OLE2 structure inconsistencies at WARNING level for some .xls files.
# These are cosmetic internal format quirks and do not affect data extraction.
logging.getLogger("xlrd").setLevel(logging.ERROR)

from src.domain.ports import IExcelParser
from src.infrastructure.excel_handlers import (
    StructureHandlerRegistry,
    StructureNotMatchedError,
)


class StructureAwareExcelParser(IExcelParser):
    def __init__(self, structures_config_path: str | Path | None = None, engine=None):
        if structures_config_path is None:
            structures_config_path = Path(__file__).resolve().parent / "excel_handlers" / "structures.json"
        self.registry = StructureHandlerRegistry(structures_config_path, engine=engine)

    def parse_and_analyze(self, file_content: bytes) -> Dict[str, Any]:
        headers = self._extract_headers(file_content)
        match = self.registry.match(headers)
        return {
            "structure": {
                "code": match.code,
                "short_name": match.short_name,
                "expected_columns": match.expected_columns,
                "actual_columns": match.actual_columns,
            }
        }

    @staticmethod
    def _extract_headers(file_content: bytes) -> List[str]:
        try:
            dataframe = pd.read_excel(io.BytesIO(file_content), nrows=0)
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"Failed to read Excel headers: {exc}") from exc

        headers = [str(column).strip() for column in dataframe.columns if str(column).strip()]
        if not headers:
            raise ValueError("Excel file has no readable header row.")
        return headers


PandasExcelParser = StructureAwareExcelParser


__all__ = [
    "PandasExcelParser",
    "StructureAwareExcelParser",
    "StructureNotMatchedError",
]
