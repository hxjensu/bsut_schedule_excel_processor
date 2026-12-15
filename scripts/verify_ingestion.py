"""Lightweight end-to-end verification harness for UniversityDataSyncService.

Runs a full sync against the real Excel files WITHOUT needing Redis, MinIO,
or a running Docker stack.  Uses SQLite in-memory for speed; set the env var
VERIFY_DB_URL to a throwaway Postgres DSN for higher-fidelity validation.

Usage (from apps/excel_processor/):
    VERIFY_DATA_DIR="../../Данные_для_расписания — копия" \\
        python scripts/verify_ingestion.py

Optional env vars:
    VERIFY_DB_URL   — SQLAlchemy DSN; defaults to sqlite:///:memory:
    VERIFY_DATA_DIR — path to the folder containing the legacy Excel files;
                      defaults to ../../Данные_для_расписания — копия
"""

from __future__ import annotations

import glob
import logging
import os
import sys
from pathlib import Path
from typing import List, Optional

# Allow running from apps/excel_processor directly
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from src.application.data_sync_service import UniversityDataSyncService
from src.domain.models import ExcelFile, FileStatus
from src.domain.ports import IFileRepository, IStorageService
from src.infrastructure.db.models import Base as InfraBase
from src.infrastructure.db.university_models import (
    AcademicDegreeModel,
    AcademicTitleModel,
    CurriculumStreamModel,
    RoomAviabilityModel,
    RoomModel,
    SemesterModel,
    SpecialityModel,
    StudentGroupModel,
    StudentGroupSemesterModel,
    StudyLoadRequirementModel,
    SubjectModel,
    TeacherModel,
    TeachingAssignmentModel,
)
from src.infrastructure.db.models import Base as ExcelBase

logging.basicConfig(
    level=logging.INFO,
    format="%(levelname)s  %(name)s  %(message)s",
)
logger = logging.getLogger("verify_ingestion")

# ---------------------------------------------------------------------------
# Fake infrastructure
# ---------------------------------------------------------------------------


class _FakeExcelFile:
    """Minimal ExcelFile-like object used by FakeRepo."""

    def __init__(self, title: str, storage_id: str, semester_id: Optional[int] = None):
        self.id = hash((title, storage_id))
        self.title = title
        self.storage_id = storage_id  # stores the real filesystem path
        self.status = FileStatus.PROCESSED
        self.metadata = {}
        self.semester_id = semester_id
        self.created_at = None
        self.updated_at = None


class FakeStorage(IStorageService):
    """Reads bytes straight from the local filesystem."""

    def download_file(self, path: str) -> bytes:
        with open(path, "rb") as fh:
            return fh.read()


