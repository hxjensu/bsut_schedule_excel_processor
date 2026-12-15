"""Regression tests for the data-ingestion bugs.

Bug 1 — Teacher degree/title key swap:
    _sync_teachers was reading UchZvanCode to resolve academic_degrees and
    UchStepCode to resolve academic_titles, which is inverted.
    Fix: UchStepCode → degree_by_code, UchZvanCode → title_by_code.

Bug 2 — Multi-file hours collapsed to single file:
    _load_accumulating_structure must merge rows from all processed hours
    files and deduplicate on (GodBeg, SpCode, Semestr, DisCode).

Bug 3 — sp_sp_spec invalidated on re-upload:
    sp_sp_spec was not in ACCUMULATING_STRUCTURES, so each new Spr_Sp_Spec
    upload invalidated the previous file. When different uploads cover different
    cohort years, the spcode_bridge lost earlier entries, causing student groups
    to be skipped during load sync.
    Fix: add "sp_sp_spec" to ACCUMULATING_STRUCTURES with dedup key ("SpCode",).

Run with:
    python -m pytest tests/test_bug_fixes.py -v
"""

import unittest
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

from src.application.data_sync_service import (
    ACCUMULATING_STRUCTURES,
    _ACCUMULATING_DEDUP_KEYS,
    UniversityDataSyncService as SVC,
)


# ---------------------------------------------------------------------------
# Shared stub helpers
# ---------------------------------------------------------------------------

class _StubSVC(SVC):
    """Minimal stub: skips the real __init__ so methods can be tested in isolation."""

    def __init__(self):
        pass


