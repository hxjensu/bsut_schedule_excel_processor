"""Unit tests for semester math helpers in UniversityDataSyncService.

Run with: python -m unittest discover -s tests
"""
import unittest

from src.application.data_sync_service import UniversityDataSyncService as SVC


class TestSemesterRelativeSemestr(unittest.TestCase):
    """relative_semestr = (start_year - admission_year) * 2 + number"""

    def test_second_semester_2025_2026_for_2023_admission(self):
        # Group admitted 2023, target = 2nd sem of 2025/2026
        # Course = (2025 - 2023) + 1 = 3
        # Relative semestr = (2025 - 2023)*2 + 2 = 6
        result = SVC._semester_relative_semestr(start_year=2025, admission_year=2023, number=2)
        self.assertEqual(result, 6)

    def test_first_semester_2025_2026_for_2025_admission(self):
        # Freshmen: admitted 2025, 1st sem → relative = (2025-2025)*2 + 1 = 1
        result = SVC._semester_relative_semestr(start_year=2025, admission_year=2025, number=1)
        self.assertEqual(result, 1)

    def test_first_semester_2025_2026_for_2024_admission(self):
        # 2nd year, 1st sem → relative = (2025-2024)*2 + 1 = 3
        result = SVC._semester_relative_semestr(start_year=2025, admission_year=2024, number=1)
        self.assertEqual(result, 3)

    def test_second_semester_for_same_year(self):
        # GodBeg=2026, target start_year=2026, number=2 → relative = 0*2 + 2 = 2
        result = SVC._semester_relative_semestr(start_year=2026, admission_year=2026, number=2)
        self.assertEqual(result, 2)


class TestCourseFromSemester(unittest.TestCase):
    """course = (start_year - admission_year) + 1"""

    def test_first_year(self):
        self.assertEqual(SVC._course_from_semester(start_year=2025, admission_year=2025), 1)

    def test_third_year(self):
        self.assertEqual(SVC._course_from_semester(start_year=2025, admission_year=2023), 3)


class TestAdmissionYearFromCourse(unittest.TestCase):
    """Inverse of _course_from_semester: admission_year = start_year - (course - 1)"""

    def test_first_year_students(self):
        self.assertEqual(SVC._admission_year_from_course(start_year=2025, course=1), 2025)

    def test_third_year_students(self):
        # ГИ-21 in 2nd sem of 2025/2026 → course 3 → admitted 2023
        self.assertEqual(SVC._admission_year_from_course(start_year=2025, course=3), 2023)

    def test_roundtrip(self):
        for start_year in (2024, 2025, 2026):
            for admission_year in (2021, 2022, 2023, 2024, start_year):
                with self.subTest(start_year=start_year, admission_year=admission_year):
                    course = SVC._course_from_semester(
                        start_year=start_year, admission_year=admission_year
                    )
                    recovered = SVC._admission_year_from_course(
                        start_year=start_year, course=course
                    )
                    self.assertEqual(recovered, admission_year)


if __name__ == "__main__":
    unittest.main()
