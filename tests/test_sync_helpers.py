"""Unit tests for data_sync_service helper methods.

Run with: python -m unittest discover -s tests
"""
import unittest
from datetime import date
from unittest.mock import MagicMock, call, patch

from src.application.data_sync_service import UniversityDataSyncService as SVC
from src.infrastructure.db.university_models import (
    CurriculumStreamModel,
    SemesterModel,
    StudentGroupModel,
    StudentGroupSemesterModel,
)


class _StubSVC(SVC):
    """Minimal stub: skips the real __init__ so we can call instance methods in isolation."""

    def __init__(self):
        pass


# ---------------------------------------------------------------------------
# _parse_group_specs
# ---------------------------------------------------------------------------

class TestParseGroupSpecs(unittest.TestCase):
    def setUp(self):
        self.svc = _StubSVC()

    def test_single_group_with_course(self):
        result = self.svc._parse_group_specs("ГИ-21")
        self.assertIn(("ГИ", 2), result)

    def test_course_extracted_from_first_digit(self):
        result = self.svc._parse_group_specs("ГИ-21")
        course_map = {name: course for name, course in result}
        self.assertEqual(course_map.get("ГИ"), 2)

    def test_multiple_groups_space_separated(self):
        result = self.svc._parse_group_specs("ГБ-11 ГТ-11 ГИ-21")
        names = [name for name, _ in result]
        self.assertIn("ГБ", names)
        self.assertIn("ГТ", names)
        self.assertIn("ГИ", names)

    def test_global_course_with_group_suffix_and_annotations(self):
        result = self.svc._parse_group_specs('Вс,Мс-1,Тс-1,ИмС25 курс 1 сем 1 уст')
        self.assertIn(('Вс', 1), result)
        self.assertIn(('ИмС', 1), result)
        self.assertIn(('Мс', 1), result)
        self.assertNotIn(('уст', 1), result)
        self.assertNotIn(('сем', 1), result)

    def test_empty_string_returns_empty(self):
        self.assertEqual(self.svc._parse_group_specs(""), [])

    def test_none_returns_empty(self):
        self.assertEqual(self.svc._parse_group_specs(None), [])

    def test_deduplication(self):
        result = self.svc._parse_group_specs("ГИ-21 ГИ-21")
        self.assertEqual(result.count(("ГИ", 2)), 1)

    def test_trailing_dot_stripped(self):
        result = self.svc._parse_group_specs("ГБ-11 ГТ-11 ГИ-21.")
        names = [name for name, _ in result]
        self.assertIn("ГИ", names)


# ---------------------------------------------------------------------------
# _build_spcode_bridge
# ---------------------------------------------------------------------------

class TestBuildSpcodeBridge(unittest.TestCase):
    def setUp(self):
        self.svc = _StubSVC()

    def _make_context(self, speciality_map):
        ctx = MagicMock()
        ctx.spcode_bridge = {}
        ctx.cnt_sem_plan_by_cohort = {}
        ctx.speciality_by_spec_code = speciality_map
        return ctx

    def test_builds_bridge_from_sp_sp_spec_rows(self):
        ctx = self._make_context({"1": 101})
        self.svc._build_spcode_bridge(
            {
                "sp_sp_spec": [
                    {"SpCode": "15", "SpecCode": "1", "UchGod": "2023"},
                    {"SpCode": "16", "SpecCode": "1", "UchGod": "2024"},
                ]
            },
            ctx,
        )
        self.assertEqual(ctx.spcode_bridge, {("15", 2023): [101], ("16", 2024): [101]})

    def test_skips_missing_spec_code(self):
        ctx = self._make_context({})
        self.svc._build_spcode_bridge(
            {"sp_sp_spec": [{"SpCode": "15", "SpecCode": None, "UchGod": "2023"}]},
            ctx,
        )
        self.assertEqual(ctx.spcode_bridge, {})

    def test_skips_unknown_speciality(self):
        ctx = self._make_context({})  # no known specialities
        self.svc._build_spcode_bridge(
            {"sp_sp_spec": [{"SpCode": "15", "SpecCode": "99", "UchGod": "2023"}]},
            ctx,
        )
        self.assertEqual(ctx.spcode_bridge, {})

    def test_empty_dataset_is_noop(self):
        ctx = self._make_context({})
        self.svc._build_spcode_bridge({}, ctx)
        self.assertEqual(ctx.spcode_bridge, {})

    def test_captures_cnt_sem_plan_per_cohort(self):
        ctx = self._make_context({"1": 101})
        self.svc._build_spcode_bridge(
            {
                "sp_sp_spec": [
                    {"SpCode": "15", "SpecCode": "1", "UchGod": "2023", "CntSemPlan": "8"},
                    {"SpCode": "16", "SpecCode": "1", "UchGod": "2023", "CntSemPlan": "10"},
                ]
            },
            ctx,
        )
        # max of 8 and 10 for the same cohort (speciality_id=101, admission_year=2023)
        self.assertEqual(ctx.cnt_sem_plan_by_cohort.get((101, 2023)), 10)

    def test_ignores_zero_cnt_sem_plan(self):
        ctx = self._make_context({"1": 101})
        self.svc._build_spcode_bridge(
            {"sp_sp_spec": [{"SpCode": "15", "SpecCode": "1", "UchGod": "2023", "CntSemPlan": "0"}]},
            ctx,
        )
        self.assertNotIn((101, 2023), ctx.cnt_sem_plan_by_cohort)

    def test_absent_cnt_sem_plan_leaves_cohort_unmapped(self):
        ctx = self._make_context({"1": 101})
        self.svc._build_spcode_bridge(
            {"sp_sp_spec": [{"SpCode": "15", "SpecCode": "1", "UchGod": "2023"}]},
            ctx,
        )
        self.assertNotIn((101, 2023), ctx.cnt_sem_plan_by_cohort)


