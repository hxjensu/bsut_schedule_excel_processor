from abc import ABC
from typing import Sequence

from .types import StructureDefinition, StructureMatch

# Visually identical Cyrillic characters that commonly contaminate "Latin" column
# names when the Russian keyboard layout is active in Excel.  After .lower() the
# lowercase Cyrillic forms are substituted with their Latin visual equivalents so
# that subset matching succeeds regardless of which variant was typed.
_CYR_LOWER_TO_LAT: dict[int, int] = str.maketrans({
    'а': 'a',   # а → a
    'е': 'e',   # е → e
    'о': 'o',   # о → o
    'р': 'p',   # р → p
    'с': 'c',   # с → c
    'х': 'x',   # х → x
    'і': 'i',   # і → i  (Ukrainian)
    'к': 'k',   # к → k
})


def normalize_header(value: object) -> str:
    return str(value).strip().lower().translate(_CYR_LOWER_TO_LAT)


def normalize_headers(values: Sequence[object]) -> list[str]:
    # pandas disambiguates repeated Excel headers as Name.1, Name.2, ...
    # Restore only suffixes whose base header actually appeared earlier.
    result = []
    for value in values:
        if not str(value).strip():
            continue
        header = normalize_header(value)
        base, separator, suffix = header.rpartition(".")
        if separator and suffix.isdigit() and base in result:
            header = base
        result.append(header)
    return result


class BaseExcelStructureHandler(ABC):
    structure_code: str = ""
    # "exact"  — all headers must match the definition column list exactly (ordered set equality).
    # "subset" — definition columns are REQUIRED; actual headers may have additional columns.
    match_mode: str = "exact"

    def __init__(self, definition: StructureDefinition):
        if definition.code != self.structure_code:
            raise ValueError(
                f"Handler {self.__class__.__name__} expected '{self.structure_code}', "
                f"got '{definition.code}'."
            )

        self.definition = definition
        self._expected_normalized_columns = normalize_headers(definition.columns)
        self._required_columns_set = frozenset(self._expected_normalized_columns)
        # Allow the JSON definition to override the class-level default.
        self.match_mode = definition.match_mode

    def matches(self, headers: Sequence[object]) -> bool:
        actual = normalize_headers(headers)
        if self.match_mode == "subset":
            # All required columns must appear somewhere in the actual headers.
            actual_set = frozenset(actual)
            return self._required_columns_set.issubset(actual_set)
        return actual == self._expected_normalized_columns

    def process(self, headers: Sequence[object]) -> StructureMatch:
        if not self.matches(headers):
            raise ValueError(
                f"Header mismatch for structure '{self.definition.code}'."
            )

        return StructureMatch(
            code=self.definition.code,
            short_name=self.definition.short_name,
            expected_columns=list(self.definition.columns),
            actual_columns=[str(value).strip() for value in headers if str(value).strip()],
        )