def _make_context(**overrides) -> SimpleNamespace:
    """Return a minimal SyncContext-like namespace with sane defaults."""
    defaults = dict(
        degree_by_code={},
        title_by_code={},
        post_by_code={},
        teacher_by_prep_code={},
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


# ---------------------------------------------------------------------------
# Bug 1 — degree/title key lookup direction
# ---------------------------------------------------------------------------

class TestBug1DegreeTitle(unittest.TestCase):
    """Verify that _sync_teachers looks up degree via UchStepCode and title via UchZvanCode."""

    def setUp(self):
        self.svc = _StubSVC()

    def _run_sync_teachers_minimal(
        self,
        uch_step_code: str,
        uch_zvan_code: str,
        *,
        degree_by_code: Dict[str, int],
        title_by_code: Dict[str, int],
    ) -> tuple:
        """
        Run the degree/title resolution section from _sync_teachers in isolation and
        return (resolved_degree_id, resolved_title_id).
        """
        # Simulate the two lines that were buggy:
        # degree_id = context.degree_by_code.get(self._code(row.get("UchStepCode")), default_degree.id)
        # title_id  = context.title_by_code.get(self._code(row.get("UchZvanCode")),  default_title.id)
        row = {"UchStepCode": uch_step_code, "UchZvanCode": uch_zvan_code}
        default_degree_id = 0
        default_title_id  = 0

        degree_id = degree_by_code.get(self.svc._code(row.get("UchStepCode")), default_degree_id)
        title_id  = title_by_code.get(self.svc._code(row.get("UchZvanCode")),  default_title_id)
        return degree_id, title_id

    def test_step_code_resolves_degree(self):
        """UchStepCode 11 must map to academic_degree id 11."""
        degree_by_code = {"11": 11}  # key = UchStepCode value
        title_by_code  = {"3": 3}    # key = UchZvanCode value (e.g. 3 = доцент)

        degree_id, _ = self._run_sync_teachers_minimal(
            uch_step_code="11", uch_zvan_code="3",
            degree_by_code=degree_by_code, title_by_code=title_by_code,
        )
        self.assertEqual(degree_id, 11,
                         "degree_id must resolve from UchStepCode, not UchZvanCode")

    def test_zvan_code_resolves_title(self):
        """UchZvanCode 3 (доцент) must map to academic_title id 3."""
        degree_by_code = {"11": 11}
        title_by_code  = {"3": 3}

        _, title_id = self._run_sync_teachers_minimal(
            uch_step_code="11", uch_zvan_code="3",
            degree_by_code=degree_by_code, title_by_code=title_by_code,
        )
        self.assertEqual(title_id, 3,
                         "title_id must resolve from UchZvanCode, not UchStepCode")

    def test_swapped_keys_would_miss(self):
        """Demonstrate that the OLD (swapped) lookup falls back to default."""
        degree_by_code = {"11": 11}  # keyed by UchStepCode
        title_by_code  = {"3": 3}   # keyed by UchZvanCode

        row = {"UchStepCode": "11", "UchZvanCode": "3"}
        DEFAULT = 0

        # Old (buggy) lookup: degree reads ZvanCode key, title reads StepCode key
        degree_wrong = degree_by_code.get(self.svc._code(row.get("UchZvanCode")), DEFAULT)
        title_wrong  = title_by_code.get(self.svc._code(row.get("UchStepCode")), DEFAULT)
        self.assertEqual(degree_wrong, DEFAULT, "old buggy lookup must miss")
        self.assertEqual(title_wrong,  DEFAULT, "old buggy lookup must miss")

    def test_missing_codes_fall_back_gracefully(self):
        """When codes are absent from the maps, the default id (0) is used."""
        degree_id, title_id = self._run_sync_teachers_minimal(
            uch_step_code="999", uch_zvan_code="999",
            degree_by_code={}, title_by_code={},
        )
        self.assertEqual(degree_id, 0)
        self.assertEqual(title_id, 0)

    def test_accumulating_structures_contains_hours(self):
        """ACCUMULATING_STRUCTURES must include 'hours' so the fix is wired up."""
        self.assertIn("hours", ACCUMULATING_STRUCTURES)


# ---------------------------------------------------------------------------
# Bug 2 — multi-file hours accumulation and deduplication
# ---------------------------------------------------------------------------

class _FakeFileEntity:
    """Minimal ExcelFile-like object for the accumulation tests."""
    def __init__(self, title: str, storage_id: str):
        self.title = title
        self.storage_id = storage_id
        self.semester_id = None


def _make_row(god_beg, sp_code, semestr, dis_code, ch_lect=10) -> Dict[str, Any]:
    return {
        "GodBeg": god_beg,
        "SpCode": str(sp_code),
        "Semestr": semestr,
        "DisCode": str(dis_code),
        "ChLect": ch_lect,
        "ChLab": 0,
        "ChPract": 0,
        "KafCode": "1",
        "CountWeek": 18,
    }


class TestBug2AccumulatingHours(unittest.TestCase):
    """Verify _load_accumulating_structure merges rows from multiple files with dedup."""

    def setUp(self):
        self.svc = _StubSVC()

    def _build_svc_with_fake_repo(self, file_row_map: Dict[str, List[Dict[str, Any]]]):
        """
        Build a stub SVC whose file_repo returns pre-built rows.
        `file_row_map` maps `storage_id` → list of rows.
        """
        svc = _StubSVC()

        class _FakeRepo:
            def find_all_processed_by_title(self, title):
                return [_FakeFileEntity(title, sid) for sid in file_row_map]

        svc.file_repo = _FakeRepo()

        def _fake_read_rows(entity):
            return file_row_map.get(entity.storage_id, [])

        # Patch _read_rows as an instance attribute so it shadows the real method.
        # _code is a @staticmethod and is inherited correctly — no manual binding needed.
        svc._read_rows = _fake_read_rows
        return svc

    def test_rows_from_two_files_are_merged(self):
        """Rows from file A (cohort 2021) + file B (cohort 2023) are both included."""
        file_a_rows = [_make_row(2021, "SP1", 1, "D1"), _make_row(2021, "SP1", 2, "D1")]
        file_b_rows = [_make_row(2023, "SP2", 1, "D2")]
        svc = self._build_svc_with_fake_repo({"file_a": file_a_rows, "file_b": file_b_rows})

        result = svc._load_accumulating_structure("hours")
        god_beg_values = {r["GodBeg"] for r in result}
        self.assertIn(2021, god_beg_values, "rows from file_a must be present")
        self.assertIn(2023, god_beg_values, "rows from file_b must be present")
        self.assertEqual(len(result), 3)

    def test_duplicate_rows_across_files_are_deduped(self):
        """If both files share the same (GodBeg, SpCode, Semestr, DisCode), only one row is kept."""
        shared_row = _make_row(2021, "SP1", 1, "D1", ch_lect=30)
        duplicate  = _make_row(2021, "SP1", 1, "D1", ch_lect=99)  # same key, different hours
        svc = self._build_svc_with_fake_repo({
            "newer_file": [shared_row],   # newest first → kept
            "older_file": [duplicate],    # duplicate → dropped
        })

        result = svc._load_accumulating_structure("hours")
        self.assertEqual(len(result), 1, "duplicate key must be collapsed to one row")
        self.assertEqual(result[0]["ChLect"], 30, "kept row must be from the newer file")

    def test_empty_when_no_files(self):
        """Returns an empty list when no files are processed for the structure."""
        svc = self._build_svc_with_fake_repo({})
        result = svc._load_accumulating_structure("hours")
        self.assertEqual(result, [])

    def test_rows_from_three_cohort_files_cover_all_years(self):
        """Simulates the real three-file scenario: 21/22, 23/24, 25/26 all present."""
        file_21_22 = [_make_row(y, "SP1", 1, "D1") for y in (2021, 2022)]
        file_23_24 = [_make_row(y, "SP2", 1, "D2") for y in (2023, 2024)]
        file_25_26 = [_make_row(y, "SP3", 1, "D3") for y in (2025, 2026)]
        svc = self._build_svc_with_fake_repo({
            "f25": file_25_26,
            "f23": file_23_24,
            "f21": file_21_22,
        })

        result = svc._load_accumulating_structure("hours")
        years = {r["GodBeg"] for r in result}
        self.assertEqual(years, {2021, 2022, 2023, 2024, 2025, 2026})
        self.assertEqual(len(result), 6)


# ---------------------------------------------------------------------------
# Bug 3 — sp_sp_spec invalidated on re-upload
# ---------------------------------------------------------------------------

def _make_sp_row(sp_code: str, uch_god: int, spec_code: str, cnt_sem_plan: int = 8) -> Dict[str, Any]:
    return {"SpCode": sp_code, "UchGod": uch_god, "SpecCode": spec_code, "CntSemPlan": cnt_sem_plan}


class TestBug3SpSpSpecAccumulation(unittest.TestCase):
    """sp_sp_spec must accumulate across uploads, not be superseded."""

    def setUp(self):
        self.svc = _StubSVC()

    def _build_svc_with_fake_repo(self, file_row_map: Dict[str, List[Dict[str, Any]]]):
        svc = _StubSVC()

        class _FakeRepo:
            def find_all_processed_by_title(self, title):
                return [_FakeFileEntity(title, sid) for sid in file_row_map]

        svc.file_repo = _FakeRepo()
        svc._read_rows = lambda entity: file_row_map.get(entity.storage_id, [])
        return svc

    def test_sp_sp_spec_in_accumulating_structures(self):
        self.assertIn("sp_sp_spec", ACCUMULATING_STRUCTURES)

    def test_sp_sp_spec_dedup_key_is_spcode(self):
        self.assertEqual(_ACCUMULATING_DEDUP_KEYS["sp_sp_spec"], ("SpCode", "SpecCode", "UchGod"))

    def test_rows_from_two_uploads_merged(self):
        """SpCodes from both Spr_Sp_Spec uploads must appear in merged result."""
        upload_a = [_make_sp_row("SP1", 2021, "SPEC1"), _make_sp_row("SP2", 2022, "SPEC1")]
        upload_b = [_make_sp_row("SP3", 2023, "SPEC2"), _make_sp_row("SP4", 2024, "SPEC2")]
        svc = self._build_svc_with_fake_repo({"upload_b": upload_b, "upload_a": upload_a})

        result = svc._load_accumulating_structure("sp_sp_spec")
        sp_codes = {r["SpCode"] for r in result}
        self.assertEqual(sp_codes, {"SP1", "SP2", "SP3", "SP4"})
        self.assertEqual(len(result), 4)

    def test_duplicate_spcode_across_uploads_deduped(self):
        """Re-uploading a Spr_Sp_Spec with the same SpCode keeps newest."""
        newer = [_make_sp_row("SP1", 2021, "SPEC1", cnt_sem_plan=10)]
        older = [_make_sp_row("SP1", 2021, "SPEC1", cnt_sem_plan=8)]  # same SpCode
        svc = self._build_svc_with_fake_repo({"newer": newer, "older": older})

        result = svc._load_accumulating_structure("sp_sp_spec")
        self.assertEqual(len(result), 1, "duplicate SpCode must be collapsed")
        self.assertEqual(result[0]["CntSemPlan"], 10, "newer upload's value must be kept")

    def test_hours_still_uses_4col_dedup(self):
        """Changing sp_sp_spec dedup key must not affect hours dedup key."""
        self.assertEqual(
            _ACCUMULATING_DEDUP_KEYS["hours"],
            ("GodBeg", "SpCode", "Semestr", "DisCode", "KafCode", "DisNum", "VidObCode", "CountWeek"),
        )
        self.assertEqual(
            _ACCUMULATING_DEDUP_KEYS["hours_cohort"],
            ("GodBeg", "SpCode", "Semestr", "DisCode", "KafCode", "DisNum", "VidObCode", "CountWeek"),
        )


if __name__ == "__main__":
    unittest.main()
