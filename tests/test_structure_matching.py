"""Unit tests for Excel structure matching (exact and subset modes).

Run with: python -m unittest discover -s tests
"""
import json
import tempfile
import unittest

from src.infrastructure.excel_handlers.registry import (
    StructureHandlerRegistry,
    StructureNotMatchedError,
)


def _make_registry(structures: dict) -> StructureHandlerRegistry:
    """Write a temp structures.json and return a registry loaded from it."""
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".json", delete=False, encoding="utf-8"
    ) as f:
        json.dump(structures, f)
        path = f.name
    return StructureHandlerRegistry(path)


# ---------------------------------------------------------------------------
# Exact-match mode (existing behaviour preserved)
# ---------------------------------------------------------------------------

class TestExactMatchMode(unittest.TestCase):
    STRUCTURES = {
        "discipline": {
            "short_name": "discipline",
            "columns": ["DisCode", "DisNameS", "DisNameL"],
        }
    }

    def test_matches_exact_headers(self):
        registry = _make_registry(self.STRUCTURES)
        match = registry.match(["DisCode", "DisNameS", "DisNameL"])
        self.assertEqual(match.short_name, "discipline")

    def test_rejects_extra_column(self):
        registry = _make_registry(self.STRUCTURES)
        with self.assertRaises(StructureNotMatchedError):
            registry.match(["DisCode", "DisNameS", "DisNameL", "Extra"])

    def test_rejects_missing_column(self):
        registry = _make_registry(self.STRUCTURES)
        with self.assertRaises(StructureNotMatchedError):
            registry.match(["DisCode", "DisNameS"])

    def test_case_insensitive(self):
        registry = _make_registry(self.STRUCTURES)
        match = registry.match(["discode", "disnames", "disnamel"])
        self.assertEqual(match.short_name, "discipline")


# ---------------------------------------------------------------------------
# Subset-match mode (new behaviour for hours and sp_sp_spec)
# ---------------------------------------------------------------------------

class TestSubsetMatchModeHours(unittest.TestCase):
    STRUCTURES = {
        "hours": {
            "short_name": "hours",
            "match_mode": "subset",
            "columns": [
                "GodBeg", "KafCode", "SpCode", "Semestr",
                "ChLect", "ChLab", "ChPract", "DisCode",
            ],
        }
    }

    def _registry(self):
        return _make_registry(self.STRUCTURES)

    def test_matches_exact_required_columns(self):
        match = self._registry().match(
            ["GodBeg", "KafCode", "SpCode", "Semestr", "ChLect", "ChLab", "ChPract", "DisCode"]
        )
        self.assertEqual(match.short_name, "hours")

    def test_matches_41_column_file(self):
        """The real ____ВСЕ ЧАСы_NN_NN.xls has 41 columns."""
        headers = [
            "GodBeg", "KafCode", "FacCode", "SpCode", "SpecCode", "Semestr",
            "DisNum", "ChVsegoAll", "ChVsegoN", "ZachEd", "ChSem",
            "ChLect", "ChLab", "ChPract", "ChPractN", "ChKr", "ChSurs",
            "KorLect", "KorLab", "KorPract", "DisCode",
        ]
        match = self._registry().match(headers)
        self.assertEqual(match.short_name, "hours")

    def test_rejects_when_required_column_missing(self):
        # Remove "DisCode" — should not match
        headers = ["GodBeg", "KafCode", "SpCode", "Semestr", "ChLect", "ChLab", "ChPract"]
        with self.assertRaises(StructureNotMatchedError):
            self._registry().match(headers)

    def test_legacy_file_does_not_match(self):
        """The plain ____ВСЕ ЧАСЫ.xls has garbled headers — must not match hours."""
        garbled = ["acCode", "isNameLF", "isCode", "avtomatizatsiya"]
        with self.assertRaises(StructureNotMatchedError):
            self._registry().match(garbled)


class TestSubsetMatchModeSpSpSpec(unittest.TestCase):
    STRUCTURES = {
        "sp_sp_spec": {
            "short_name": "sp_sp_spec",
            "match_mode": "subset",
            "columns": ["UchGod", "SpCode", "SpecCode"],
        }
    }

    def test_matches_with_many_extra_columns(self):
        headers = [
            "UchGod", "SpCode", "SpecCode", "NameCode", "SpNaprCode",
            "CntGrup", "BPCode", "SpSrokOb", "SpSrokObReal",
        ]
        match = _make_registry(self.STRUCTURES).match(headers)
        self.assertEqual(match.short_name, "sp_sp_spec")