class FakeRepo(IFileRepository):
    """Maps structure codes to real file paths resolved from the data directory."""

    def __init__(self, data_dir: Path, semester_id: Optional[int] = None):
        self._data_dir = data_dir
        self._semester_id = semester_id
        self._mapping: dict[str, list[str]] = self._build_mapping()

    # ------------------------------------------------------------------
    def _find(self, *basenames: str) -> Optional[str]:
        """Return the first file matching any of the given basenames, or None."""
        for name in basenames:
            hits = [
                p for p in glob.glob(str(self._data_dir / "**" / name), recursive=True)
                if os.path.basename(p) == name
            ]
            if hits:
                return hits[0]
        return None

    def _build_mapping(self) -> dict[str, list[str]]:
        d = self._data_dir
        hours_files = [
            p for p in [
                self._find("____ВСЕ ЧАСы_25_26.xls"),
                self._find("____ВСЕ ЧАСы_23_24.xls"),
                self._find("____ВСЕ ЧАСы_21_22.xls"),
                self._find("____ВСЕ ЧАСЫ.xls"),
            ]
            if p is not None
        ]
        return {
            "discipline_types":    [p for p in [self._find("Vid_TipZan.xls")]   if p],
            "auditory_type":       [p for p in [self._find("Vid_AudType.xls")]  if p],
            "housing_types":       [p for p in [self._find("Vid_Housing.xls")]  if p],
            "housing":             [p for p in [self._find("Spr_Housing.xls")]  if p],
            "obrounds":            [p for p in [self._find("Vid_Oborud.xls")]   if p],
            "auditory_obround_count": [p for p in [self._find("Spr_AudOb.xls")] if p],
            "auditories":          [p for p in [self._find("Spr_Aud.xls")]      if p],
            "faculties":           [p for p in [self._find("Spr_Facult.xls")]   if p],
            "kafedras":            [p for p in [self._find("Spr_Kaf.xls")]      if p],
            "discipline":          [p for p in [self._find("Spr_Dis.xls")]      if p],
            "post":                [p for p in [self._find("Vid_Post.xls")]      if p],
            "uch_stepen":          [p for p in [self._find("Vid_UchStep.xls")]  if p],
            "uch_zvanie":          [p for p in [self._find("Vid_UchZvan.xls")]  if p],
            "teachers":            [p for p in [self._find("Spr_Prep.xls")]     if p],
            "teacher_on_kafedras": [p for p in [self._find("Spr_Prep_Kaf.xlsx")] if p],
            "spacialities":        [p for p in [self._find("Spr_Spec.xls")]     if p],
            "sp_sp_spec":          [p for p in [self._find("Spr_Sp_Spec.xlsx")] if p],
            "student_groups":      [p for p in [self._find("Spr_Grup.xls")] if p],
            "hours_cohort":        hours_files,
            "workloads":           [p for p in [self._find("распреднагрузкаВСЕ.xlsx")] if p],
        }

    # ------------------------------------------------------------------
    # IFileRepository interface
    # ------------------------------------------------------------------

    def get_by_id(self, file_id: int) -> Optional[ExcelFile]:  # type: ignore[override]
        return None

    def save(self, file: ExcelFile) -> None:  # type: ignore[override]
        pass

    def find_processed_by_title(self, title: str, exclude_id: int) -> List[ExcelFile]:  # type: ignore[override]
        return []

    def get_latest_processed_by_title(self, title: str) -> Optional[ExcelFile]:  # type: ignore[override]
        paths = self._mapping.get(title, [])
        if not paths:
            return None
        return _FakeExcelFile(title, paths[0], self._semester_id)  # type: ignore[return-value]

    def find_all_processed_by_title(self, title: str) -> List[ExcelFile]:  # type: ignore[override]
        return [
            _FakeExcelFile(title, p, self._semester_id)  # type: ignore[misc]
            for p in self._mapping.get(title, [])
        ]


# ---------------------------------------------------------------------------
# Harness
# ---------------------------------------------------------------------------


def _count(session, model) -> int:
    return session.query(model).count()