# ---------------------------------------------------------------------------
# _reset_semester_scope
# ---------------------------------------------------------------------------

class TestResetSemesterScope(unittest.TestCase):
    def setUp(self):
        self.svc = _StubSVC()
        self.svc.session = MagicMock()

    def test_preserves_pivot_rows_and_deletes_streams(self):
        """Must delete curriculum_streams (not student_group_semesters) so lifetime data survives."""
        target = MagicMock(spec=SemesterModel)
        target.id = 7
        target.number = 2
        target.start_year = 2025
        target.end_year = 2026

        # session.query(StudentGroupSemesterModel).filter_by(semester_id=7).all() → [fake_gs]
        fake_gs = MagicMock()
        fake_gs.id = 42
        query_mock = MagicMock()
        filter_mock = MagicMock()
        filter_mock.all.return_value = [fake_gs]
        query_mock.filter_by.return_value = filter_mock
        self.svc.session.query.return_value = query_mock

        self.svc._reset_semester_scope(target)

        # First call: fetch group-semester IDs for the target semester
        self.assertEqual(
            self.svc.session.query.call_args_list[0],
            call(StudentGroupSemesterModel),
        )
        # Second call: delete curriculum_streams in those group-semesters
        self.assertEqual(
            self.svc.session.query.call_args_list[1],
            call(CurriculumStreamModel),
        )
        self.svc.session.flush.assert_called_once()


# ---------------------------------------------------------------------------
# _provision_all_semesters_for_group
# ---------------------------------------------------------------------------