class TestRealStructuresJson(unittest.TestCase):
    """Verify the actual structures.json in the project loads correctly."""

    def setUp(self):
        self.registry = StructureHandlerRegistry(
            "src/infrastructure/excel_handlers/structures.json"
        )

    def test_hours_structure_present_with_subset_mode(self):
        h = next(
            (h for h in self.registry._handlers if h.definition.code == "hours"), None
        )
        self.assertIsNotNone(h, "hours structure missing from structures.json")
        self.assertEqual(h.match_mode, "subset")

    def test_sp_sp_spec_structure_present_with_subset_mode(self):
        h = next(
            (h for h in self.registry._handlers if h.definition.code == "sp_sp_spec"), None
        )
        self.assertIsNotNone(h, "sp_sp_spec structure missing from structures.json")
        self.assertEqual(h.match_mode, "subset")

    def test_discipline_still_uses_exact_mode(self):
        h = next(h for h in self.registry._handlers if h.definition.code == "discipline")
        self.assertEqual(h.match_mode, "exact")

    def test_hours_matches_real_41_column_headers(self):
        big_headers = [
            "GodBeg", "KafCode", "FacCode", "SpCode", "SpecCode", "Semestr",
            "DisNum", "ChVsegoAll", "ChVsegoN", "ZachEd", "ChSem",
            "ChLect", "ChLab", "ChPract", "ChPractN", "ChKr", "ChSurs",
            "DisCode",
        ]
        match = self.registry.match(big_headers)
        self.assertEqual(match.short_name, "hours")

    def test_teacher_structure_present(self):
        h = next(
            (h for h in self.registry._handlers if h.definition.code == "teachers"), None
        )
        self.assertIsNotNone(h, "teachers structure missing from structures.json")

    def test_teacher_on_kafedras_structure_present(self):
        h = next(
            (h for h in self.registry._handlers if h.definition.code == "teacher_on_kafedras"), None
        )
        self.assertIsNotNone(h, "teacher_on_kafedras structure missing from structures.json")


# ---------------------------------------------------------------------------
# Teacher file routing — Spr_Prep vs Spr_Prep_Kaf must not collide
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Cyrillic homoglyph tolerance
# ---------------------------------------------------------------------------

class TestCyrillicHomoglyphs(unittest.TestCase):
    """Verify that Cyrillic lookalike characters in column names do not break matching.

    Excel files created on a Russian system often contain column names where some
    Latin letters were accidentally typed in Cyrillic (e.g. 'а' U+0430 instead of
    'a' U+0061).  normalize_header must absorb these so subset matching still works.
    """

    HOURS_STRUCTURES = {
        "hours": {
            "short_name": "hours",
            "match_mode": "subset",
            "columns": [
                "GodBeg", "KafCode", "SpCode", "Semestr",
                "ChLect", "ChLab", "ChPract", "DisCode",
            ],
        }
    }

    def _registry(self):
        return _make_registry(self.HOURS_STRUCTURES)

    def test_cyrillic_a_in_kafcode(self):
        # 'а' (U+0430) in 'KаfCode' looks like Latin 'a' but is Cyrillic
        headers = ["GodBeg", "KаfCode", "SpCode", "Semestr",
                   "ChLect", "ChLab", "ChPract", "DisCode"]
        match = self._registry().match(headers)
        self.assertEqual(match.short_name, "hours")

    def test_cyrillic_e_in_discode(self):
        # 'е' (U+0435) in 'DisCodе' looks like Latin 'e' but is Cyrillic
        headers = ["GodBeg", "KafCode", "SpCode", "Semestr",
                   "ChLect", "ChLab", "ChPract", "DisCodе"]
        match = self._registry().match(headers)
        self.assertEqual(match.short_name, "hours")

    def test_cyrillic_o_in_godbeg(self):
        # 'о' (U+043E, Cyrillic) instead of Latin 'o' (U+006F) in GodBeg
        headers = ["GоdBeg", "KafCode", "SpCode", "Semestr",
                   "ChLect", "ChLab", "ChPract", "DisCode"]
        match = self._registry().match(headers)
        self.assertEqual(match.short_name, "hours")

    def test_user_described_23_24_column_set(self):
        """Exact column set the user described for ____ВСЕ ЧАСы_23_24.xls."""
        headers = ["GodBeg", "KafCode", "FacCode", "SpCode", "Semestr",
                   "ChLect", "ChLab", "ChPract", "CountWeek", "DisCode"]
        match = self._registry().match(headers)
        self.assertEqual(match.short_name, "hours")

    def test_user_described_23_24_with_mixed_homoglyphs(self):
        """Same column set but with some Cyrillic lookalikes mixed in."""
        headers = [
            "GodBeg",
            "KаfCode",    # Cyrillic а
            "FacCode",
            "SpCodе",     # Cyrillic е
            "Semestr",
            "ChLect",
            "ChLab",
            "ChPract",
            "CountWeek",
            "DisCodе",    # Cyrillic е
        ]
        match = self._registry().match(headers)
        self.assertEqual(match.short_name, "hours")