def run(data_dir: Path, db_url: str, target_number: int, target_start: int, target_end: int) -> None:
    logger.info("Data dir:  %s", data_dir)
    logger.info("Target:    semester %s, %s/%s", target_number, target_start, target_end)

    engine = create_engine(db_url, echo=False)
    logger.info("DB dialect: %s", engine.dialect.name)
    SessionLocal = sessionmaker(bind=engine)

    # Build schema from ORM models (only needed for SQLite; on Postgres run migrations separately)
    if "sqlite" in db_url:
        from src.infrastructure.db.university_models import Base as UniBase
        UniBase.metadata.create_all(engine)
        logger.info("SQLite schema created.")

    with SessionLocal() as session:
        # Pre-insert target semester so sync can find it.
        target = session.query(SemesterModel).filter_by(
            number=target_number, start_year=target_start, end_year=target_end
        ).first()
        if target is None:
            target = SemesterModel(number=target_number, start_year=target_start, end_year=target_end)
            session.add(target)
            session.flush()
        semester_id = target.id
        logger.info("Target semester id: %s", semester_id)

        repo = FakeRepo(data_dir, semester_id=semester_id)
        storage = FakeStorage()
        svc = UniversityDataSyncService(session=session, file_repo=repo, storage=storage)

        logger.info("Starting sync …")
        result = svc.sync_from_latest_files(target_semester_id=semester_id)
        session.commit()
        logger.info("Sync result: %s", result)

        # ------------------------------------------------------------------
        # Assertions
        # ------------------------------------------------------------------
        failures: list[str] = []

        def assert_nonzero(model, label: str):
            n = _count(session, model)
            status = "OK" if n > 0 else "FAIL"
            logger.info("  %-40s %6d  [%s]", label, n, status)
            if n == 0:
                failures.append(f"{label} = 0")

        logger.info("\n=== Row counts ===")
        assert_nonzero(SpecialityModel,            "specialities")
        assert_nonzero(StudentGroupModel,          "student_groups")
        assert_nonzero(SemesterModel,              "semesters")
        assert_nonzero(StudentGroupSemesterModel,  "student_group_semesters")
        assert_nonzero(SubjectModel,               "subjects")
        assert_nonzero(RoomModel,                  "rooms")
        assert_nonzero(RoomAviabilityModel,        "room_avialabilities")
        assert_nonzero(TeacherModel,               "teachers")
        assert_nonzero(CurriculumStreamModel,      "curriculum_streams")
        assert_nonzero(StudyLoadRequirementModel,  "study_load_requirements")
        assert_nonzero(TeachingAssignmentModel,    "teaching_assignments")

        # Bug 1 regression: ensure at least one teacher has a non-default (non-Unknown) degree.
        default_degree = session.query(AcademicDegreeModel).filter_by(name="Unknown").first()
        if default_degree:
            real_degree_teachers = (
                session.query(TeacherModel)
                .filter(TeacherModel.academic_degree_id != default_degree.id)
                .count()
            )
            status = "OK" if real_degree_teachers > 0 else "FAIL"
            logger.info("  %-40s %6d  [%s]", "teachers with real degree (Bug-1)", real_degree_teachers, status)
            if real_degree_teachers == 0:
                failures.append("All teachers still have Unknown academic_degree (Bug 1 not fixed)")
        else:
            logger.info("  (no Unknown degree record — degree/title fix assumed applied)")

        # Bug 2 regression: curriculum_streams must span multiple courses for target semester.
        if _count(session, CurriculumStreamModel) > 0:
            courses = [
                row[0] for row in
                session.query(CurriculumStreamModel.course).distinct().all()
                if row[0] is not None
            ]
            logger.info("  %-40s  %s  [%s]", "distinct courses in streams (Bug-2)",
                        sorted(courses), "OK" if len(courses) > 1 else "WARN(only 1)")
            if len(courses) <= 1:
                failures.append(
                    f"curriculum_streams only contain course(s) {courses} — "
                    "expected multiple cohorts from accumulating hours files (Bug 2)"
                )

        if failures:
            logger.error("\n=== VERIFICATION FAILED ===")
            for f in failures:
                logger.error("  • %s", f)
            sys.exit(1)
        else:
            logger.info("\n=== VERIFICATION PASSED ===")


if __name__ == "__main__":
    _data_dir_env = os.environ.get(
        "VERIFY_DATA_DIR",
        str(Path(__file__).resolve().parent.parent.parent.parent / "Данные_для_расписания — копия"),
    )
    _db_url = os.environ.get("VERIFY_DB_URL", "sqlite:///:memory:")
    _sem_number = int(os.environ.get("VERIFY_SEM_NUMBER", "1"))
    _sem_start  = int(os.environ.get("VERIFY_SEM_START",  "2025"))
    _sem_end    = int(os.environ.get("VERIFY_SEM_END",    "2026"))

    run(
        data_dir=Path(_data_dir_env),
        db_url=_db_url,
        target_number=_sem_number,
        target_start=_sem_start,
        target_end=_sem_end,
    )
