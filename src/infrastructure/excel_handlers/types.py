from dataclasses import dataclass, field
from typing import List


@dataclass(frozen=True)
class StructureDefinition:
    code: str
    short_name: str
    columns: List[str]
    match_mode: str = "exact"


@dataclass(frozen=True)
class StructureMatch:
    code: str
    short_name: str
    expected_columns: List[str]
    actual_columns: List[str]