class TestHoursCohortVsHours(unittest.TestCase):
    """Verify that year-specific cohort files route to hours_cohort and generic to hours."""

    def setUp(self):
        self.registry = StructureHandlerRegistry(
            "src/infrastructure/excel_handlers/structures.json"
        )

    def test_10col_cohort_file_routes_to_hours_cohort(self):
        headers = [
            "GodBeg", "KafCode", "FacCode", "SpCode", "Semestr",
            "ChLect", "ChLab", "ChPract", "CountWeek", "DisCode",
        ]
        match = self.registry.match(headers)
        self.assertEqual(match.short_name, "hours_cohort")

    def test_8col_generic_file_routes_to_hours(self):
        headers = ["GodBeg", "KafCode", "SpCode", "Semestr", "ChLect", "ChLab", "ChPract", "DisCode"]
        match = self.registry.match(headers)
        self.assertEqual(match.short_name, "hours")

    def test_cohort_file_with_homoglyphs_routes_to_hours_cohort(self):
        # Cyrillic а in KаfCode, Cyrillic е in DisCodе
        headers = [
            "GodBeg", "KаfCode", "FacCode", "SpCode", "Semestr",
            "ChLect", "ChLab", "ChPract", "CountWeek", "DisCodе",
        ]
        match = self.registry.match(headers)
        self.assertEqual(match.short_name, "hours_cohort")

    def test_cohort_file_without_countweek_falls_to_hours(self):
        # FacCode present but CountWeek absent → doesn't match hours_cohort → hours
        headers = ["GodBeg", "KafCode", "FacCode", "SpCode", "Semestr",
                   "ChLect", "ChLab", "ChPract", "DisCode"]
        match = self.registry.match(headers)
        self.assertEqual(match.short_name, "hours")

    def test_both_in_accumulating_structures(self):
        from src.application.data_sync_service import ACCUMULATING_STRUCTURES
        self.assertIn("hours_cohort", ACCUMULATING_STRUCTURES)
        self.assertIn("hours", ACCUMULATING_STRUCTURES)


class TestTeacherFileRouting(unittest.TestCase):
    """The two teacher-related files must route to distinct structures."""

    # Real headers from Spr_Prep.xls (преподаватель/)
    SPR_PREP_HEADERS = [
        "PrepCode", "KafCode", "PrepFioF", "PrepFioI", "PrepFioO",
        "PostCode", "UchStepCode", "UchZvanCode", "Sovm",
    ]

    # Real headers from Spr_Prep_Kaf.xlsx (2026_02_27/)
    SPR_PREP_KAF_HEADERS = [
        "KafCode", "PrepCode", "PrepFioF", "PrepFioI", "PrepFioO",
        "PostCode", "rang1code", "rangcode", "STAVKA", "Rabota",
        "Sovmes", "Shtat", "UVOLEN", "STATUSCODE", "UTV",
    ]

    def setUp(self):
        self.registry = StructureHandlerRegistry(
            "src/infrastructure/excel_handlers/structures.json"
        )

    def test_spr_prep_routes_to_teachers(self):
        match = self.registry.match(self.SPR_PREP_HEADERS)
        self.assertEqual(match.code, "teachers")

    def test_spr_prep_kaf_routes_to_teacher_on_kafedras(self):
        match = self.registry.match(self.SPR_PREP_KAF_HEADERS)
        self.assertEqual(match.code, "teacher_on_kafedras")

    def test_spr_prep_does_not_match_teacher_on_kafedras(self):
        with self.assertRaises(Exception):
            # Force match against only teacher_on_kafedras structure
            structures = {
                "teacher_on_kafedras": {
                    "short_name": "teacher_on_kafedras",
                    "columns": self.SPR_PREP_KAF_HEADERS,
                }
            }
            reg = _make_registry(structures)
            reg.match(self.SPR_PREP_HEADERS)

    def test_spr_prep_kaf_does_not_match_teachers(self):
        with self.assertRaises(Exception):
            structures = {
                "teachers": {
                    "short_name": "teachers",
                    "columns": self.SPR_PREP_HEADERS,
                }
            }
            reg = _make_registry(structures)
            reg.match(self.SPR_PREP_KAF_HEADERS)


if __name__ == "__main__":
    unittest.main()