class TestProvisionAllSemestersForGroup(unittest.TestCase):
    def setUp(self):
        self.svc = _StubSVC()
        self.svc.session = MagicMock()
        self.svc._apply_reference_fields = MagicMock()
        self.svc.session.query.return_value.filter_by.return_value.first.return_value = None

    def _make_group(self, year: int) -> StudentGroupModel:
        g = MagicMock(spec=StudentGroupModel)
        g.id = 99
        g.year_of_admission = date(year, 9, 1)
        return g

    def _fake_get_or_create(self, calls_list):
        def fn(model, *, lookup, values):
            calls_list.append((model, lookup, values))
            m = MagicMock()
            m.id = len(calls_list)
            return m
        self.svc._get_or_create = fn

    def test_creates_correct_number_of_rows(self):
        """4-year programme → 4 years × 2 semesters × 2 models = 16 _get_or_create calls."""
        calls = []
        self._fake_get_or_create(calls)
        self.svc._provision_all_semesters_for_group(self._make_group(2023), duration_of_study=4)

        semester_calls = [c for c in calls if c[0] is SemesterModel]
        gs_calls = [c for c in calls if c[0] is StudentGroupSemesterModel]
        self.assertEqual(len(semester_calls), 8)
        self.assertEqual(len(gs_calls), 8)

    def test_semester_years_are_correct(self):
        calls = []
        self._fake_get_or_create(calls)
        self.svc._provision_all_semesters_for_group(self._make_group(2023), duration_of_study=4)

        semester_lookups = [lk for model, lk, _ in calls if model is SemesterModel]
        expected = [
            {"start_year": 2023, "end_year": 2024, "number": 1},
            {"start_year": 2023, "end_year": 2024, "number": 2},
            {"start_year": 2024, "end_year": 2025, "number": 1},
            {"start_year": 2024, "end_year": 2025, "number": 2},
            {"start_year": 2025, "end_year": 2026, "number": 1},
            {"start_year": 2025, "end_year": 2026, "number": 2},
            {"start_year": 2026, "end_year": 2027, "number": 1},
            {"start_year": 2026, "end_year": 2027, "number": 2},
        ]
        self.assertEqual(semester_lookups, expected)

    def test_duration_18_written_to_group_semester(self):
        """group_semester rows must use duration=18 (Ruby API convention)."""
        calls = []
        self._fake_get_or_create(calls)
        self.svc._provision_all_semesters_for_group(self._make_group(2023), duration_of_study=1)

        gs_values = [v for model, _, v in calls if model is StudentGroupSemesterModel]
        self.assertEqual(len(gs_values), 2)
        for v in gs_values:
            self.assertEqual(v["duration"], 18)

    def test_noop_when_no_admission_date(self):
        g = MagicMock(spec=StudentGroupModel)
        g.year_of_admission = None
        calls = []
        self.svc._get_or_create = lambda *a, **kw: calls.append(1) or MagicMock()
        self.svc._provision_all_semesters_for_group(g, duration_of_study=4)
        self.assertEqual(calls, [])

    def test_noop_when_duration_zero(self):
        calls = []
        self.svc._get_or_create = lambda *a, **kw: calls.append(1) or MagicMock()
        self.svc._provision_all_semesters_for_group(self._make_group(2023), duration_of_study=0)
        self.assertEqual(calls, [])

    def test_cnt_sem_plan_overrides_duration_times_two(self):
        """CntSemPlan=10 → 10 semester rows, not 4×2=8."""
        calls = []
        self._fake_get_or_create(calls)
        self.svc._provision_all_semesters_for_group(
            self._make_group(2023), duration_of_study=4, cnt_sem_plan=10
        )
        semester_calls = [c for c in calls if c[0] is SemesterModel]
        gs_calls = [c for c in calls if c[0] is StudentGroupSemesterModel]
        self.assertEqual(len(semester_calls), 10)
        self.assertEqual(len(gs_calls), 10)

    def test_cnt_sem_plan_semester_years_correct(self):
        """5th semester (i=4) should land in year+2 semester 1."""
        calls = []
        self._fake_get_or_create(calls)
        self.svc._provision_all_semesters_for_group(
            self._make_group(2023), duration_of_study=4, cnt_sem_plan=10
        )
        semester_lookups = [lk for model, lk, _ in calls if model is SemesterModel]
        # i=4 → year_offset=2, number=1
        self.assertIn({"start_year": 2025, "end_year": 2026, "number": 1}, semester_lookups)
        # i=9 → year_offset=4, number=2
        self.assertIn({"start_year": 2027, "end_year": 2028, "number": 2}, semester_lookups)

    def test_cnt_sem_plan_none_falls_back_to_duration_times_two(self):
        """Passing cnt_sem_plan=None must behave identically to omitting it."""
        calls_a = []
        calls_b = []

        def fake_a(model, *, lookup, values):
            calls_a.append(model)
            m = MagicMock(); m.id = len(calls_a); return m

        def fake_b(model, *, lookup, values):
            calls_b.append(model)
            m = MagicMock(); m.id = len(calls_b); return m

        self.svc._get_or_create = fake_a
        self.svc._provision_all_semesters_for_group(self._make_group(2023), duration_of_study=4)

        self.svc._get_or_create = fake_b
        self.svc._provision_all_semesters_for_group(self._make_group(2023), duration_of_study=4, cnt_sem_plan=None)

        self.assertEqual(len(calls_a), len(calls_b))


# ---------------------------------------------------------------------------
# semester_id threading through sync_from_latest_files
# ---------------------------------------------------------------------------

class TestSyncFromLatestFilesSignature(unittest.TestCase):
    def test_accepts_target_semester_id(self):
        import inspect
        sig = inspect.signature(SVC.sync_from_latest_files)
        self.assertIn("target_semester_id", sig.parameters)

    def test_target_semester_id_defaults_to_none(self):
        import inspect
        sig = inspect.signature(SVC.sync_from_latest_files)
        default = sig.parameters["target_semester_id"].default
        self.assertIsNone(default)


if __name__ == "__main__":
    unittest.main()
