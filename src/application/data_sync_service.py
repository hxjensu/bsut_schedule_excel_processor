import io
import hashlib
import json
import re
import warnings
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
import math
from typing import Any, Dict, Optional, Sequence, Tuple

# openpyxl emits this warning for .xls files with unparseable header/footer metadata.
# The warning is cosmetic — data is read correctly.
warnings.filterwarnings(
    "ignore",
    message="Cannot parse header or footer",
    category=UserWarning,
)

import pandas as pd
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError, DataError, ResourceClosedError
from sqlalchemy.orm import Session

import logging

logger = logging.getLogger(__name__)

# Match the scheduling API default; imported lab requirements explicitly split.
LAB_SPLIT_THRESHOLD = 18

# xlrd logs OLE2 structure inconsistencies at WARNING for some legacy .xls files.
# These are cosmetic internal format quirks that do not affect data extraction.
logging.getLogger("xlrd").setLevel(logging.ERROR)

from src.infrastructure.excel_handlers.base import normalize_header
from src.infrastructure.db.models import (ImportedLoadStateModel, ImportedRoomAvailabilityStateModel, ImportedReferenceFieldStateModel, LegacyEntityMappingModel,
    LegacyStudentGroupModel, PendingAssignmentModel, PendingRoomEquipmentModel)
from src.infrastructure.source_archive import _json_cell
from src.infrastructure.storage import guard_decompressed_size
from src.domain.models import ExcelFile
from src.domain.ports import IDataSyncService, IFileRepository, IStorageService
from src.infrastructure.db.university_models import (
    AcademicDegreeModel,
    AcademicTitleModel,
    ActivityTypeModel,
    AviabilityTypeModel,
    BuildingModel,
    BuildingTypeModel,
    CurriculumStreamModel,
    FacultyModel,
    KafedraModel,
    PostModel,
    RoomAviabilityModel,
    RoomModel,
    RoomTypeModel,
    SemesterModel,
    SpecialityModel,
    StudentGroupModel,
    StudentGroupSemesterModel,
    StudyLoadRequirementModel,
    SubjectModel,
    TeacherModel,
    TeacherOnKafedraModel,
    TeachingAssignmentModel,
)

AUDITORY_AVIABILITY_COLUMNS: Dict[str, str] = {
    "AudCntPlaceTable": "Table places",
    "AudCntPlaceDop": "Additional places",
    "AudCountWindow": "Windows",
    "AudCountDesk": "Desks",
    "AudCountChair": "Chairs",
    "AudCountLamp": "Lamps",
    "AudVoltage": "Voltage",
    "AudGroundLoop": "Ground loop",
    "AudVentilation": "Ventilation",
    "AudSignalingFire": "Fire signaling",
    "AudSignalingSecurity": "Security signaling",
    "AudEquipment": "Equipment",
    "AudPower": "Power",
}

# Maps internal activity kind → column names in the hours files (ChLect, ChLab, ChPract).
# These are the CURRICULUM PLAN hours, sourced from ____ВСЕ ЧАСы_NN_NN.xls.
HOURS_ACTIVITY_COLUMNS: Dict[str, Tuple[str, ...]] = {
    "LECT": ("ChLect",),
    "LAB": ("ChLab",),
    "PRACT": ("ChPract",),
}

# Human-readable Cyrillic name fragments used to match activity_types by name.
ACTIVITY_NAME_KEYWORDS: Dict[str, Tuple[str, ...]] = {
    "LECT": ("лек",),
    "LAB": ("лаб",),
    "PRACT": ("прак", "пр"),
}

# Canonical names created when the activity_types table has no matching entry.
ACTIVITY_CANONICAL_NAMES: Dict[str, Tuple[str, str]] = {
    "LECT": ("Лекция", "лек"),
    "LAB": ("Лабораторная работа", "лаб"),
    "PRACT": ("Практическое занятие", "пр"),
}

# Retained for use by _sync_activity_types (reference-data sync).
WORKLOAD_ACTIVITY_ALIASES_BY_ZAN_CODE: Dict[str, str] = {
    "1": "LECT",
    "2": "PRACT",
    "3": "LAB",
    "4": "KPR",
}
WORKLOAD_ACTIVITY_ALIASES_BY_SHORT_NAME: Dict[str, str] = {
    "LECT": "LECT",
    "LAB": "LAB",
    "PRACT": "PRACT",
    "KPR": "KPR",
    "ЛЕК": "LECT",
    "ПР": "PRACT",
    "ЛАБ": "LAB",
    "ПКП": "KPR",
}

# Structure codes whose data is spread across multiple uploaded files.
# Files for these structures are NOT invalidated on re-upload; instead, rows from
# ALL processed files are merged (with deduplication) when building the sync dataset.
ACCUMULATING_STRUCTURES: frozenset = frozenset({"hours", "hours_cohort", "sp_sp_spec", "workloads"})

# Columns used to deduplicate rows when merging accumulating structures.
# The first (newest-file) occurrence wins for any duplicate key.
_ACCUMULATING_DEDUP_KEYS: Dict[str, Tuple[str, ...]] = {
    "hours":        ("GodBeg", "SpCode", "Semestr", "DisCode", "KafCode", "DisNum", "VidObCode", "CountWeek"),
    "hours_cohort": ("GodBeg", "SpCode", "Semestr", "DisCode", "KafCode", "DisNum", "VidObCode", "CountWeek"),
    "sp_sp_spec":   ("SpCode", "SpecCode", "UchGod"),
}

# Case-preserving translation table for Cyrillic homoglyphs in Excel column names.
# Applied in _read_rows so that row.get("GodBeg") works even when the cell contains
# "GodBеg" (Cyrillic е U+0435 typed on a Russian keyboard instead of Latin e U+0065).
_CYR_TO_LAT_COLUMNS: dict[int, int] = str.maketrans({
    'а': 'a', 'А': 'A',
    'е': 'e', 'Е': 'E',
    'о': 'o', 'О': 'O',
    'р': 'p', 'Р': 'P',
    'с': 'c', 'С': 'C',
    'х': 'x', 'Х': 'X',
    'і': 'i', 'І': 'I',
    'к': 'k', 'К': 'K',
})


def _canonical_source_columns() -> Dict[str, str]:
    path = Path(__file__).resolve().parents[1] / "infrastructure" / "excel_handlers" / "structures.json"
    with path.open(encoding="utf-8-sig") as source:
        definitions = json.load(source)
    columns = [column for payload in definitions.values() for column in payload.get("columns", [])]
    columns += ["CntSemPlan", "SpSrokOb", "DisNum", "VidObCode", "ObroundCode", "ObroundCount", "sdiscode", "skode", "SpNameS", "SpNameL"]
    return {normalize_header(column): column for column in columns}


_CANONICAL_SOURCE_COLUMNS = _canonical_source_columns()


@dataclass
class SyncContext:
    activity_by_code: Dict[str, int]
    activity_by_short: Dict[str, int]
    room_type_by_code: Dict[str, int]
    building_type_by_code: Dict[str, int]
    building_by_code: Dict[str, int]
    aviability_by_oborud_code: Dict[str, int]
    aviability_by_name: Dict[str, int]
    aviability_name_by_id: Dict[int, str]
    faculty_by_code: Dict[str, int]
    kafedra_by_code: Dict[str, int]
    subject_by_code: Dict[str, int]
    post_by_code: Dict[str, int]
    degree_by_code: Dict[str, int]
    title_by_code: Dict[str, int]
    teacher_by_prep_code: Dict[str, int]
    teacher_on_kafedra_by_key: Dict[Tuple[int, int], int]
    # Legacy field retained for backward compat; new load sync uses group_by_speciality_and_year.
    student_group_by_name: Dict[str, StudentGroupModel]
    # SpecCode (from Spr_Spec) → speciality DB id.
    speciality_by_spec_code: Dict[str, int]
    # SpecNameS (short name, e.g. "ГИ") → speciality DB id — for skod resolution.
    speciality_id_by_name: Dict[str, int]
    ambiguous_speciality_names: set[str]
    # speciality DB id → years of study (from specialities.duration_of_study / SpSrokOb).
    speciality_duration_by_id: Dict[int, int]
    # Known legacy codes awaiting their authoritative Spr_Spec name.
    placeholder_speciality_codes: set[str]
    # Cohorts with multiple distinct legacy groups cannot be mapped to an
    # individual timetable group without an authoritative group-number bridge.
    ambiguous_cohorts: set[Tuple[int, int]]
    # SpCode (from Spr_Sp_Spec) → (speciality_id, admission_year_int).
    spcode_bridge: Dict[Tuple[str, int], list[int]]
    # (speciality_id, admission_year_int) → CntSemPlan (total semesters to provision).
    cnt_sem_plan_by_cohort: Dict[Tuple[int, int], int]
    # (speciality_id, admission_year_int) → StudentGroupModel.
    group_by_speciality_and_year: Dict[Tuple[int, int], StudentGroupModel]


class UniversityDataSyncService(IDataSyncService):
    STRUCTURES = (
        "obrounds",
        "discipline_types",
        "auditory_type",
        "housing_types",
        "housing",
        "auditory_obround_count",
        "auditories",
        "faculties",
        "kafedras",
        "discipline",
        "post",
        "uch_stepen",
        "uch_zvanie",
        # teachers: Spr_Prep (FIO + UchStepCode/UchZvanCode/Sovm) — must precede junction.
        "teachers",
        # teacher_on_kafedras: Spr_Prep_Kaf junction file — links PrepCode to KafCode.
        "teacher_on_kafedras",
        "spacialities",
        # sp_sp_spec bridges SpCode → (SpecCode, UchGod, CntSemPlan) — before student_groups.
        "sp_sp_spec",
        # student_groups (Spr_Grup) retained for backward compat but no longer used for load.
        "student_groups",
        # hours_cohort: year-specific ____ВСЕ ЧАСы_NN_NN.xls files (FacCode + CountWeek required).
        "hours_cohort",
        # hours: generic curriculum-hours files without FacCode/CountWeek.
        "hours",
        # workloads: распреднагрузкаВСЕ.xlsx — teacher assignment to pre-built load.
        "workloads",
    )
    DEFAULT_FLOOR_HEIGHT_M = 4.0
    VERTICAL_VERTEX_SNAP_TOLERANCE_M = 1.0
    DEFAULT_VERTICAL_EDGE_TYPE = "vertical_transition"

    def __init__(self, *, session: Session, file_repo: IFileRepository, storage: IStorageService) -> None:
        self.session = session
        self.file_repo = file_repo
        self.storage = storage

    def _add_z_to_geometry(self, geom_obj: dict, z_value: float) -> dict:
        """Рекурсивно добавляет Z-координату к GeoJSON-геометрии, если её нет."""
        def add_z_recursive(coords):
            if isinstance(coords, (int, float)):
                return coords
            if isinstance(coords, list) and coords and isinstance(coords[0], (int, float)):
                if len(coords) >= 3:
                    return coords  # Z уже есть
                return [coords[0], coords[1], z_value]
            return [add_z_recursive(sub) for sub in coords]

        new_geom = dict(geom_obj)
        new_geom["coordinates"] = add_z_recursive(geom_obj.get("coordinates"))
        return new_geom

    def sync_from_latest_files(self, target_semester_id: Optional[int] = None) -> Dict[str, Any]:
        self._unavailable_sources: list[Dict[str, Any]] = []
        self._missing_department_faculties = 0
        self._reference_conflicts: Dict[str, int] = defaultdict(int)
        self._reference_conflict_examples: list[Dict[str, Any]] = []
        # A reference file may arrive after a load file. Revisit every semester
        # explicitly attached to a surviving hours/distribution upload, so
        # processing order does not permanently strand unresolved rows.
        semester_ids = {target_semester_id} if target_semester_id is not None else set()
        for structure in ("hours", "hours_cohort", "workloads"):
            for entity in self.file_repo.find_all_processed_by_title(structure):
                if entity.semester_id is not None:
                    semester_ids.add(entity.semester_id)
        first_semester = target_semester_id if target_semester_id is not None else next(iter(sorted(semester_ids)), None)
        datasets = self._load_latest_datasets(target_semester_id=first_semester)
        if not datasets:
            if self._unavailable_sources:
                return {"synced": False, "reason": "unavailable_sources", "quality": "needs_review",
                        "diagnostics": {"unavailable_sources": self._unavailable_sources}}
            return {"synced": False, "reason": "no_processed_files"}

        self._sync_identity_sequences()
        context = self._sync_reference_data(datasets)
        room_diagnostics = self._sync_rooms_and_aviability(datasets, context)
        teacher_diagnostics = self._sync_teachers(datasets, context)
        teacher_department_diagnostics = self._sync_teacher_on_kafedras(datasets, context)
        speciality_diagnostics = self._sync_specialities(datasets, context)
        plan_diagnostics = self._build_spcode_bridge(datasets, context)
        group_diagnostics = self._sync_student_groups(datasets, context)

        synced_semesters = []
        semester_diagnostics = {}
        unknown_semesters = []
        for semester_id in sorted(semester_ids):
            target = self._resolve_target_semester(semester_id)
            if target is None:
                logger.warning("semester_id %s not found in semesters table — skipping load sync.", semester_id)
                unknown_semesters.append(semester_id)
                continue
            scoped = dict(datasets)
            if semester_id != first_semester:
                workload_rows = self._load_workloads_for_semester(semester_id)
                if workload_rows:
                    scoped["workloads"] = workload_rows
                else:
                    scoped.pop("workloads", None)
            report = {}
            load_sources = {"hours", "hours_cohort", "sp_sp_spec", "spacialities", "student_groups",
                            "discipline", "discipline_types", "kafedras", "faculties"}
            missing_load_sources = [item for item in self._unavailable_sources if item["structure"] in load_sources]
            if missing_load_sources:
                report["hours"] = {"reason": "unavailable_sources"}
            elif scoped.get("hours") or scoped.get("hours_cohort"):
                report["hours"] = self._sync_load_from_hours(scoped, context, target)
            else:
                logger.warning("No hours data available; preserving existing semester load.")
                report["hours"] = {"reason": "no_hours_file"}
            if report["hours"].get("reason") == "unavailable_sources":
                report["assignments"] = {"reason": "unavailable_load_sources"}
            elif report["hours"].get("reason") in {"conflicting_hours_rows", "invalid_hours_rows"}:
                report["assignments"] = {"reason": "hours_conflict" if report["hours"]["reason"] == "conflicting_hours_rows" else "invalid_hours"}
            elif any(item["structure"] in {"teachers", "teacher_on_kafedras"}
                     or (item["structure"] == "workloads" and item.get("semester_id") == semester_id)
                     for item in self._unavailable_sources):
                report["assignments"] = {"reason": "unavailable_assignment_sources"}
            elif scoped.get("workloads"):
                report["assignments"] = self._assign_teachers_from_distribution(scoped, context, target)
            else:
                report["assignments"] = {"reason": "no_distribution_for_semester"}
            semester_diagnostics[str(semester_id)] = report
            synced_semesters.append(semester_id)
        if not semester_ids and (datasets.get("hours") or datasets.get("hours_cohort") or datasets.get("workloads")):
            logger.warning("Hours/distribution files have no associated semester_id; load sync skipped.")

        diagnostics = {"room_equipment": room_diagnostics, "plans": plan_diagnostics,
                       "specialities": speciality_diagnostics,
                       "departments": {"missing_faculty_rows": self._missing_department_faculties},
                       "teachers": teacher_diagnostics, "groups": group_diagnostics,
                       "teacher_departments": teacher_department_diagnostics,
                       "reference_conflicts": dict(self._reference_conflicts),
                       "reference_conflict_examples": self._reference_conflict_examples,
                       "semesters": semester_diagnostics,
                       "missing_semester": not semester_ids and bool(datasets.get("hours") or datasets.get("hours_cohort") or datasets.get("workloads")),
                       "unknown_semesters": unknown_semesters,
                       "unavailable_sources": self._unavailable_sources}
        return {"synced": True, "datasets": {key: len(value) for key, value in datasets.items()},
                "semesters": synced_semesters, "diagnostics": diagnostics,
                "quality": "needs_review" if self._has_sync_issues(diagnostics) else "no_reported_issues"}

    @staticmethod
    def _has_sync_issues(diagnostics: Dict[str, Any]) -> bool:
        if diagnostics.get("unavailable_sources") or diagnostics.get("missing_semester") or diagnostics.get("unknown_semesters") or diagnostics.get("reference_conflicts"):
            return True
        rooms = diagnostics.get("room_equipment") or {}
        plans = diagnostics.get("plans") or {}
        teachers = diagnostics.get("teachers") or {}
        specialities = diagnostics.get("specialities") or {}
        departments = diagnostics.get("departments") or {}
        groups = diagnostics.get("groups") or {}
        teacher_departments = diagnostics.get("teacher_departments") or {}
        if isinstance(rooms, dict) and any(rooms.get(key, 0) for key in ("missing_rooms", "missing_equipment_types", "invalid_values", "missing_buildings", "missing_room_types", "manual_conflicts", "conflicting_equipment_rows", "unrepresentable_room_attributes")):
            return True
        if isinstance(plans, dict) and (plans.get("missing_speciality_rows") or plans.get("placeholder_speciality_codes")):
            return True
        if isinstance(specialities, dict) and (specialities.get("missing_faculty_rows") or specialities.get("invalid_rows") or specialities.get("ambiguous_names")):
            return True
        if isinstance(departments, dict) and departments.get("missing_faculty_rows"):
            return True
        if isinstance(teachers, dict) and (any((teachers.get("conflicting_teacher_codes_by_field") or {}).values()) or teachers.get("ambiguous_existing_names")):
            return True
        if isinstance(teacher_departments, dict) and (teacher_departments.get("missing_departments") or teacher_departments.get("ambiguous_existing_names")):
            return True
        if isinstance(groups, dict) and (groups.get("ambiguous_cohorts") or groups.get("unresolved_legacy_group_ids")):
            return True
        for report in (diagnostics.get("semesters") or {}).values():
            hours = report.get("hours") or {}
            assignments = report.get("assignments") or {}
            if any(hours.get(key, 0) for key in ("missing_plan_link", "missing_subject", "missing_department", "ambiguous_group", "ambiguous_plan_rows", "conflicting_plan_rows", "invalid_hours_rows", "manual_conflicts", "invalid_keys")):
                return True
            if assignments.get("skipped") or assignments.get("no_supported_activity") or assignments.get("additional_existing_assignments"):
                return True
        return False

    def _load_workloads_for_semester(self, semester_id: Optional[int]) -> list[Dict[str, Any]]:
        files = self.file_repo.find_all_processed_by_title("workloads")
        file_entity = next((f for f in files if f.semester_id == semester_id), None)
        if file_entity is None:
            return []
        try:
            return self._read_rows(file_entity)
        except Exception as exc:
            self._record_unavailable_source(file_entity, exc)
            return []

    def _load_latest_datasets(self, target_semester_id: Optional[int] = None) -> Dict[str, list[Dict[str, Any]]]:
        datasets: Dict[str, list[Dict[str, Any]]] = {}
        for structure in self.STRUCTURES:
            if structure == "workloads":
                # A distribution is a snapshot for one semester, never a global snapshot.
                rows = self._load_workloads_for_semester(target_semester_id)
            elif structure in ACCUMULATING_STRUCTURES:
                rows = self._load_accumulating_structure(structure)
            else:
                file_entity = self.file_repo.get_latest_processed_by_title(structure)
                if file_entity is None:
                    continue
                try:
                    rows = self._read_rows(file_entity)
                except Exception as exc:
                    self._record_unavailable_source(file_entity, exc)
                    continue
            if rows:
                datasets[structure] = rows
        plan_rows = self._load_plan_details() if "sp_sp_spec" in self.STRUCTURES else []
        if plan_rows:
            datasets["sp_plans"] = plan_rows
        return datasets

    def _load_plan_details(self) -> list[Dict[str, Any]]:
        """Read the optional Spr_Sp sheet that describes a plan's faculty."""
        rows: list[Dict[str, Any]] = []
        seen: set[str] = set()
        for entity in self.file_repo.find_all_processed_by_title("sp_sp_spec"):
            try:
                content = self._download_or_restore_source(entity)
                with pd.ExcelFile(io.BytesIO(content)) as workbook:
                    name = next((n for n in workbook.sheet_names if str(n).strip().casefold() == "spr_sp"), None)
                    if name is None:
                        continue
                    frame = workbook.parse(name, dtype=object)
                    frame.columns = [_CANONICAL_SOURCE_COLUMNS.get(normalize_header(col), str(col).strip()) for col in frame.columns]
                    if len(frame.columns) != len(set(frame.columns)):
                        raise ValueError("Plan detail sheet contains duplicate normalized columns")
                    for raw in frame.to_dict(orient="records"):
                        row = {str(k): self._normalize_cell(v) for k, v in raw.items()}
                        code = self._code(row.get("SpCode"))
                        if code and code not in seen:
                            seen.add(code)
                            rows.append(row)
            except Exception as exc:
                self._record_unavailable_source(entity, exc)
        return rows

    def _load_accumulating_structure(self, structure: str) -> list[Dict[str, Any]]:
        """Read and merge rows from ALL processed files for an accumulating structure.

        Files are queried newest-first; deduplication uses per-structure key columns
        from _ACCUMULATING_DEDUP_KEYS so that overlapping uploads (e.g. two Spr_Sp_Spec
        files or multiple ____ВСЕ ЧАСы cohort files) do not produce duplicate rows.
        The first (newest) occurrence wins for any duplicate key.
        """
        all_entities = self.file_repo.find_all_processed_by_title(structure)
        if not all_entities:
            return []

        key_columns = _ACCUMULATING_DEDUP_KEYS.get(structure)

        seen: set[tuple] = set()
        result: list[Dict[str, Any]] = []
        for entity in all_entities:
            try:
                source_rows = self._read_rows(entity)
            except Exception as exc:
                self._record_unavailable_source(entity, exc)
                continue
            conflicting_keys: set[tuple] = set()
            if structure in ("hours", "hours_cohort"):
                plan_keys = ("GodBeg", "SpCode", "Semestr", "DisCode", "KafCode", "DisNum")
                signatures: Dict[tuple, tuple] = {}
                for source_row in source_rows:
                    plan_key = tuple(self._code(source_row.get(col)) for col in plan_keys)
                    signature = tuple(self._code(source_row.get(col)) for col in ("ChLect", "ChLab", "ChPract"))
                    if plan_key in signatures and signatures[plan_key] != signature:
                        conflicting_keys.add(plan_key)
                    else:
                        signatures[plan_key] = signature
            for row in source_rows:
                if key_columns is not None:
                    key = tuple(self._code(row.get(col)) for col in key_columns)
                else:
                    key = tuple(sorted((k, self._code(v)) for k, v in row.items()))
                if key in seen:
                    continue
                seen.add(key)
                if structure in ("hours", "hours_cohort"):
                    # Preserve upload order across the two recognized hours
                    # formats, not just within each individual format.
                    row = dict(row)
                    row["__excel_processor_source_order__"] = (
                        str(getattr(entity, "created_at", "") or ""),
                        int(getattr(entity, "id", 0) or 0),
                    )
                    row["__excel_processor_hours_conflict__"] = (
                        tuple(self._code(row.get(col)) for col in plan_keys) in conflicting_keys
                    )
                result.append(row)

        logger.info(
            "Accumulated %s unique rows from %s file(s) for structure '%s'.",
            len(result), len(all_entities), structure,
        )
        return result

    def _sync_identity_sequences(self) -> None:
        bind = self.session.get_bind()
        if bind is None or bind.dialect.name != "postgresql":
            return

        tables_with_explicit_ids = (
            ActivityTypeModel,
            RoomTypeModel,
            BuildingTypeModel,
            BuildingModel,
            AviabilityTypeModel,
            RoomModel,
            FacultyModel,
            KafedraModel,
            SubjectModel,
            PostModel,
            AcademicTitleModel,
            AcademicDegreeModel,
            SpecialityModel,
        )
        for model in tables_with_explicit_ids:
            self._sync_model_sequence(model)

    def _sync_model_sequence(self, model: Any) -> None:
        bind = self.session.get_bind()
        if bind is None or bind.dialect.name != "postgresql":
            return

        table = model.__table__
        primary_keys = list(table.primary_key.columns)
        if not primary_keys:
            return

        pk_column = primary_keys[0].name
        table_name = table.name

        sequence_name = self.session.execute(
            text(
                """
                SELECT pg_get_serial_sequence(:table_name, :column_name) AS sequence_name
                """
            ),
            {"table_name": table_name, "column_name": pk_column},
        ).scalar()
        if not sequence_name:
            return

        max_id = self.session.execute(
            select(func.coalesce(func.max(table.c[pk_column]), 0))
        ).scalar()
        max_id_value = int(max_id or 0)

        if max_id_value <= 0:
            return

        # Never set a sequence backwards: another service may have already
        # reserved IDs that have not been committed yet. Advancing with nextval
        # is atomic with concurrent nextval calls and only moves forwards.
        current = int(self.session.execute(
            text("SELECT nextval(CAST(:sequence_name AS regclass))"),
            {"sequence_name": sequence_name},
        ).scalar())
        steps = max_id_value - current
        if steps > 1_000_000:
            raise ValueError(f"Sequence for {table_name} is over 1000000 values behind its table")
        if steps > 0:
            self.session.execute(
                text("SELECT max(nextval(CAST(:sequence_name AS regclass))) FROM generate_series(1, :steps)"),
                {"sequence_name": sequence_name, "steps": steps},
            ).scalar()

    def _record_unavailable_source(self, file_entity: ExcelFile, exc: Exception) -> None:
        entry = {"file_id": file_entity.id, "structure": file_entity.title, "error_type": type(exc).__name__,
                 "semester_id": getattr(file_entity, "semester_id", None)}
        if not hasattr(self, "_unavailable_sources"):
            self._unavailable_sources = []
        if entry not in self._unavailable_sources:
            self._unavailable_sources.append(entry)
        logger.warning("Source file %s (%s) is unavailable: %s", file_entity.id, file_entity.title, type(exc).__name__)

    def _download_or_restore_source(self, file_entity: ExcelFile) -> bytes:
        try:
            return self.storage.download_file(file_entity.storage_id)
        except Exception:
            # The object may have been removed after the exact-byte archive was
            # created. Reuse that snapshot without replacing the storage object.
            archived = self.session.execute(text("""
                SELECT a.content_sha256, b.content FROM excel_processor_source_workbooks a
                JOIN excel_processor_source_blobs b ON b.content_sha256 = a.content_sha256
                WHERE a.file_id = :file_id
            """), {"file_id": file_entity.id}).first()
            if archived is None:
                raise
            content = bytes(archived.content)
            if hashlib.sha256(content).hexdigest() != archived.content_sha256:
                raise ValueError(f"Archived source checksum mismatch for file {file_entity.id}")
            guard_decompressed_size(content)
            logger.info("Using archived bytes for source file %s.", file_entity.id)
            return content

    def _read_rows(self, file_entity: ExcelFile) -> list[Dict[str, Any]]:
        content = self._download_or_restore_source(file_entity)
        df = self._read_best_sheet(content, structure_title=file_entity.title)
        columns = [_CANONICAL_SOURCE_COLUMNS.get(normalize_header(col), str(col).strip().translate(_CYR_TO_LAT_COLUMNS))
                   for col in df.columns]
        if len(columns) != len(set(columns)):
            raise ValueError("Excel contains columns that become duplicates after normalization")
        df.columns = columns

        rows: list[Dict[str, Any]] = []
        for excel_row_number, row in enumerate(df.to_dict(orient="records"), start=2):
            cleaned = {str(k).strip(): self._normalize_cell(v) for k, v in row.items() if str(k).strip()}
            if any(value not in (None, "") for value in cleaned.values()):
                cleaned["__excel_processor_row_number__"] = excel_row_number
                rows.append(cleaned)
        return rows

    @staticmethod
    def _read_best_sheet(content: bytes, *, structure_title: str) -> "pd.DataFrame":
        """Return the DataFrame for the sheet that best matches the structure.

        For single-sheet files this is always sheet 0. For multi-sheet files
        (e.g. Spr_Sp_Spec.xlsx has sheets Spr_Sp_Spec + Spr_Sp) we pick the
        sheet whose title matches the structure code, falling back to sheet 0.
        """
        xl = pd.ExcelFile(io.BytesIO(content))
        sheet_names = xl.sheet_names

        if len(sheet_names) == 1:
            return xl.parse(sheet_names[0], dtype=object)

        # Prefer a sheet whose name contains the structure title (case-insensitive).
        title_lower = structure_title.lower()
        for name in sheet_names:
            if title_lower in str(name).lower() or str(name).lower() in title_lower:
                return xl.parse(name, dtype=object)

        # Default: first sheet.
        return xl.parse(sheet_names[0], dtype=object)

    def _sync_reference_data(self, datasets: Dict[str, list[Dict[str, Any]]]) -> SyncContext:
        activity_by_code, activity_by_short = self._sync_activity_types(datasets.get("discipline_types", []))
        room_type_by_code = self._sync_room_types(datasets.get("auditory_type", []), activity_by_code)

        building_type_by_code = self._sync_building_types(datasets.get("housing_types", []))
        building_by_code = self._sync_buildings(datasets.get("housing", []), building_type_by_code)

        aviability_by_oborud_code, aviability_by_name, aviability_name_by_id = self._sync_aviability_types(
            datasets.get("obrounds", [])
        )

        faculty_by_code = self._sync_faculties(datasets.get("faculties", []))
        kafedra_by_code = self._sync_kafedras(datasets.get("kafedras", []), faculty_by_code)
        subject_by_code = self._sync_subjects(datasets.get("discipline", []))
        post_by_code = self._sync_posts(datasets.get("post", []))
        degree_by_code = self._sync_academic_degrees(datasets.get("uch_stepen", []))
        title_by_code = self._sync_academic_titles(datasets.get("uch_zvanie", []))

        self.session.flush()
        return SyncContext(
            activity_by_code=activity_by_code,
            activity_by_short=activity_by_short,
            room_type_by_code=room_type_by_code,
            building_type_by_code=building_type_by_code,
            building_by_code=building_by_code,
            aviability_by_oborud_code=aviability_by_oborud_code,
            aviability_by_name=aviability_by_name,
            aviability_name_by_id=aviability_name_by_id,
            faculty_by_code=faculty_by_code,
            kafedra_by_code=kafedra_by_code,
            subject_by_code=subject_by_code,
            post_by_code=post_by_code,
            degree_by_code=degree_by_code,
            title_by_code=title_by_code,
            teacher_by_prep_code={},
            teacher_on_kafedra_by_key={},
            student_group_by_name={},
            speciality_by_spec_code={},
            speciality_id_by_name={},
            ambiguous_speciality_names=set(),
            speciality_duration_by_id={},
            placeholder_speciality_codes=set(),
            ambiguous_cohorts=set(),
            spcode_bridge={},
            cnt_sem_plan_by_cohort={},
            group_by_speciality_and_year={},
        )

    def _get_or_create(self, model: Any, *, lookup: Dict[str, Any], values: Dict[str, Any]) -> Any:
        instance = self.session.query(model).filter_by(**lookup).first()
        if instance is None:
            created = model(**dict(values))
            try:
                self._flush_with_savepoint(created)
                return created
            except IntegrityError as exc:
                if not self._is_primary_key_violation(exc=exc, model=model):
                    raise
                self._sync_model_sequence(model)
                resolved = self.session.query(model).filter_by(**lookup).first()
                if resolved is not None:
                    return resolved
                retry = model(**dict(values))
                self._flush_with_savepoint(retry)
                return retry

        for key, value in values.items():
            if value is not None and getattr(instance, key, None) != value:
                setattr(instance, key, value)
        return instance

    def _legacy_entity_cache(self) -> Dict[Tuple[str, str], LegacyEntityMappingModel]:
        cache = getattr(self, "_legacy_mappings", None)
        if cache is None:
            cache = {(row.entity_type, row.external_code): row
                     for row in self.session.query(LegacyEntityMappingModel).all()}
            self._legacy_mappings = cache
            self._legacy_claimed = {(row.entity_type, row.entity_id): row.external_code for row in cache.values()}
        return cache

    def _apply_reference_fields(self, instance: Any, values: Dict[str, Any], *, created: bool) -> None:
        cache = getattr(self, "_reference_field_states", None)
        if cache is None:
            cache = {(s.entity_type, s.entity_id, s.field_name): s
                     for s in self.session.query(ImportedReferenceFieldStateModel).all()}
            self._reference_field_states = cache
        for field, value in values.items():
            if value is None:
                continue
            key = (instance.__tablename__, instance.id, field)
            state = cache.get(key)
            current = _json_cell(getattr(instance, field, None))
            incoming = _json_cell(value)
            if state is None:
                if not created and current != incoming:
                    self._record_reference_conflict(key)
                    continue
                state = ImportedReferenceFieldStateModel(entity_type=key[0], entity_id=key[1],
                                                          field_name=field, last_imported_value=incoming)
                self.session.add(state)
                cache[key] = state
            elif current != state.last_imported_value:
                self._record_reference_conflict(key)
                continue
            else:
                state.last_imported_value = incoming
            setattr(instance, field, value)

    def _record_reference_conflict(self, key: Tuple[str, int, str]) -> None:
        if not hasattr(self, "_reference_conflicts"):
            self._reference_conflicts = defaultdict(int)
        if not hasattr(self, "_reference_conflict_examples"):
            self._reference_conflict_examples = []
        self._reference_conflicts[f"{key[0]}.{key[2]}"] += 1
        example = {"entity_type": key[0], "entity_id": key[1], "field": key[2]}
        if len(self._reference_conflict_examples) < 20 and example not in self._reference_conflict_examples:
            self._reference_conflict_examples.append(example)

    def _legacy_get_or_create(self, model: Any, *, code: str, values: Dict[str, Any],
                              identity_fields: Tuple[str, ...], natural_fields: Tuple[str, ...] = ()) -> Any:
        """Resolve a source code without treating it as a trusted database ID.

        A numeric-ID row from an older import is adopted only when its stable
        identifying fields agree. A collision with an unrelated row is never
        overwritten. All later updates go through the persisted mapping.
        """
        cache = self._legacy_entity_cache()
        key = (model.__tablename__, code)
        mapping = cache.get(key)
        instance = self.session.get(model, mapping.entity_id) if mapping is not None else None
        if mapping is not None and instance is None:
            self._legacy_claimed.pop((key[0], mapping.entity_id), None)
        if instance is None and mapping is None:
            numeric_code = int(code) if re.fullmatch(r"[0-9]+", code) else None
            candidate = self.session.get(model, numeric_code) if numeric_code is not None and numeric_code > 0 else None
            if candidate is not None and identity_fields and all(
                self._text(getattr(candidate, field, None)).casefold() == self._text(values.get(field)).casefold()
                for field in identity_fields
            ):
                # Do not adopt a row already mapped to a different source code.
                claimed = self._legacy_claimed.get((key[0], candidate.id))
                if claimed is None or claimed == code:
                    instance = candidate
            if instance is None and natural_fields and all(values.get(field) is not None for field in natural_fields):
                matches = self.session.query(model).filter_by(**{field: values[field] for field in natural_fields}).limit(2).all()
                if len(matches) == 1:
                    candidate = matches[0]
                    claimed = self._legacy_claimed.get((key[0], candidate.id))
                    if claimed is None or claimed == code:
                        instance = candidate
        created = instance is None
        if created:
            instance = model(**dict(values))
            try:
                self._flush_with_savepoint(instance)
            except IntegrityError as exc:
                if not self._is_primary_key_violation(exc=exc, model=model):
                    raise
                self._sync_model_sequence(model)
                instance = model(**dict(values))
                self._flush_with_savepoint(instance)
        self._apply_reference_fields(instance, values, created=created)
        if mapping is None:
            mapping = LegacyEntityMappingModel(entity_type=key[0], external_code=key[1], entity_id=instance.id)
            self.session.add(mapping)
            cache[key] = mapping
        else:
            mapping.entity_id = instance.id
        self._legacy_claimed[(key[0], instance.id)] = code
        return instance

    def _get_or_create_with_id(self, model: Any, *, entity_id: int, values: Dict[str, Any]) -> Any:
        instance = self.session.get(model, entity_id)
        if instance is None:
            created = model(id=entity_id, **dict(values))
            self._flush_with_savepoint(created)
            # Explicit IDs do not advance sequences in Postgres.
            self._sync_model_sequence(model)
            return created

        # A default lookup does not authorize rewriting an existing row.
        return instance

    def _flush_with_savepoint(self, instance: Any) -> None:
        with self.session.begin_nested():
            self.session.add(instance)
            self.session.flush()

    @staticmethod
    def _is_primary_key_violation(*, exc: IntegrityError, model: Any) -> bool:
        orig = getattr(exc, "orig", None)
        diagnostic = getattr(orig, "diag", None)
        constraint_name = getattr(diagnostic, "constraint_name", None)
        expected_constraint = f"{model.__table__.name}_pkey"
        if constraint_name is not None:
            return constraint_name == expected_constraint

        message = str(orig or exc)
        return (
            "duplicate key value violates unique constraint" in message
            and expected_constraint in message
        )

    # Helpers for dynamic table/column inspection and generic inserts
    def _get_table_columns(self, table_name: str) -> set:
        try:
            rows = self.session.execute(
                text("""
                SELECT column_name FROM information_schema.columns WHERE table_name = :t
                """),
                {"t": table_name},
            ).fetchall()
            return set(r[0] for r in rows) if rows else set()
        except Exception:
            return set()

    def _get_primary_key_columns(self, table_name: str) -> list:
        try:
            rows = self.session.execute(
                text(
                    """
                    SELECT kcu.column_name
                    FROM information_schema.table_constraints tc
                    JOIN information_schema.key_column_usage kcu
                      ON tc.constraint_name = kcu.constraint_name AND tc.table_schema = kcu.table_schema
                    WHERE tc.constraint_type = 'PRIMARY KEY' AND tc.table_name = :t
                    """
                ),
                {"t": table_name},
            ).fetchall()
            return [r[0] for r in rows] if rows else []
        except Exception:
            return []

    def _insert_row(self, table_name: str, values: Dict[str, Any], srid: int = 3857) -> Optional[int]:
        """Insert a row into `table_name` using only columns that exist.

        Special handling:
        - pass geometry as `geom_json` in `values` and it will be converted via ST_GeomFromGeoJSON
        - pass `properties` as a JSON string and it will be cast to jsonb if column exists
        Returns inserted `id` when available, otherwise `None`.
        """
        cols = self._get_table_columns(table_name)
        if not cols:
            return None

        bind = self.session.get_bind()
        identifier = bind.dialect.identifier_preparer.quote
        quoted_table = identifier(table_name)

        insert_cols: list[str] = []
        insert_col_names: list[str] = []
        placeholders: list[str] = []
        params: Dict[str, Any] = {}

        geom_json_provided = None
        value_index = 0
        for key, val in values.items():
            if key == "geom_json":
                if "geom" not in cols:
                    continue
                # parse geom json to allow dimension handling
                try:
                    geom_json_provided = json.loads(val) if isinstance(val, (str, bytes, bytearray)) else val
                except Exception:
                    geom_json_provided = None
                insert_cols.append(identifier("geom"))
                insert_col_names.append("geom")
                # placeholder will be determined below after inspecting geom
                placeholders.append("{geom_expr}")
                params["geom_json"] = json.dumps(geom_json_provided) if geom_json_provided is not None else json.dumps(val)
            elif key == "properties":
                if "properties" not in cols:
                    continue
                insert_cols.append(identifier("properties"))
                insert_col_names.append("properties")
                placeholders.append("CAST(:v{} AS jsonb)".format(value_index))
                params[f"v{value_index}"] = val
                value_index += 1
            else:
                if key not in cols:
                    continue
                insert_cols.append(identifier(key))
                insert_col_names.append(key)
                placeholders.append(":v{}".format(value_index))
                params[f"v{value_index}"] = val
                value_index += 1

        if not insert_cols:
            return None

        # prepare SQL and handle possible Z-dimension mismatches
        try_variants = []

        # Build base SQL with placeholder token for geom expression
        insert_columns_str = ", ".join(insert_cols)
        placeholders_str = ", ".join(placeholders)
        base_sql_no_return = f"INSERT INTO {quoted_table} ({insert_columns_str}) VALUES ({placeholders_str})"

        # Build ON CONFLICT clause when table has a primary key (useful for tables like map_room_graph_links)
        pk_cols = self._get_primary_key_columns(table_name)
        on_conflict_clause = ""
        if pk_cols:
            # update non-pk columns on conflict, or DO NOTHING if nothing to update
            update_cols = [identifier(c) for c in insert_col_names if c not in pk_cols]
            if update_cols:
                assigns = ", ".join(f"{c} = EXCLUDED.{c}" for c in update_cols)
                on_conflict_clause = f" ON CONFLICT ({', '.join(identifier(c) for c in pk_cols)}) DO UPDATE SET {assigns}"
            else:
                on_conflict_clause = f" ON CONFLICT ({', '.join(identifier(c) for c in pk_cols)}) DO NOTHING"

        # Only request RETURNING id when table actually has an 'id' column
        if "id" in cols:
            base_sql = base_sql_no_return + on_conflict_clause + " RETURNING id"
        else:
            base_sql = base_sql_no_return + on_conflict_clause

        def geom_has_z(geom_obj: dict) -> bool:
            try:
                gtype = (geom_obj.get("type") or "").lower()
                coords = geom_obj.get("coordinates")
                if not coords:
                    return False
                # recursive check for coordinate tuples
                def check_coords(c):
                    if isinstance(c, (int, float)):
                        return False
                    if isinstance(c, list) and c and isinstance(c[0], (int, float)):
                        return len(c) >= 3
                    for sub in c:
                        if check_coords(sub):
                            return True
                    return False

                return check_coords(coords)
            except Exception:
                return False

        def add_z_coords(geom_obj: dict, z_value: float = 0.0) -> dict:
            def add_z(c):
                if isinstance(c, (int, float)):
                    return c
                if isinstance(c, list) and c and isinstance(c[0], (int, float)):
                    if len(c) >= 3:
                        return c
                    return [c[0], c[1], z_value]
                return [add_z(sub) for sub in c]
            try:
                new = dict(geom_obj)
                new_coords = add_z(geom_obj.get("coordinates"))
                new["coordinates"] = new_coords
                return new
            except Exception:
                return geom_obj

        # Determine geom expression and try order
        if "{geom_expr}" in base_sql:
            # default attempt: use as-is (no force) - let PostGIS accept or reject
            geom_expr_default = f"ST_SetSRID(ST_GeomFromGeoJSON(:geom_json), {srid})"
            geom_expr_force3 = f"ST_SetSRID(ST_Force3D(ST_GeomFromGeoJSON(:geom_json)), {srid})"
            geom_expr_force2 = f"ST_SetSRID(ST_Force2D(ST_GeomFromGeoJSON(:geom_json)), {srid})"

            # prepare variants based on whether JSON contains Z
            has_z = geom_has_z(geom_json_provided) if geom_json_provided is not None else False
            if has_z:
                try_variants.append((base_sql.replace("{geom_expr}", geom_expr_default), params.copy()))
                try_variants.append((base_sql.replace("{geom_expr}", geom_expr_force2), params.copy()))
            else:
                # try default (2D) first
                try_variants.append((base_sql.replace("{geom_expr}", geom_expr_force2), params.copy()))
                # then try adding Z coordinates and using force3
                added = add_z_coords(geom_json_provided or {})
                p2 = params.copy()
                p2["geom_json"] = json.dumps(added)
                try_variants.append((base_sql.replace("{geom_expr}", geom_expr_force3), p2))

        else:
            try_variants.append((base_sql, params.copy()))

        last_exc = None
        for sql_text, sql_params in try_variants:
            try:
                with self.session.begin_nested():
                    res = self.session.execute(text(sql_text), sql_params)
                    new_id = None
                    # Only attempt to fetch a scalar when the result actually returns rows
                    if getattr(res, "returns_rows", False):
                        try:
                            new_id = res.scalar()
                        except ResourceClosedError:
                            new_id = None
                    return int(new_id) if new_id is not None else None
            except DataError as de:
                msg = str(de)
                last_exc = de
                # try next variant on dimensionality mismatch
                if "Column has Z dimension but geometry does not" in msg or "Column has no Z dimension but geometry has" in msg:
                    continue
                logger.exception("Data error inserting into %s: %s", table_name, de)
                return None
            except IntegrityError:
                logger.exception("Integrity error inserting into %s", table_name)
                return None
            except Exception as e:
                last_exc = e
                logger.exception("Failed to insert into %s", table_name)
                return None

        if last_exc is not None:
            logger.exception("All variants failed for insert into %s", table_name)
        return None

    def _find_or_create_floor(self, floor_level: Any) -> Optional[int]:
        if floor_level is None:
            return None
        try:
            row = self.session.execute(text("SELECT id FROM floors WHERE level = :level LIMIT 1"), {"level": floor_level}).first()
            if row:
                return row[0]
            with self.session.begin_nested():
                r = self.session.execute(
                    text("INSERT INTO floors (level, name, elevation_m) VALUES (:level, :name, :elev) RETURNING id"),
                    {"level": floor_level, "name": None, "elev": 0},
                )
                return r.scalar()
        except Exception:
            logger.exception("Failed to resolve/create floor %s", floor_level)
            return None

    @staticmethod
    def _load_geojson_payload(raw_payload: Any) -> Dict[str, Any]:
        if isinstance(raw_payload, dict):
            return raw_payload
        if isinstance(raw_payload, (bytes, bytearray)):
            try:
                return json.loads(raw_payload.decode("utf-8"))
            except Exception:
                return {"type": "FeatureCollection", "features": []}
        if isinstance(raw_payload, str):
            try:
                return json.loads(raw_payload)
            except Exception:
                return {"type": "FeatureCollection", "features": []}
        return {"type": "FeatureCollection", "features": []}

    def _floor_z_value(self, floor_level: Any) -> float:
        level = self._to_int(floor_level)
        if level is None:
            return 0.0
        return float((level - 1) * self.DEFAULT_FLOOR_HEIGHT_M)

    @staticmethod
    def _normalize_line_geometries(geom: Optional[Dict[str, Any]]) -> list[Dict[str, Any]]:
        if not isinstance(geom, dict):
            return []

        geom_type = (geom.get("type") or "").lower()
        coords = geom.get("coordinates")
        if not isinstance(coords, list) or not coords:
            return []

        if geom_type == "linestring":
            return [geom] if len(coords) >= 2 else []

        if geom_type == "multilinestring":
            parts: list[Dict[str, Any]] = []
            for part in coords:
                if isinstance(part, list) and len(part) >= 2:
                    parts.append({"type": "LineString", "coordinates": part})
            return parts

        return []

    @staticmethod
    def _build_multiline_geometry(geom: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not isinstance(geom, dict):
            return None

        geom_type = (geom.get("type") or "").lower()
        coords = geom.get("coordinates")
        if not isinstance(coords, list) or not coords:
            return None

        if geom_type == "multilinestring":
            return geom
        if geom_type == "linestring" and len(coords) >= 2:
            return {"type": "MultiLineString", "coordinates": [coords]}

        return None

    def _build_vertical_edge_geometry(
        self,
        *,
        start_point: Sequence[Any],
        end_point: Sequence[Any],
        floor_from_level: Any,
        floor_to_level: Any,
    ) -> Dict[str, Any]:
        x1, y1 = float(start_point[0]), float(start_point[1])
        x2, y2 = float(end_point[0]), float(end_point[1])
        z1 = self._floor_z_value(floor_from_level)
        z2 = self._floor_z_value(floor_to_level)
        return {
            "type": "LineString",
            "coordinates": [
                [x1, y1, z1],
                [x2, y2, z2],
            ],
        }

    def _ensure_vertex(
        self,
        *,
        point: Sequence[Any],
        floor_id: Optional[int],
        floor_level: Any,
        has_vertices: bool,
        vertex_cache: Dict[str, Optional[int]],
        allow_snap: bool = False,
        snap_tolerance_m: Optional[float] = None,
    ) -> Tuple[Optional[int], bool]:
        if not has_vertices:
            return None, False

        try:
            x = float(point[0])
            y = float(point[1])
        except Exception:
            return None, False

        coord_hash = f"{x:.6f}:{y:.6f}:{floor_id or 0}"
        if coord_hash in vertex_cache:
            return vertex_cache[coord_hash], False

        try:
            row = self.session.execute(
                text("SELECT id FROM vertices WHERE coord_hash = :ch LIMIT 1"),
                {"ch": coord_hash},
            ).first()
            if row:
                vid = row[0]
                vertex_cache[coord_hash] = vid
                return vid, False
        except Exception:
            logger.exception("Failed to lookup vertex by coord_hash %s", coord_hash)

        if allow_snap and floor_id is not None:
            tolerance = float(snap_tolerance_m or self.VERTICAL_VERTEX_SNAP_TOLERANCE_M)
            try:
                row = self.session.execute(
                    text(
                        """
                        SELECT id
                        FROM vertices
                        WHERE floor_id = :floor_id
                          AND ST_DWithin(geom_2d, ST_SetSRID(ST_Point(:x, :y), 3857), :tolerance)
                        ORDER BY geom_2d <-> ST_SetSRID(ST_Point(:x, :y), 3857)
                        LIMIT 1
                        """
                    ),
                    {"floor_id": floor_id, "x": x, "y": y, "tolerance": tolerance},
                ).first()
                if row:
                    vid = row[0]
                    vertex_cache[coord_hash] = vid
                    return vid, False
            except Exception:
                logger.exception("Failed to snap vertex near %s,%s on floor_id %s", x, y, floor_id)

        z_value = self._floor_z_value(floor_level)
        vgeom = {"type": "Point", "coordinates": [x, y, z_value]}
        try:
            with self.session.begin_nested():
                vres = self.session.execute(
                    text(
                        """
                        INSERT INTO vertices (floor_id, coord_hash, geom)
                        VALUES (:floor_id, :coord_hash, ST_SetSRID(ST_GeomFromGeoJSON(:geom_json), :srid))
                        RETURNING id
                        """
                    ),
                    {
                        "floor_id": floor_id,
                        "coord_hash": coord_hash,
                        "geom_json": json.dumps(vgeom),
                        "srid": 3857,
                    },
                )
                vid = vres.scalar()
        except IntegrityError:
            try:
                row = self.session.execute(
                    text("SELECT id FROM vertices WHERE coord_hash = :ch LIMIT 1"),
                    {"ch": coord_hash},
                ).first()
                vid = row[0] if row else None
            except Exception:
                vid = None
        except Exception:
            logger.exception("Failed to insert vertex for coord %s,%s", x, y)
            vid = None

        vertex_cache[coord_hash] = vid
        return vid, vid is not None

    def _update_edge_weight(self, edge_id: int) -> None:
        with self.session.begin_nested():
            self.session.execute(
                text(
                    """
                    UPDATE edges
                    SET weight = CASE
                          WHEN floor_from_id IS DISTINCT FROM floor_to_id THEN ST_3DLength(geom)
                          WHEN LOWER(COALESCE(edge_type, '')) IN ('stair', 'stairs', 'lift', 'elevator', 'escalator', 'vertical_transition')
                            THEN ST_3DLength(geom)
                          WHEN LOWER(COALESCE(properties->>'type', '')) IN ('stair', 'stairs', 'lift', 'elevator', 'escalator', 'vertical_transition')
                            THEN ST_3DLength(geom)
                          ELSE ST_Length(geom_2d)
                        END,
                        reverse_weight = CASE
                          WHEN floor_from_id IS DISTINCT FROM floor_to_id THEN ST_3DLength(geom)
                          WHEN LOWER(COALESCE(edge_type, '')) IN ('stair', 'stairs', 'lift', 'elevator', 'escalator', 'vertical_transition')
                            THEN ST_3DLength(geom)
                          WHEN LOWER(COALESCE(properties->>'type', '')) IN ('stair', 'stairs', 'lift', 'elevator', 'escalator', 'vertical_transition')
                            THEN ST_3DLength(geom)
                          ELSE ST_Length(geom_2d)
                        END
                    WHERE id = :id
                    """
                ),
                {"id": edge_id},
            )

    def _insert_graph_edge(
        self,
        *,
        floor_from_id: Optional[int],
        floor_to_id: Optional[int],
        geom: Dict[str, Any],
        properties: Dict[str, Any],
        edge_type: Optional[str] = None,
        group_id: Optional[int] = None,
        source: Optional[int] = None,
        target: Optional[int] = None,
        source_fid: Any = None,
    ) -> Optional[int]:
        edge_props = dict(properties or {})
        if edge_type and not edge_props.get("type"):
            edge_props["type"] = edge_type

        eid = self._insert_row(
            "edges",
            {
                "floor_from_id": floor_from_id,
                "floor_to_id": floor_to_id,
                "edge_type": edge_type,
                "group_id": group_id,
                "source_fid": source_fid,
                "properties": json.dumps(edge_props),
                "geom_json": json.dumps(geom),
                **({"source": source} if source is not None else {}),
                **({"target": target} if target is not None else {}),
            },
        )
        if not eid:
            return None

        try:
            self._update_edge_weight(eid)
        except Exception:
            logger.exception("Failed to update weight for edge id %s", eid)
        return eid

    def _get_vertical_transition_metadata(
        self,
        *,
        group_id: Any,
        cache: Dict[Any, Dict[str, Any]],
    ) -> Dict[str, Any]:
        if group_id in cache:
            return cache[group_id]

        metadata = {
            "edge_type": self.DEFAULT_VERTICAL_EDGE_TYPE,
            "name": None,
            "properties": {},
        }
        if group_id is None:
            cache[group_id] = metadata
            return metadata

        try:
            row = self.session.execute(
                text(
                    """
                    SELECT transition_type, name, properties
                    FROM vertical_transitions
                    WHERE group_id = :group_id
                    ORDER BY id
                    LIMIT 1
                    """
                ),
                {"group_id": group_id},
            ).mappings().first()
            if row:
                metadata = {
                    "edge_type": row.get("transition_type") or self.DEFAULT_VERTICAL_EDGE_TYPE,
                    "name": row.get("name"),
                    "properties": row.get("properties") or {},
                }
        except Exception:
            logger.exception("Failed to load vertical transition metadata for group_id %s", group_id)

        cache[group_id] = metadata
        return metadata

    def _find_existing_vertical_edge(
        self,
        *,
        floor_from_id: Optional[int],
        floor_to_id: Optional[int],
        source: Optional[int],
        target: Optional[int],
        group_id: Any,
        edge_type: Optional[str],
    ) -> Optional[int]:
        if source is None or target is None:
            return None

        try:
            row = self.session.execute(
                text(
                    """
                    SELECT id
                    FROM edges
                    WHERE edge_type IS NOT DISTINCT FROM :edge_type
                      AND group_id IS NOT DISTINCT FROM :group_id
                      AND (
                        (
                          floor_from_id = :floor_from_id
                          AND floor_to_id = :floor_to_id
                          AND source = :source
                          AND target = :target
                        )
                        OR (
                          floor_from_id = :floor_to_id
                          AND floor_to_id = :floor_from_id
                          AND source = :target
                          AND target = :source
                        )
                      )
                    LIMIT 1
                    """
                ),
                {
                    "floor_from_id": floor_from_id,
                    "floor_to_id": floor_to_id,
                    "source": source,
                    "target": target,
                    "group_id": group_id,
                    "edge_type": edge_type,
                },
            ).first()
            return row[0] if row else None
        except Exception:
            logger.exception(
                "Failed to lookup existing vertical edge for source=%s target=%s floors=%s->%s",
                source,
                target,
                floor_from_id,
                floor_to_id,
            )
            return None

    def _import_floor_edge_collections(self, payload: Dict[str, Any]) -> int:
        inserted_collections = 0
        for feat in payload.get("features", []):
            props = feat.get("properties", {}) or {}
            geom = feat.get("geometry")
            src_fid = props.get("fid") or props.get("id")
            floor_level = self._to_int(props.get("floor"))
            floor_id = self._find_or_create_floor(floor_level)
            coll_geom = self._build_multiline_geometry(geom)
            if coll_geom is None:
                continue

            try:
                cid = self._insert_row(
                    "floor_edge_collections",
                    {
                        "floor_id": floor_id,
                        "source_fid": src_fid,
                        "properties": json.dumps(props or {}),
                        "geom_json": json.dumps(coll_geom),
                    },
                )
                if cid:
                    inserted_collections += 1
            except Exception:
                logger.exception("Failed to insert floor_edge_collections for feature %s", src_fid)
        return inserted_collections

    def _import_horizontal_graph_edges(
        self,
        *,
        payload: Dict[str, Any],
        has_edges: bool,
        has_vertices: bool,
    ) -> Dict[str, int]:
        counts = {"inserted_edges": 0, "inserted_vertices": 0}
        if not has_edges:
            return counts

        vertex_cache: Dict[str, Optional[int]] = {}
        for feat in payload.get("features", []):
            props = feat.get("properties", {}) or {}
            geom = feat.get("geometry")
            src_fid = props.get("fid") or props.get("id")
            floor_level = self._to_int(props.get("floor"))
            floor_id = self._find_or_create_floor(floor_level)
            z_val = self._floor_z_value(floor_level)
            edge_type = props.get("edge_type") or props.get("type") or "corridor"
            edge_type = str(edge_type).strip().lower() if edge_type is not None else "corridor"

            try:
                for line_geom in self._normalize_line_geometries(geom):
                    coords = line_geom.get("coordinates") or []
                    if len(coords) < 2:
                        continue

                    s_vid, s_created = self._ensure_vertex(
                        point=coords[0],
                        floor_id=floor_id,
                        floor_level=floor_level,
                        has_vertices=has_vertices,
                        vertex_cache=vertex_cache,
                    )
                    t_vid, t_created = self._ensure_vertex(
                        point=coords[-1],
                        floor_id=floor_id,
                        floor_level=floor_level,
                        has_vertices=has_vertices,
                        vertex_cache=vertex_cache,
                    )
                    counts["inserted_vertices"] += int(s_created) + int(t_created)

                    geom_with_z = self._add_z_to_geometry(line_geom, z_val)
                    eid = self._insert_graph_edge(
                        floor_from_id=floor_id,
                        floor_to_id=floor_id,
                        geom=geom_with_z,
                        properties=props,
                        edge_type=edge_type,
                        source=s_vid,
                        target=t_vid,
                        source_fid=src_fid,
                    )
                    if eid:
                        counts["inserted_edges"] += 1
            except Exception:
                logger.exception("Unexpected error inserting edges for source_fid %s", src_fid)

        return counts

    def _import_vertical_graph_edges(
        self,
        *,
        payload: Dict[str, Any],
        has_edges: bool,
        has_vertices: bool,
    ) -> Dict[str, int]:
        counts = {"inserted_edges": 0, "inserted_vertices": 0}
        if not has_edges:
            return counts

        vertex_cache: Dict[str, Optional[int]] = {}
        transition_cache: Dict[Any, Dict[str, Any]] = {}

        for feat in payload.get("features", []):
            props = feat.get("properties", {}) or {}
            geom = feat.get("geometry")
            group_id = self._to_int(props.get("group_id")) if props.get("group_id") is not None else None
            floor_from_level = self._to_int(
                props.get("floor_from") or props.get("from_floor") or props.get("from_level")
            )
            floor_to_level = self._to_int(
                props.get("floor_to") or props.get("to_floor") or props.get("to_level")
            )
            if floor_from_level is None or floor_to_level is None or floor_from_level == floor_to_level:
                continue

            floor_from_id = self._find_or_create_floor(floor_from_level)
            floor_to_id = self._find_or_create_floor(floor_to_level)
            if floor_from_id is None or floor_to_id is None:
                continue

            transition_meta = self._get_vertical_transition_metadata(
                group_id=group_id,
                cache=transition_cache,
            )
            edge_type = (
                props.get("edge_type")
                or props.get("type")
                or transition_meta.get("edge_type")
                or self.DEFAULT_VERTICAL_EDGE_TYPE
            )
            edge_type = str(edge_type).strip().lower() if edge_type is not None else self.DEFAULT_VERTICAL_EDGE_TYPE

            merged_props = dict(transition_meta.get("properties") or {})
            merged_props.update(props or {})
            if transition_meta.get("name") and not merged_props.get("name"):
                merged_props["name"] = transition_meta["name"]
            merged_props.setdefault("type", edge_type)

            try:
                for line_geom in self._normalize_line_geometries(geom):
                    coords = line_geom.get("coordinates") or []
                    if len(coords) < 2:
                        continue

                    s_vid, s_created = self._ensure_vertex(
                        point=coords[0],
                        floor_id=floor_from_id,
                        floor_level=floor_from_level,
                        has_vertices=has_vertices,
                        vertex_cache=vertex_cache,
                        allow_snap=True,
                    )
                    t_vid, t_created = self._ensure_vertex(
                        point=coords[-1],
                        floor_id=floor_to_id,
                        floor_level=floor_to_level,
                        has_vertices=has_vertices,
                        vertex_cache=vertex_cache,
                        allow_snap=True,
                    )
                    counts["inserted_vertices"] += int(s_created) + int(t_created)

                    if s_vid is None or t_vid is None:
                        logger.warning(
                            "Skipping vertical edge for group_id=%s floors=%s->%s because vertices could not be resolved",
                            group_id,
                            floor_from_level,
                            floor_to_level,
                        )
                        continue

                    existing_edge_id = self._find_existing_vertical_edge(
                        floor_from_id=floor_from_id,
                        floor_to_id=floor_to_id,
                        source=s_vid,
                        target=t_vid,
                        group_id=group_id,
                        edge_type=edge_type,
                    )
                    if existing_edge_id is not None:
                        try:
                            self._update_edge_weight(existing_edge_id)
                        except Exception:
                            logger.exception("Failed to refresh weight for vertical edge id %s", existing_edge_id)
                        continue

                    edge_geom = self._build_vertical_edge_geometry(
                        start_point=coords[0],
                        end_point=coords[-1],
                        floor_from_level=floor_from_level,
                        floor_to_level=floor_to_level,
                    )
                    eid = self._insert_graph_edge(
                        floor_from_id=floor_from_id,
                        floor_to_id=floor_to_id,
                        geom=edge_geom,
                        properties=merged_props,
                        edge_type=edge_type,
                        group_id=group_id,
                        source=s_vid,
                        target=t_vid,
                        source_fid=props.get("fid") or props.get("id"),
                    )
                    if eid:
                        counts["inserted_edges"] += 1
            except Exception:
                logger.exception(
                    "Unexpected error inserting vertical edge for group_id %s floors %s -> %s",
                    group_id,
                    floor_from_level,
                    floor_to_level,
                )

        return counts

    def process_geojson_file(self, *, file_entity: ExcelFile, content: bytes, generated_virtual: bytes | None = None) -> Dict[str, Any]:
        """Process a single geojson file and persist map-related artifacts.

        - Creates `floors` records based on detected floor numbers in the features.
        - If `generated_virtual` (GeoJSON bytes) provided, inserts features into `virtual_layers`.

        Returns a short summary dictionary with created counts.
        """
        result: Dict[str, Any] = {"created_floors": 0, "floor_levels": [], "inserted_virtual_features": 0}

        try:
            payload = self._load_geojson_payload(content)

            floors_found: set[int] = set()
            for feat in payload.get("features", []):
                props = feat.get("properties", {}) or {}
                # check common property keys
                for key in ("floor", "flooor", "level", "floor_from", "floor_to"):
                    if key in props and props.get(key) is not None:
                        try:
                            lvl = int(float(props.get(key)))
                            floors_found.add(lvl)
                        except Exception:
                            pass
                # inspect coordinates z if present
                geom = feat.get("geometry") or {}
                coords = geom.get("coordinates")
                if isinstance(coords, list) and coords:
                    try:
                        # try to find numeric z in first coordinate tuple
                        first = coords[0]
                        if isinstance(first, (list, tuple)) and len(first) >= 3:
                            z = first[2]
                            try:
                                floors_found.add(int(float(z)))
                            except Exception:
                                pass
                    except Exception:
                        pass

            created = 0
            floor_levels = []
            if floors_found:
                for lvl in sorted(floors_found):
                    # Floors are global (no per-map_building FK in the new schema),
                    # lookup and create by level only.
                    floor = self._get_or_create(
                        __import__("src.infrastructure.db.university_models", fromlist=["FloorModel"]).FloorModel,
                        lookup={"level": lvl},
                        values={"level": lvl, "name": None, "elevation_m": 0},
                    )
                    created += 1
                    floor_levels.append(lvl)

            result["created_floors"] = created
            result["floor_levels"] = floor_levels

            # File-specific imports: buildings, rooms, stairs
            file_key = (getattr(file_entity, "title", None) or payload.get("name") or "").lower()
            virtual_payload_source = generated_virtual
            if file_key == "virtual_layers" and virtual_payload_source is None:
                virtual_payload_source = content
            virtual_payload = self._load_geojson_payload(virtual_payload_source) if virtual_payload_source is not None else None
            try:
                if file_key == "buildings":
                    inserted_buildings = 0
                    for feat in payload.get("features", []):
                        props = feat.get("properties", {}) or {}
                        geom = feat.get("geometry")
                        src_fid = props.get("id") or props.get("fid")
                        number = props.get("number")
                        name = props.get("name")

                        building_id = None
                        try:
                            if number is not None:
                                b = self.session.query(__import__("src.infrastructure.db.university_models", fromlist=["BuildingModel"]).BuildingModel).filter_by(number=self._to_int(number)).first()
                                if b:
                                    building_id = b.id
                        except Exception:
                            pass

                        code = str(building_id) if building_id is not None else (str(src_fid) if src_fid is not None else (name or f"building_{inserted_buildings}"))

                        # check existing map_building by building_id or code
                        map_building_id = None
                        try:
                            if building_id is not None:
                                row = self.session.execute(text("SELECT id FROM map_buildings WHERE building_id = :bid LIMIT 1"), {"bid": building_id}).first()
                                if row:
                                    map_building_id = row[0]
                            if map_building_id is None:
                                row = self.session.execute(text("SELECT id FROM map_buildings WHERE code = :code LIMIT 1"), {"code": code}).first()
                                if row:
                                    map_building_id = row[0]
                        except Exception:
                            map_building_id = None

                        if map_building_id is None:
                            try:
                                with self.session.begin_nested():
                                    res = self.session.execute(
                                        text(
                                            """
                                            INSERT INTO map_buildings (building_id, code, srid, geom)
                                            VALUES (:building_id, :code, :srid, ST_SetSRID(ST_Force2D(ST_GeomFromGeoJSON(:geom_json)), :srid))
                                            RETURNING id
                                            """
                                        ),
                                        {
                                            "building_id": building_id,
                                            "code": code,
                                            "srid": 3857,
                                            "geom_json": json.dumps(geom or {}),
                                        },
                                    )
                                    map_building_id = res.scalar()
                                inserted_buildings += 1
                            except Exception:
                                logger.exception("Failed to insert map_building for source_fid %s", src_fid)
                                continue

                    result["inserted_map_buildings"] = inserted_buildings

                if file_key == "rooms":
                    inserted_map_rooms = 0
                    for feat in payload.get("features", []):
                        props = feat.get("properties", {}) or {}
                        geom = feat.get("geometry")
                        src_fid = props.get("id") or props.get("fid")
                        floor_level = self._to_int(props.get("floor"))

                        # Resolve map_building_id robustly: the source `building_id` in
                        # incoming geojson may refer to building.number or previous
                        # building IDs which can change. Try several strategies:
                        # 1. If building_id matches map_buildings.building_id (old behavior)
                        # 2. Match by joined buildings.number (and optionally building_type.name)
                        # 3. Fallback to matching map_buildings.code
                        map_building_id = None
                        try:
                            building_ref = props.get("building_id") or props.get("building") or props.get("buildingNumber") or props.get("number")
                            building_num = self._to_int(building_ref)
                            building_type_name = (props.get("building_type") or props.get("building_type_name") or props.get("type"))

                            if building_num is not None:
                                # try direct map_buildings.building_id match first
                                try:
                                    row = self.session.execute(text("SELECT id FROM map_buildings WHERE building_id = :bid LIMIT 1"), {"bid": building_num}).first()
                                    if row:
                                        map_building_id = row[0]
                                except Exception:
                                    pass

                                # try join via buildings.number (+ optional building_type)
                                if map_building_id is None:
                                    if building_type_name:
                                        row = self.session.execute(
                                            text(
                                                "SELECT mb.id FROM map_buildings mb JOIN buildings b ON mb.building_id = b.id JOIN building_types bt ON b.building_type_id = bt.id WHERE bt.name = :btype AND b.number = :bnum LIMIT 1"
                                            ),
                                            {"btype": building_type_name, "bnum": building_num},
                                        ).first()
                                    else:
                                        row = self.session.execute(
                                            text(
                                                "SELECT mb.id FROM map_buildings mb JOIN buildings b ON mb.building_id = b.id WHERE b.number = :bnum LIMIT 1"
                                            ),
                                            {"bnum": building_num},
                                        ).first()
                                    if row:
                                        map_building_id = row[0]

                            # fallback: try matching by code
                            if map_building_id is None and building_ref is not None:
                                try:
                                    row = self.session.execute(text("SELECT id FROM map_buildings WHERE code = :code LIMIT 1"), {"code": str(building_ref)}).first()
                                    if row:
                                        map_building_id = row[0]
                                except Exception:
                                    pass
                        except Exception:
                            logger.exception("Failed to resolve map_building for room source_fid %s", src_fid)

                        # try to resolve floor_id (floors are now global, identified by level)
                        floor_id = None
                        try:
                            if floor_level is not None:
                                row = self.session.execute(text("SELECT id FROM floors WHERE level = :level LIMIT 1"), {"level": floor_level}).first()
                                if row:
                                    floor_id = row[0]
                                else:
                                    with self.session.begin_nested():
                                        r = self.session.execute(text("INSERT INTO floors (level, name, elevation_m) VALUES (:level, :name, :elev) RETURNING id"), {"level": floor_level, "name": None, "elev": 0})
                                        floor_id = r.scalar()
                        except Exception:
                            logger.exception("Failed to resolve/create floor for room source_fid %s", src_fid)

                        try:
                            with self.session.begin_nested():
                                res = self.session.execute(
                                    text(
                                        """
                                INSERT INTO map_rooms (room_id, map_building_id, floor_id, source_fid, properties, geom)
                                VALUES (:room_id, :map_building_id, :floor_id, :source_fid, CAST(:properties AS jsonb), ST_SetSRID(ST_Force2D(ST_GeomFromGeoJSON(:geom_json)), 3857))
                                RETURNING id
                                        """
                                    ),
                                    {
                                        "room_id": None,
                                        "map_building_id": map_building_id,
                                        "floor_id": floor_id,
                                        "source_fid": src_fid,
                                        "properties": json.dumps(props or {}),
                                        "geom_json": json.dumps(geom or {}),
                                    },
                                )
                                _ = res.scalar()
                            inserted_map_rooms += 1
                        except Exception:
                            logger.exception("Failed to insert map_room for source_fid %s", src_fid)
                            continue

                    result["inserted_map_rooms"] = inserted_map_rooms

                if file_key in ("stairs", "vertical_transitions"):
                    inserted_transitions = 0
                    for feat in payload.get("features", []):
                        props = feat.get("properties", {}) or {}
                        geom = feat.get("geometry")
                        src_fid = props.get("fid") or props.get("id")
                        floor_level = self._to_int(props.get("floor"))
                        group_id = props.get("group_id")
                        name = props.get("name")
                        # building_id not stored on vertical_transitions; ignore if present
                        _ = props.get("building_id")

                        floor_id = None
                        try:
                            if floor_level is not None:
                                row = self.session.execute(text("SELECT id FROM floors WHERE level = :level LIMIT 1"), {"level": floor_level}).first()
                                if row:
                                    floor_id = row[0]
                                else:
                                    with self.session.begin_nested():
                                        r = self.session.execute(text("INSERT INTO floors (level, name, elevation_m) VALUES (:level, :name, :elev) RETURNING id"), {"level": floor_level, "name": None, "elev": 0})
                                        floor_id = r.scalar()
                        except Exception:
                            logger.exception("Failed to resolve/create floor for transition source_fid %s", src_fid)

                        try:
                            with self.session.begin_nested():
                                res = self.session.execute(
                                    text(
                                        """
                                        INSERT INTO vertical_transitions (floor_id, source_fid, group_id, transition_type, name, properties, geom)
                                        VALUES (:floor_id, :source_fid, :group_id, :transition_type, :name, CAST(:properties AS jsonb), ST_SetSRID(ST_Force2D(ST_GeomFromGeoJSON(:geom_json)), 3857))
                                        RETURNING id
                                        """
                                    ),
                                    {
                                        "floor_id": floor_id,
                                        "source_fid": src_fid,
                                        "group_id": group_id,
                                        "transition_type": props.get("transition_type") or "stair",
                                        "name": name,
                                        "properties": json.dumps(props or {}),
                                        "geom_json": json.dumps(geom or {}),
                                    },
                                )
                                _ = res.scalar()
                            inserted_transitions += 1
                        except Exception:
                            logger.exception("Failed to insert vertical_transition for source_fid %s", src_fid)
                            continue

                    result["inserted_transitions"] = inserted_transitions
                # Additional: import edges -> edges, vertices, floor_edge_collections, map_room_graph_links
                if file_key == "edges":
                    inserted_edges = 0
                    inserted_vertices = 0
                    inserted_collections = 0
                    inserted_room_links = 0
                    inserted_vertical_edges = 0
                    try:
                        # quick column existence checks
                        has_edges = bool(self._get_table_columns("edges"))
                        has_vertices = bool(self._get_table_columns("vertices"))
                        has_collections = bool(self._get_table_columns("floor_edge_collections"))
                        has_room_links = bool(self._get_table_columns("map_room_graph_links"))

                        horizontal_counts = self._import_horizontal_graph_edges(
                            payload=payload,
                            has_edges=has_edges,
                            has_vertices=has_vertices,
                        )
                        inserted_edges += horizontal_counts["inserted_edges"]
                        inserted_vertices += horizontal_counts["inserted_vertices"]

                        if has_collections:
                            inserted_collections += self._import_floor_edge_collections(payload)

                        if virtual_payload is not None:
                            vertical_counts = self._import_vertical_graph_edges(
                                payload=virtual_payload,
                                has_edges=has_edges,
                                has_vertices=has_vertices,
                            )
                            inserted_edges += vertical_counts["inserted_edges"]
                            inserted_vertices += vertical_counts["inserted_vertices"]
                            inserted_vertical_edges += vertical_counts["inserted_edges"]

                        # Map rooms to nearest vertices (if tables exist)
                        if has_room_links and has_vertices and bool(self._get_table_columns("map_rooms")):
                            try:
                                # iterate all rooms and link to nearest vertex on the same floor
                                rooms_rows = self.session.execute(
                                    text("SELECT id, floor_id, ST_X(ST_Centroid(geom)) AS cx, ST_Y(ST_Centroid(geom)) AS cy FROM map_rooms"),
                                ).fetchall()
                                for rid, rfloor_id, cx, cy in rooms_rows:
                                    try:
                                        if rfloor_id is None:
                                            continue
                                        vrow = self.session.execute(
                                            text(
                                                "SELECT id FROM vertices WHERE floor_id = :fid ORDER BY geom_2d <-> ST_SetSRID(ST_Point(:cx,:cy), 3857) LIMIT 1"
                                            ),
                                            {"fid": rfloor_id, "cx": cx, "cy": cy},
                                        ).first()
                                        if not vrow:
                                            continue
                                        vid = vrow[0]
                                        dist = self.session.execute(
                                            text("SELECT ST_Distance(geom_2d, ST_SetSRID(ST_Point(:cx,:cy), 3857)) FROM vertices WHERE id = :vid"),
                                            {"cx": cx, "cy": cy, "vid": vid},
                                        ).scalar()
                                        self._insert_row(
                                            "map_room_graph_links",
                                            {"map_room_id": rid, "vertex_id": vid, "snap_distance_m": float(dist) if dist is not None else None, "properties": json.dumps({})},
                                        )
                                        inserted_room_links += 1
                                    except Exception:
                                        logger.exception("Failed to link room %s to nearest vertex", rid)
                            except Exception:
                                logger.exception("Failed to create map_room_graph_links")

                        result["inserted_edges"] = inserted_edges
                        result["inserted_vertices"] = inserted_vertices
                        result["inserted_floor_collections"] = inserted_collections
                        result["inserted_room_links"] = inserted_room_links
                        result["inserted_vertical_edges"] = inserted_vertical_edges
                    except Exception:
                        logger.exception("Unexpected error during edges/vertices import")

                if file_key == "virtual_layers":
                    inserted_edges = 0
                    inserted_vertices = 0
                    try:
                        has_edges = bool(self._get_table_columns("edges"))
                        has_vertices = bool(self._get_table_columns("vertices"))
                        vertical_counts = self._import_vertical_graph_edges(
                            payload=payload,
                            has_edges=has_edges,
                            has_vertices=has_vertices,
                        )
                        inserted_edges = vertical_counts["inserted_edges"]
                        inserted_vertices = vertical_counts["inserted_vertices"]
                        result["inserted_edges"] = inserted_edges
                        result["inserted_vertices"] = inserted_vertices
                        result["inserted_vertical_edges"] = inserted_edges
                    except Exception:
                        logger.exception("Unexpected error during virtual layer edge import")
            except Exception:
                # keep going — per-feature nested savepoints should isolate failures
                logger.exception("Unexpected error during geojson feature imports for %s", file_key)

            # Insert virtual features into DB if provided or uploaded directly
            if virtual_payload is not None:
                vpayload = virtual_payload

                inserted = 0
                for feat in vpayload.get("features", []):
                    props = feat.get("properties", {}) or {}
                    geom = feat.get("geometry")
                    # determine floor_id by property if possible
                    floor_id = None
                    flevel = props.get("floor_from") or props.get("floor_to") or props.get("floor")
                    if flevel is not None:
                        try:
                            lvl = int(float(flevel))
                            # lookup or create floor by global level (floors are global now)
                            row = self.session.execute(text("SELECT id FROM floors WHERE level = :level LIMIT 1"), {"level": lvl}).first()
                            if row:
                                floor_id = row[0]
                            else:
                                with self.session.begin_nested():
                                    r = self.session.execute(text("INSERT INTO floors (level, name, elevation_m) VALUES (:level, :name, :elev) RETURNING id"), {"level": lvl, "name": None, "elev": 0})
                                    floor_id = r.scalar()
                        except Exception:
                            pass

                    # Insert using PostGIS function via raw SQL to allow ST_GeomFromGeoJSON
                    try:
                        sql = text(
                            """
                            INSERT INTO virtual_layers (floor_id, source_fid, layer_name, properties, geom)
                            VALUES (:floor_id, :source_fid, :layer_name, CAST(:properties AS jsonb), ST_SetSRID(ST_Force2D(ST_GeomFromGeoJSON(:geom_json)), 3857))
                            """
                        )
                        # use a nested (savepoint) transaction per-feature so a failing
                        # insertion does not abort the whole session.
                        with self.session.begin_nested():
                                self.session.execute(
                                    sql,
                                    {
                                        "floor_id": floor_id,
                                        "source_fid": None,
                                        "layer_name": props.get("layer_name") or "default",
                                        "properties": json.dumps(props or {}),
                                        "geom_json": json.dumps(geom or {}),
                                    },
                                )
                        inserted += 1
                    except Exception:
                        # swallow per-feature errors but continue; nested transaction
                        # rollback keeps outer transaction valid.
                        logger.exception("Failed to insert virtual feature")

                result["inserted_virtual_features"] = inserted

            # flush upserts (let unexpected errors propagate)
            self.session.flush()

            return result
        except Exception:
            logger.exception("Unexpected error processing geojson file")
            raise

    @staticmethod
    def _normalize_cell(value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, float) and pd.isna(value):
            return None
        if pd.isna(value):
            return None
        if isinstance(value, str):
            stripped = value.strip()
            return stripped if stripped else None
        return value

    @staticmethod
    def _text(value: Any) -> str:
        if value is None:
            return ""
        return str(value).strip()

    @staticmethod
    def _code(value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, int):
            return str(value)
        if isinstance(value, float):
            if pd.isna(value):
                return ""
            if value.is_integer():
                return str(int(value))
            return str(value).strip()

        text = str(value).strip()
        if not text:
            return ""
        if re.fullmatch(r"-?\d+(?:[.,]\d+)?", text):
            try:
                number = Decimal(text.replace(",", "."))
                if number == number.to_integral_value():
                    return str(int(number))
                return format(number.normalize(), "f")
            except (InvalidOperation, ValueError, OverflowError):
                return text
        return text

    @staticmethod
    def _first_present(row: Dict[str, Any], *keys: str) -> Any:
        for key in keys:
            if key in row and row.get(key) is not None:
                return row.get(key)
        return None

    def _add_existing_ids_to_code_map(self, model: Any, code_map: Dict[str, int]) -> None:
        # Only persisted legacy mappings are valid cross-service identities.
        valid_ids = {entity_id for (entity_id,) in self.session.query(model.id).all()}
        for (entity_type, code), mapping in self._legacy_entity_cache().items():
            if entity_type == model.__tablename__ and mapping.entity_id in valid_ids:
                code_map.setdefault(code, mapping.entity_id)

    @staticmethod
    def _normalize_short_token(value: Any) -> str:
        token = str(value or "").strip().upper()
        if not token:
            return ""
        return re.sub(r"[^0-9A-ZА-ЯЁ]+", "", token)

    @staticmethod
    def _to_int(value: Any) -> Optional[int]:
        if value is None:
            return None
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            if pd.isna(value):
                return None
            return int(value)

        text = str(value).strip()
        if not text:
            return None
        text = text.replace(",", ".")
        try:
            return int(float(text))
        except ValueError:
            return None

    def _is_positive(self, value: Any) -> bool:
        numeric = self._to_int(value)
        if numeric is not None:
            return numeric > 0

        text = self._text(value).lower()
        return text in {"да", "yes", "true", "y", "+", "x"}

    def _availability_numeric_value(self, value: Any) -> Optional[int]:
        if isinstance(value, bool):
            return int(value)
        text = self._text(value)
        if not text:
            return None
        lowered = text.lower()
        if lowered in {"да", "yes", "true", "y", "+", "x"}:
            return 1
        if lowered in {"нет", "no", "false", "n", "-"}:
            return 0
        return None if self._invalid_nonnegative_integer(value) else self._to_int(value)

    def _room_voltage_value(self, value: Any) -> Optional[int]:
        text = self._text(value)
        match = re.fullmatch(r"\s*(\d+)\s*[вv]?\s*", text, re.IGNORECASE)
        if match:
            return int(match.group(1))
        return None if self._invalid_nonnegative_integer(value) else self._to_int(value)

    @staticmethod
    def _contains_hourly_mark(value: str) -> bool:
        return "почас" in value.lower()

    @staticmethod
    def _strip_brackets(value: str) -> str:
        return re.sub(r"\s*\([^)]*\)", "", value).strip()

    def _sync_activity_types(self, rows: Sequence[Dict[str, Any]]) -> Tuple[Dict[str, int], Dict[str, int]]:
        activity_by_code: Dict[str, int] = {}
        activity_by_short: Dict[str, int] = {}

        for row in rows:
            code = self._code(row.get("ZanCode"))
            if not code:
                continue

            short_name = self._text(row.get("ZanNameS")) or code
            name = self._text(row.get("ZanNameL")) or short_name or code
            activity = self._legacy_get_or_create(
                ActivityTypeModel, code=code, identity_fields=("name", "short_name"),
                values={"name": name[:30], "short_name": short_name[:10]},
            )
            activity_by_code[code] = activity.id
            normalized_short = self._normalize_short_token(short_name[:10])
            if normalized_short:
                activity_by_short[normalized_short] = activity.id

            workload_alias = WORKLOAD_ACTIVITY_ALIASES_BY_ZAN_CODE.get(code)
            if workload_alias:
                activity_by_short[workload_alias] = activity.id

        for activity in self.session.query(ActivityTypeModel).all():
            activity_short_key = self._normalize_short_token(activity.short_name)
            if activity_short_key:
                activity_by_short.setdefault(activity_short_key, activity.id)
                alias = WORKLOAD_ACTIVITY_ALIASES_BY_SHORT_NAME.get(activity_short_key)
                if alias:
                    activity_by_short.setdefault(alias, activity.id)

        for short_name, name in {"LECT": "Lect", "LAB": "Lab", "PRACT": "Pract", "KPR": "Kpr"}.items():
            if short_name in activity_by_short:
                continue
            activity = self._get_or_create(
                ActivityTypeModel,
                lookup={"short_name": short_name},
                values={"name": name, "short_name": short_name},
            )
            activity_by_short[short_name] = activity.id

        self._add_existing_ids_to_code_map(ActivityTypeModel, activity_by_code)
        return activity_by_code, activity_by_short

    def _sync_room_types(self, rows: Sequence[Dict[str, Any]], activity_by_code: Dict[str, int]) -> Dict[str, int]:
        result: Dict[str, int] = {}
        default_activity = self._ensure_default_activity_type()

        for row in rows:
            aud_type_code = self._code(row.get("AudTypeCode"))
            if not aud_type_code:
                continue

            activity_code = self._code(row.get("AudZanCode"))
            activity_id = activity_by_code.get(activity_code, default_activity.id)
            name = self._text(row.get("AudTypeName")) or aud_type_code

            room_type = self._legacy_get_or_create(
                RoomTypeModel, code=aud_type_code, identity_fields=(("name", "activity_type_id") if activity_id != default_activity.id else ()),
                values={"name": name[:25], "activity_type_id": activity_id},
            )
            result[aud_type_code] = room_type.id

        self._add_existing_ids_to_code_map(RoomTypeModel, result)
        return result

    def _sync_building_types(self, rows: Sequence[Dict[str, Any]]) -> Dict[str, int]:
        result: Dict[str, int] = {}
        for row in rows:
            code = self._code(row.get("HousingType"))
            if not code:
                continue
            short_name = self._text(row.get("HousingNameS")) or code
            name = self._text(row.get("HousingName")) or short_name or code
            building_type = self._legacy_get_or_create(
                BuildingTypeModel, code=code, identity_fields=("name", "short_name"),
                values={"name": name[:30], "short_name": short_name[:30]},
            )
            result[code] = building_type.id
        self._add_existing_ids_to_code_map(BuildingTypeModel, result)
        return result

    def _sync_buildings(self, rows: Sequence[Dict[str, Any]], building_type_by_code: Dict[str, int]) -> Dict[str, int]:
        result: Dict[str, int] = {}
        default_building_type = self._ensure_default_building_type()

        for row in rows:
            building_code = self._code(row.get("HousingCode"))
            if not building_code:
                continue

            type_code = self._code(row.get("HousingType"))
            building_type_id = building_type_by_code.get(type_code, default_building_type.id)
            number = self._to_int(row.get("HousingNumber"))

            building = self._legacy_get_or_create(
                BuildingModel, code=building_code, identity_fields=(("building_type_id", "number") if building_type_id != default_building_type.id else ()),
                values={"building_type_id": building_type_id, "number": number},
            )
            result[building_code] = building.id

        # Add any existing DB buildings referenced by external_code into the map
        try:
            rows = self.session.query(BuildingModel).filter(BuildingModel.external_code.isnot(None)).all()
            for b in rows:
                if b.external_code:
                    result.setdefault(str(b.external_code), b.id)
        except Exception:
            pass
        self._add_existing_ids_to_code_map(BuildingModel, result)
        return result

    def _sync_aviability_types(
        self,
        rows: Sequence[Dict[str, Any]],
    ) -> Tuple[Dict[str, int], Dict[str, int], Dict[int, str]]:
        by_code: Dict[str, int] = {}
        by_name: Dict[str, int] = {}
        name_by_id: Dict[int, str] = {}

        for row in rows:
            code = self._code(self._first_present(row, "OborudCode", "ObroundCode"))
            name = self._text(row.get("OborudNameL"))
            if not name:
                continue

            if not code:
                continue
            aviability = self._legacy_get_or_create(
                AviabilityTypeModel, code=code, identity_fields=("name",), values={"name": name[:30]},
            )
            by_name[name] = aviability.id
            name_by_id[aviability.id] = aviability.name
            if code:
                by_code[code] = aviability.id

        for _, readable in AUDITORY_AVIABILITY_COLUMNS.items():
            aviability = self._get_or_create(
                AviabilityTypeModel,
                lookup={"name": readable[:30]},
                values={"name": readable[:30]},
            )
            by_name[readable] = aviability.id
            name_by_id[aviability.id] = aviability.name

        for item in self.session.query(AviabilityTypeModel).all():
            by_name.setdefault(item.name, item.id)
            name_by_id[item.id] = item.name

        self._add_existing_ids_to_code_map(AviabilityTypeModel, by_code)
        return by_code, by_name, name_by_id

    def _sync_faculties(self, rows: Sequence[Dict[str, Any]]) -> Dict[str, int]:
        result: Dict[str, int] = {}
        for row in rows:
            code = self._code(row.get("FacCode"))
            if not code:
                continue

            short_name = self._text(row.get("FacNameS")) or code
            name = self._text(row.get("FacNameLALL")) or short_name
            faculty = self._legacy_get_or_create(
                FacultyModel, code=code, identity_fields=("name", "short_name"),
                values={"name": name[:255], "short_name": short_name[:25]},
            )
            result[code] = faculty.id
        self._add_existing_ids_to_code_map(FacultyModel, result)
        return result

    def _sync_kafedras(self, rows: Sequence[Dict[str, Any]], faculty_by_code: Dict[str, int]) -> Dict[str, int]:
        result: Dict[str, int] = {}
        self._missing_department_faculties = 0

        for row in rows:
            code = self._code(row.get("KafCode"))
            if not code:
                continue

            faculty_id = faculty_by_code.get(self._code(row.get("FacCode")))
            if faculty_id is None:
                self._missing_department_faculties += 1
                continue
            short_name = self._text(row.get("KafNameS")) or code
            name = self._text(row.get("KafNameL")) or short_name

            kafedra = self._legacy_get_or_create(
                KafedraModel, code=code, identity_fields=("faculty_id", "name", "short_name"),
                values={"faculty_id": faculty_id, "name": name[:255], "short_name": short_name[:20]},
            )
            result[code] = kafedra.id

        self._add_existing_ids_to_code_map(KafedraModel, result)
        return result

    def _sync_subjects(self, rows: Sequence[Dict[str, Any]]) -> Dict[str, int]:
        result: Dict[str, int] = {}
        for row in rows:
            code = self._code(row.get("DisCode"))
            if not code:
                continue

            short_name = self._text(row.get("DisNameS")) or code
            name = self._text(row.get("DisNameL")) or short_name
            subject = self._legacy_get_or_create(
                SubjectModel, code=code, identity_fields=("name", "short_name"),
                values={"name": name[:50], "short_name": short_name[:50], "legacy_full_name": name},
            )
            result[code] = subject.id

        self._add_existing_ids_to_code_map(SubjectModel, result)
        return result

    def _sync_posts(self, rows: Sequence[Dict[str, Any]]) -> Dict[str, int]:
        result: Dict[str, int] = {}
        for row in rows:
            code = self._code(row.get("PostCode"))
            if not code:
                continue

            short_name = self._text(row.get("PostNameS")) or code
            name = self._text(row.get("PostNameL")) or short_name
            post = self._legacy_get_or_create(
                PostModel, code=code, identity_fields=("name", "short_name"),
                values={"name": name[:255], "short_name": short_name[:10]},
            )
            result[code] = post.id

        self._add_existing_ids_to_code_map(PostModel, result)
        return result

    def _sync_academic_degrees(self, rows: Sequence[Dict[str, Any]]) -> Dict[str, int]:
        result: Dict[str, int] = {}
        for row in rows:
            code = self._code(row.get("UchStepCode"))
            if not code:
                continue

            short_name = self._text(row.get("UchStepNameS")) or code
            name = self._text(row.get("UchStepNameL")) or short_name
            degree = self._legacy_get_or_create(
                AcademicDegreeModel, code=code, identity_fields=("name", "short_name"),
                values={"name": name[:50], "short_name": short_name[:50]},
            )
            result[code] = degree.id

        self._add_existing_ids_to_code_map(AcademicDegreeModel, result)
        return result

    def _sync_academic_titles(self, rows: Sequence[Dict[str, Any]]) -> Dict[str, int]:
        result: Dict[str, int] = {}
        for row in rows:
            code = self._code(row.get("UchZvanCode"))
            if not code:
                continue

            short_name = self._text(row.get("UchZvanNames")) or code
            name = self._text(row.get("UchZvanNameL")) or short_name
            title = self._legacy_get_or_create(
                AcademicTitleModel, code=code, identity_fields=("name", "short_name"),
                values={"name": name[:50], "short_name": short_name[:50]},
            )
            result[code] = title.id

        self._add_existing_ids_to_code_map(AcademicTitleModel, result)
        return result

    def _replace_pending_room_equipment(self, pending: list[tuple[Dict[str, Any], str]]) -> None:
        """Replace the current unresolved set; the archive retains every original upload."""
        entity = self.file_repo.get_latest_processed_by_title("auditory_obround_count")
        source_file_id = entity.id if entity else None
        records: Dict[str, Dict[str, Any]] = {}
        for position, (row, reason) in enumerate(pending, start=2):
            data = {str(key): _json_cell(value) for key, value in row.items()
                    if key != "__excel_processor_row_number__"}
            source_row_number = row.get("__excel_processor_row_number__", position)
            identity = [source_file_id, source_row_number, data]
            encoded = json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
            fingerprint = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
            records[fingerprint] = {
                "fingerprint": fingerprint, "source_file_id": source_file_id,
                "source_row_number": source_row_number,
                "room_code": self._code(row.get("AudCode")),
                "equipment_code": self._code(self._first_present(row, "OborudCode", "ObroundCode")),
                "reason": reason, "source_data": data,
            }
        self.session.query(PendingRoomEquipmentModel).delete(synchronize_session=False)
        if records:
            self.session.bulk_insert_mappings(PendingRoomEquipmentModel, list(records.values()))
        self.session.flush()

    def _sync_room_availability(self, *, room_id: int, type_id: int, name: str, number: int) -> bool:
        instance = self.session.query(RoomAviabilityModel).filter_by(room_id=room_id, aviability_type_id=type_id).first()
        created = instance is None
        if created:
            instance = self._get_or_create(RoomAviabilityModel, lookup={"room_id": room_id, "aviability_type_id": type_id},
                                           values={"room_id": room_id, "aviability_type_id": type_id,
                                                   "name": name[:30], "number": number})
        state = self.session.get(ImportedRoomAvailabilityStateModel, instance.id)
        if state is None:
            if not created and instance.number != number:
                return False
            self.session.add(ImportedRoomAvailabilityStateModel(availability_id=instance.id, last_imported_number=number))
        elif instance.number != state.last_imported_number:
            return False
        else:
            state.last_imported_number = number
        instance.number = number
        return True

    def _sync_rooms_and_aviability(self, datasets: Dict[str, list[Dict[str, Any]]], context: SyncContext) -> Dict[str, int]:
        auditories = datasets.get("auditories", [])
        equipment_rows = datasets.get("auditory_obround_count", [])
        room_codes: Dict[str, int] = {}
        self._add_existing_ids_to_code_map(RoomModel, room_codes)
        existing_rooms = {room.id: room for room in self.session.query(RoomModel).all()}
        room_by_aud_code = {code: existing_rooms[room_id] for code, room_id in room_codes.items()
                            if room_id in existing_rooms}
        if not auditories and not room_by_aud_code:
            if "auditory_obround_count" in datasets:
                self._replace_pending_room_equipment([(row, "room_missing") for row in equipment_rows])
            return {"missing_rooms": len(equipment_rows), "missing_equipment_types": 0, "invalid_values": 0}

        missing_buildings = 0
        missing_room_types = 0
        manual_conflicts = 0
        unrepresentable_room_attributes = 0
        for row in auditories:
            aud_code = self._code(row.get("AudCode"))
            if not aud_code:
                continue

            building_id = context.building_by_code.get(self._code(row.get("AudHousing")))
            room_type_id = context.room_type_by_code.get(self._code(row.get("AudTypeCode")))
            if building_id is None or room_type_id is None:
                missing_buildings += int(building_id is None)
                missing_room_types += int(room_type_id is None)
                continue

            room_number = self._text(row.get("AudNum")) or aud_code
            room_name = self._text(row.get("AudName")) or room_number or aud_code

            identity = ("building_id", "number")
            room = self._legacy_get_or_create(
                RoomModel, code=aud_code, identity_fields=identity, natural_fields=identity,
                values={
                    "building_id": building_id,
                    "room_type_id": room_type_id,
                    "name": room_name[:30],
                    "number": room_number[:20] if room_number else None,
                },
            )
            room_by_aud_code[aud_code] = room

            for source_column, readable in AUDITORY_AVIABILITY_COLUMNS.items():
                value = row.get(source_column)
                numeric_value = (self._room_voltage_value(value) if source_column == "AudVoltage"
                                 else self._availability_numeric_value(value))
                if numeric_value is None:
                    if value is not None and self._text(value):
                        unrepresentable_room_attributes += 1
                    continue

                aviability_id = context.aviability_by_name.get(readable)
                if aviability_id is None:
                    continue

                if not self._sync_room_availability(room_id=room.id, type_id=aviability_id,
                                                    name=readable, number=numeric_value):
                    manual_conflicts += 1

        missing_rooms = 0
        missing_equipment = 0
        invalid_values = 0
        conflicting_equipment_rows = 0
        pending = []
        source_values: Dict[Tuple[str, str], set[str]] = defaultdict(set)
        for row in equipment_rows:
            source_key = (self._code(row.get("AudCode")),
                          self._code(self._first_present(row, "OborudCode", "ObroundCode")))
            if all(source_key):
                source_values[source_key].add(self._code(self._first_present(row, "OborudCount", "ObroundCount")))
        conflicting_keys = {key for key, values in source_values.items() if len(values) > 1}
        for row in equipment_rows:
            aud_code = self._code(row.get("AudCode"))
            oborud_code = self._code(self._first_present(row, "OborudCode", "ObroundCode"))
            if (aud_code, oborud_code) in conflicting_keys:
                conflicting_equipment_rows += 1
                pending.append((row, "conflicting_source_values"))
                continue
            if not aud_code or aud_code not in room_by_aud_code:
                missing_rooms += 1
                pending.append((row, "room_missing"))
                continue

            aviability_id = context.aviability_by_oborud_code.get(oborud_code)
            if aviability_id is None:
                missing_equipment += 1
                pending.append((row, "equipment_type_missing"))
                continue
            raw_count = self._first_present(row, "OborudCount", "ObroundCount")
            numeric_value = None if self._invalid_nonnegative_integer(raw_count) else self._to_int(raw_count)
            if numeric_value is None:
                invalid_values += 1
                pending.append((row, "invalid_value"))
                continue
            aviability_name = context.aviability_name_by_id.get(aviability_id, oborud_code)

            if not self._sync_room_availability(room_id=room_by_aud_code[aud_code].id, type_id=aviability_id,
                                                name=aviability_name or oborud_code, number=numeric_value):
                manual_conflicts += 1
                pending.append((row, "manual_conflict"))

        if "auditory_obround_count" in datasets:
            self._replace_pending_room_equipment(pending)
        if missing_rooms or missing_equipment:
            logger.warning("Room equipment rows not linked: missing rooms=%s, missing equipment types=%s.",
                           missing_rooms, missing_equipment)
        return {"missing_rooms": missing_rooms, "missing_equipment_types": missing_equipment,
                "missing_buildings": missing_buildings, "missing_room_types": missing_room_types,
                "invalid_values": invalid_values, "manual_conflicts": manual_conflicts,
                "conflicting_equipment_rows": conflicting_equipment_rows,
                "unrepresentable_room_attributes": unrepresentable_room_attributes}

    def _teacher_conflict_summary(self, rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
        fields = ("PrepFioF", "PrepFioI", "PrepFioO", "PostCode", "UchStepCode", "UchZvanCode", "Sovm")
        values: Dict[Tuple[str, str], set[str]] = defaultdict(set)
        for row in rows:
            code = self._code(row.get("PrepCode"))
            if not code:
                continue
            for field in fields:
                value = (self._code(row.get(field)) if field in {"PostCode", "UchStepCode", "UchZvanCode", "Sovm"}
                         else self._text(row.get(field)))
                if value:
                    values[(code, field)].add(value)
        counts = {field: sum(1 for (code, key), variants in values.items() if key == field and len(variants) > 1)
                  for field in fields}
        return {"source_rows": len(rows), "conflicting_teacher_codes_by_field": counts}

    def _sync_teachers(self, datasets: Dict[str, list[Dict[str, Any]]], context: SyncContext) -> Dict[str, Any]:
        """Upsert teachers from Spr_Prep (columns: PrepCode, FIO, PostCode, UchStepCode, UchZvanCode, Sovm).

        Populates context.teacher_by_prep_code[PrepCode] → teacher DB id.
        Does NOT create teacher_on_kafedras rows — those come from _sync_teacher_on_kafedras.
        """
        teacher_rows = datasets.get("teachers", [])
        # Existing identities are required by the department and workload files
        # even when a teacher spreadsheet is not part of the current batch.
        for teacher in self.session.query(TeacherModel).filter(TeacherModel.prep_code.isnot(None)).all():
            context.teacher_by_prep_code.setdefault(str(teacher.prep_code), teacher.id)
        report = self._teacher_conflict_summary(teacher_rows)
        report["ambiguous_existing_names"] = 0
        if not teacher_rows:
            return report

        default_post = self._ensure_default_post()
        default_degree = self._ensure_default_degree()
        default_title = self._ensure_default_title()

        # Preload existing teachers by name and by prep_code for canonical lookups
        teachers_by_name: Dict[Tuple[str, str, str], list[TeacherModel]] = defaultdict(list)
        for t in self.session.query(TeacherModel).all():
            teachers_by_name[(self._text(t.last_name).lower(), self._text(t.first_name).lower(),
                              self._text(t.middle_name).lower())].append(t)
        for t in self.session.query(TeacherModel).filter(TeacherModel.prep_code.isnot(None)).all():
            context.teacher_by_prep_code.setdefault(str(t.prep_code), t.id)

        for row in teacher_rows:
            prep_code = self._code(row.get("PrepCode"))
            raw_last = self._text(row.get("PrepFioF"))
            raw_first = self._text(row.get("PrepFioI"))
            raw_middle = self._text(row.get("PrepFioO"))

            last_name = self._strip_brackets(raw_last)
            first_name = self._strip_brackets(raw_first)
            middle_name = self._strip_brackets(raw_middle)
            if not last_name:
                continue

            name_key = (last_name.lower(), first_name.lower(), middle_name.lower())
            post_id = context.post_by_code.get(self._code(row.get("PostCode")), default_post.id)
            # Spr_Prep: UchStepCode → academic_degree (учёная степень, e.g. к.т.н.)
            #           UchZvanCode → academic_title  (учёное звание,  e.g. доцент)
            degree_id = context.degree_by_code.get(self._code(row.get("UchStepCode")), default_degree.id)
            title_id = context.title_by_code.get(self._code(row.get("UchZvanCode")), default_title.id)
            sovmestitel = self._to_int(row.get("Sovm"))

            teacher = None
            if prep_code and prep_code in context.teacher_by_prep_code:
                teacher = self.session.get(TeacherModel, context.teacher_by_prep_code[prep_code])
            created = teacher is None
            if created:
                candidates = teachers_by_name.get(name_key, [])
                if len(candidates) > 1:
                    report["ambiguous_existing_names"] += 1
                    if not prep_code:
                        continue
                by_name = candidates[0] if len(candidates) == 1 else None
                # Names are not unique: never merge distinct legacy teacher codes.
                if by_name is not None and (not prep_code or not by_name.prep_code or by_name.prep_code == prep_code):
                    teacher = by_name

            if teacher is None:
                teacher = TeacherModel(
                    first_name=first_name[:50],
                    middle_name=middle_name[:50],
                    last_name=last_name[:50],
                    post_id=post_id,
                    academic_degree_id=degree_id,
                    academic_title_id=title_id,
                    sovmestitel=sovmestitel,
                )
                # attach prep_code when present
                if prep_code:
                    teacher.prep_code = prep_code
                self.session.add(teacher)
                self.session.flush()
                teachers_by_name[name_key].append(teacher)
            fields = {"last_name": last_name[:50], "first_name": first_name[:50] if first_name or created else None,
                      "middle_name": middle_name[:50] if middle_name or created else None,
                      "post_id": post_id if created or self._code(row.get("PostCode")) in context.post_by_code else None,
                      "academic_degree_id": degree_id if created or self._code(row.get("UchStepCode")) in context.degree_by_code else None,
                      "academic_title_id": title_id if created or self._code(row.get("UchZvanCode")) in context.title_by_code else None,
                      "sovmestitel": sovmestitel}
            self._apply_reference_fields(teacher, fields, created=created)

            if prep_code:
                # persist canonical bridge for use by other sync steps
                context.teacher_by_prep_code[prep_code] = teacher.id
                # ensure model stores the external code for future runs
                if getattr(teacher, "prep_code", None) != prep_code:
                    teacher.prep_code = prep_code

        return report

    def _sync_teacher_on_kafedras(self, datasets: Dict[str, list[Dict[str, Any]]], context: SyncContext) -> Dict[str, int]:
        """Build teacher_on_kafedras junction from Spr_Prep_Kaf.

        Spr_Prep_Kaf columns: KafCode, PrepCode, FIO, rang1code, rangcode, Sovmes, …
        PrepCode links to a teacher already created by _sync_teachers. For any PrepCode
        not yet in teacher_by_prep_code, the teacher is created from FIO + rank codes.
        Existing DB relations are always loaded to prevent duplicates.
        """
        # Always load existing relations so workload sync can use them even when
        # the junction file was not uploaded in this sync run.
        teacher_on_map: Dict[Tuple[int, int], TeacherOnKafedraModel] = {
            (r.teacher_id, r.kafedra_id): r for r in self.session.query(TeacherOnKafedraModel).all()
        }
        for rel_key, relation in teacher_on_map.items():
            context.teacher_on_kafedra_by_key[rel_key] = relation.id

        junction_rows = datasets.get("teacher_on_kafedras", [])
        if not junction_rows:
            return {"missing_departments": 0}

        default_post = self._ensure_default_post()
        default_degree = self._ensure_default_degree()
        default_title = self._ensure_default_title()
        missing_departments = 0
        ambiguous_existing_names = 0

        teachers_by_name: Dict[Tuple[str, str, str], list[TeacherModel]] = defaultdict(list)
        for t in self.session.query(TeacherModel).all():
            teachers_by_name[(self._text(t.last_name).lower(), self._text(t.first_name).lower(),
                              self._text(t.middle_name).lower())].append(t)

        for row in junction_rows:
            prep_code = self._code(row.get("PrepCode"))
            kafedra_id = context.kafedra_by_code.get(self._code(row.get("KafCode")))

            # Resolve teacher: PrepCode bridge first, then name lookup, then create.
            teacher_id = context.teacher_by_prep_code.get(prep_code) if prep_code else None

            if teacher_id is None:
                raw_last = self._text(row.get("PrepFioF"))
                raw_first = self._text(row.get("PrepFioI"))
                raw_middle = self._text(row.get("PrepFioO"))
                last_name = self._strip_brackets(raw_last)
                first_name = self._strip_brackets(raw_first)
                middle_name = self._strip_brackets(raw_middle)

                if not last_name:
                    continue

                name_key = (last_name.lower(), first_name.lower(), middle_name.lower())
                candidates = teachers_by_name.get(name_key, [])
                if len(candidates) > 1:
                    ambiguous_existing_names += 1
                    if not prep_code:
                        continue
                teacher = candidates[0] if len(candidates) == 1 else None
                if teacher is not None and prep_code and teacher.prep_code and teacher.prep_code != prep_code:
                    teacher = None
                if teacher is None:
                    post_id = context.post_by_code.get(self._code(row.get("PostCode")), default_post.id)
                    # rang1code is a numeric UchStepCode → resolves academic_degree (степень).
                    # rangcode is a free-text abbreviation ("д.т.н." etc.), not a numeric key,
                    # so it cannot resolve title_by_code. Leave title as default here —
                    # authoritative degree/title come from Spr_Prep via _sync_teachers,
                    # which always runs before this method. This fallback only creates
                    # teachers who appear in Spr_Prep_Kaf but are absent from Spr_Prep.
                    degree_id = context.degree_by_code.get(self._code(row.get("rang1code")), default_degree.id)
                    title_id = default_title.id
                    sovmestitel = self._to_int(row.get("Sovmes"))
                    teacher = TeacherModel(
                        first_name=first_name[:50],
                        middle_name=middle_name[:50],
                        last_name=last_name[:50],
                        post_id=post_id,
                        academic_degree_id=degree_id,
                        academic_title_id=title_id,
                        sovmestitel=sovmestitel,
                    )
                    if prep_code:
                        teacher.prep_code = prep_code
                    self.session.add(teacher)
                    self.session.flush()
                    teachers_by_name[name_key].append(teacher)

                teacher_id = teacher.id
                if prep_code:
                    context.teacher_by_prep_code[prep_code] = teacher_id

            if kafedra_id is None:
                missing_departments += 1
                continue

            pochasovoy = 1 if self._contains_hourly_mark(
                self._text(row.get("PrepFioF")) or ""
            ) else 0

            relation_key = (teacher_id, kafedra_id)
            relation = teacher_on_map.get(relation_key)
            if relation is None:
                relation = TeacherOnKafedraModel(
                    teacher_id=teacher_id,
                    kafedra_id=kafedra_id,
                    pochasovoy=pochasovoy,
                )
                self.session.add(relation)
                self.session.flush()
                self._apply_reference_fields(relation, {"pochasovoy": pochasovoy}, created=True)
                teacher_on_map[relation_key] = relation
            elif pochasovoy:
                self._apply_reference_fields(relation, {"pochasovoy": 1}, created=False)

            context.teacher_on_kafedra_by_key[relation_key] = relation.id

        return {"missing_departments": missing_departments, "ambiguous_existing_names": ambiguous_existing_names}

    @staticmethod
    def _register_speciality_name(context: SyncContext, name: str, speciality_id: int) -> None:
        if not hasattr(context, "ambiguous_speciality_names"):
            context.ambiguous_speciality_names = set()
        if name in context.ambiguous_speciality_names:
            return
        previous = context.speciality_id_by_name.get(name)
        if previous is not None and previous != speciality_id:
            context.speciality_id_by_name.pop(name, None)
            context.ambiguous_speciality_names.add(name)
        else:
            context.speciality_id_by_name[name] = speciality_id

    def _sync_specialities(self, datasets: Dict[str, list[Dict[str, Any]]], context: SyncContext) -> Dict[str, int]:
        """Upsert specialities from Spr_Spec rows into the `specialities` table.

        Duration defaults to 4 years; it is updated from SpSrokOb in Spr_Sp_Spec
        by _build_spcode_bridge if that dataset is present.
        """
        speciality_rows = datasets.get("spacialities") or datasets.get("specialities") or []
        sp_sp_spec_rows = datasets.get("sp_sp_spec", [])

        # Build a helper: SpecCode → SpSrokOb (duration) from Spr_Sp_Spec.
        duration_by_spec_code: Dict[str, int] = {}
        for row in sp_sp_spec_rows:
            spec_code = self._code(row.get("SpecCode"))
            duration = self._to_int(row.get("SpSrokOb"))
            if spec_code and duration:
                duration_by_spec_code[spec_code] = duration

        result: Dict[str, int] = {}
        invalid_rows = missing_faculty_rows = 0
        for row in speciality_rows:
            spec_code = self._code(row.get("SpecCode"))
            name = self._text(row.get("SpecNameS"))
            if not spec_code or not name:
                invalid_rows += 1
                continue
            faculty_id = context.faculty_by_code.get(self._code(row.get("FacCode")))
            if faculty_id is None:
                missing_faculty_rows += 1
                continue
            duration = duration_by_spec_code.get(spec_code, 4)  # default 4 years

            speciality = self._legacy_get_or_create(
                SpecialityModel, code=spec_code, identity_fields=("name", "faculty_id"),
                values={"name": name, "faculty_id": faculty_id, "duration_of_study": duration, "legacy_placeholder": False},
            )

            result[spec_code] = speciality.id
            context.speciality_by_spec_code[spec_code] = speciality.id
            self._register_speciality_name(context, speciality.name, speciality.id)
            context.speciality_duration_by_id[speciality.id] = speciality.duration_of_study

        # Previously verified mappings remain usable even when the original
        # reference upload is no longer in the current dataset.
        for (entity_type, code), mapping in self._legacy_entity_cache().items():
            if entity_type != SpecialityModel.__tablename__:
                continue
            existing = self.session.get(SpecialityModel, mapping.entity_id)
            if existing is None:
                continue
            context.speciality_by_spec_code.setdefault(code, existing.id)
            context.speciality_duration_by_id.setdefault(existing.id, existing.duration_of_study)
            if existing.legacy_placeholder:
                context.placeholder_speciality_codes.add(code)
            else:
                self._register_speciality_name(context, existing.name, existing.id)

        # Only synthesize a labelled placeholder when the source contains an
        # explicit SpecCode→SpCode→faculty chain. Never overwrite an unrelated
        # pre-existing ID, and never assign a plan name to an unknown speciality.
        plan_faculties = {
            self._code(row.get("SpCode")): context.faculty_by_code.get(self._code(row.get("FacCode")))
            for row in datasets.get("sp_plans", [])
        }
        source_spec_codes = {self._code(row.get("SpecCode")) for row in speciality_rows}
        candidates: Dict[str, list[tuple[int, int]]] = defaultdict(list)
        for row in sp_sp_spec_rows:
            code = self._code(row.get("SpecCode"))
            faculty_id = plan_faculties.get(self._code(row.get("SpCode")))
            duration = self._to_int(row.get("SpSrokOb"))
            if code and code not in source_spec_codes and faculty_id is not None:
                candidates[code].append((faculty_id, duration if duration and duration > 0 else 4))
        for code, links in candidates.items():
            faculties = {faculty for faculty, _ in links}
            if not re.fullmatch(r"[0-9]+", code) or int(code) <= 0 or len(faculties) != 1:
                continue
            if code in context.speciality_by_spec_code and code not in context.placeholder_speciality_codes:
                continue
            faculty_id = next(iter(faculties))
            duration = max(years for _, years in links)
            speciality = self._legacy_get_or_create(
                SpecialityModel, code=code, identity_fields=("name", "faculty_id"),
                values={"name": f"Неизвестная специальность (код {code})", "faculty_id": faculty_id,
                        "duration_of_study": duration, "legacy_placeholder": True},
            )
            context.speciality_by_spec_code[code] = speciality.id
            context.speciality_duration_by_id[speciality.id] = duration
            context.placeholder_speciality_codes.add(code)

        self.session.flush()
        return {"source_rows": len(speciality_rows), "invalid_rows": invalid_rows,
                "ambiguous_names": len(getattr(context, "ambiguous_speciality_names", set())),
                "missing_faculty_rows": missing_faculty_rows}

    def _build_spcode_bridge(self, datasets: Dict[str, list[Dict[str, Any]]], context: SyncContext) -> Dict[str, Any]:
        """Build the SpCode → (speciality_id, admission_year) bridge from Spr_Sp_Spec.

        SpCode is the primary key of Spr_Sp_Spec linking hours files to a
        specific speciality+admission-year cohort. UchGod is the admission year.
        CntSemPlan (total semesters in the study plan) is captured per cohort
        and stored in context.cnt_sem_plan_by_cohort — used by _provision_all_semesters_for_group.
        """
        sp_sp_spec_rows = datasets.get("sp_sp_spec", [])
        missing_specialities: set[str] = set()
        missing_speciality_rows = 0
        for row in sp_sp_spec_rows:
            sp_code = self._code(row.get("SpCode"))
            spec_code = self._code(row.get("SpecCode"))
            uch_god = self._to_int(row.get("UchGod"))
            if not sp_code or not spec_code or not uch_god:
                continue
            speciality_id = context.speciality_by_spec_code.get(spec_code)
            if speciality_id is None:
                missing_specialities.add(spec_code)
                missing_speciality_rows += 1
                continue
            if (self._to_int(row.get("CntGrup")) or 0) > 1:
                ambiguous = getattr(context, "ambiguous_cohorts", None)
                if isinstance(ambiguous, set):
                    ambiguous.add((speciality_id, uch_god))
            bridge_key = (sp_code, uch_god)
            specialities = context.spcode_bridge.setdefault(bridge_key, [])
            if speciality_id not in specialities:
                specialities.append(speciality_id)

            cnt_sem_plan = self._to_int(row.get("CntSemPlan"))
            if cnt_sem_plan and cnt_sem_plan > 0:
                cohort_key = (speciality_id, uch_god)
                existing = context.cnt_sem_plan_by_cohort.get(cohort_key, 0)
                context.cnt_sem_plan_by_cohort[cohort_key] = max(existing, cnt_sem_plan)

        if missing_specialities:
            logger.warning("Plan links reference %s missing speciality codes: %s",
                           len(missing_specialities), sorted(missing_specialities))
        return {"missing_speciality_rows": missing_speciality_rows,
                "missing_speciality_codes": sorted(missing_specialities),
                "placeholder_speciality_codes": sorted(getattr(context, "placeholder_speciality_codes", set()))}

    def _sync_student_groups(self, datasets: Dict[str, list[Dict[str, Any]]], context: SyncContext) -> Dict[str, int]:
        """Upsert student_groups as (speciality_id, year_of_admission) from the SpCode bridge.

        One DB row per unique (speciality, admission year) cohort.
        The group-number suffix (e.g. "1" in "ГИ-21") is intentionally dropped —
        the current schema has no group-number column.

        After upserting each group, pre-generate the full study-lifetime of
        semesters + student_group_semesters so the scheduler can operate on any
        semester without waiting for the hours/distribution files to be uploaded.
        """
        seen: set[Tuple[int, int]] = set()
        source_identities: Dict[Tuple[int, int], set[str]] = defaultdict(set)
        for row in datasets.get("student_groups", []):
            speciality_id = context.speciality_by_spec_code.get(self._code(row.get("SpecCode")))
            admission_year = self._to_int(row.get("GodBeg"))
            group_code = self._code(row.get("IdGrup"))
            if speciality_id and admission_year and group_code:
                source_identities[(speciality_id, admission_year)].add(group_code)
        ambiguous = getattr(context, "ambiguous_cohorts", None)
        database_groups: Dict[Tuple[int, int], set[int]] = defaultdict(set)
        for group in self.session.query(StudentGroupModel).all():
            if group.year_of_admission:
                database_groups[(group.speciality_id, group.year_of_admission.year)].add(group.id)
        database_ambiguous = {key for key, ids in database_groups.items() if len(ids) > 1}
        if isinstance(ambiguous, set):
            ambiguous.update(key for key, group_codes in source_identities.items() if len(group_codes) > 1)
            ambiguous.update(database_ambiguous)
        cohorts = [(speciality_id, year)
                   for (_, year), specialities in context.spcode_bridge.items()
                   for speciality_id in specialities]
        for row in datasets.get("student_groups", []):
            speciality_id = context.speciality_by_spec_code.get(self._code(row.get("SpecCode")))
            admission_year = self._to_int(row.get("GodBeg"))
            if speciality_id and admission_year and 1900 <= admission_year <= 9990:
                cohorts.append((speciality_id, admission_year))
        for speciality_id, admission_year in cohorts:
            key = (speciality_id, admission_year)
            if key in seen:
                continue
            seen.add(key)
            admission_date = date(admission_year, 9, 1)
            group = self._get_or_create(
                StudentGroupModel,
                lookup={"speciality_id": speciality_id, "year_of_admission": admission_date},
                values={"speciality_id": speciality_id, "year_of_admission": admission_date},
            )
            context.group_by_speciality_and_year[key] = group

            duration = context.speciality_duration_by_id.get(speciality_id, 4)
            cnt_sem_plan = context.cnt_sem_plan_by_cohort.get(key)
            self._provision_all_semesters_for_group(group, duration, cnt_sem_plan=cnt_sem_plan)

        # Load any pre-existing groups not covered by the current bridge file.
        for group in self.session.query(StudentGroupModel).all():
            key = (group.speciality_id, group.year_of_admission.year if group.year_of_admission else 0)
            context.group_by_speciality_and_year.setdefault(key, group)
            # Provision for pre-existing groups too (idempotent — _get_or_create handles duplicates).
            if key not in seen:
                duration = context.speciality_duration_by_id.get(group.speciality_id, 4)
                cnt_sem_plan = context.cnt_sem_plan_by_cohort.get(key)
                self._provision_all_semesters_for_group(group, duration, cnt_sem_plan=cnt_sem_plan)

        source_rows = datasets.get("student_groups", [])
        identities: Dict[Tuple[str, str], set[str]] = defaultdict(set)
        existing = {entry.legacy_id: entry for entry in self.session.query(LegacyStudentGroupModel).all()}
        source_file = self.file_repo.get_latest_processed_by_title("student_groups") if source_rows else None
        unresolved_groups = 0
        for row in source_rows:
            group_code = self._code(row.get("IdGrup"))
            speciality_code = self._code(row.get("SpecCode"))
            admission_year = self._to_int(row.get("GodBeg"))
            key = (speciality_code, self._code(row.get("GodBeg")))
            if not group_code:
                continue
            if all(key):
                identities[key].add(group_code)
            speciality_id = context.speciality_by_spec_code.get(speciality_code)
            group = context.group_by_speciality_and_year.get((speciality_id, admission_year))
            if (speciality_id, admission_year) in database_ambiguous:
                group = None
            if group is None:
                unresolved_groups += 1
            data = {str(k): _json_cell(v) for k, v in row.items() if k != "__excel_processor_row_number__"}
            values = {"group_id": group.id if group is not None else None,
                      "source_file_id": source_file.id if source_file else None,
                      "source_row_number": row.get("__excel_processor_row_number__"),
                      "speciality_code": speciality_code or None,
                      "admission_year": admission_year, "source_data": data}
            entry = existing.get(group_code)
            if entry is None:
                entry = LegacyStudentGroupModel(legacy_id=group_code, **values)
                self.session.add(entry)
                existing[group_code] = entry
            else:
                for field, value in values.items():
                    if field == "group_id" and value is None and entry.group_id is not None:
                        # Preserve an existing link for later review; it may
                        # have been established outside this import.
                        continue
                    setattr(entry, field, value)
        self.session.flush()
        return {"source_rows": len(source_rows),
                "distinct_legacy_group_ids": len({code for values in identities.values() for code in values}),
                "unresolved_legacy_group_ids": unresolved_groups,
                "database_ambiguous_cohorts": len(database_ambiguous),
                "cohorts_with_multiple_legacy_group_ids": sum(len(values) > 1 for values in identities.values()),
                "ambiguous_cohorts": len(ambiguous) if isinstance(ambiguous, set) else 0}

    def _provision_all_semesters_for_group(
        self,
        group: StudentGroupModel,
        duration_of_study: int,
        cnt_sem_plan: Optional[int] = None,
    ) -> None:
        """Pre-generate semesters + student_group_semesters for a group's full study lifetime.

        Uses cnt_sem_plan (from CntSemPlan in Spr_Sp_Spec) as the total semester count when
        available; falls back to duration_of_study × 2. Idempotent via _get_or_create.

        semester index i  →  year_offset = i // 2, number = (i % 2) + 1
        e.g. i=0 → year+0 sem1, i=1 → year+0 sem2, i=2 → year+1 sem1, …
        """
        if not group.year_of_admission or not duration_of_study:
            return
        admission_year = group.year_of_admission.year
        total_semesters = cnt_sem_plan if cnt_sem_plan else (duration_of_study or 4) * 2
        for i in range(total_semesters):
            year_offset = i // 2
            number = (i % 2) + 1
            start_year = admission_year + year_offset
            end_year = start_year + 1
            semester = self._get_or_create(
                SemesterModel,
                lookup={"start_year": start_year, "end_year": end_year, "number": number},
                values={"start_year": start_year, "end_year": end_year, "number": number},
            )
            existing = self.session.query(StudentGroupSemesterModel).filter_by(
                group_id=group.id, semester_id=semester.id
            ).first()
            if existing is not None:
                continue
            group_semester = self._get_or_create(
                StudentGroupSemesterModel,
                lookup={"group_id": group.id, "semester_id": semester.id},
                values={
                    "group_id": group.id,
                    "semester_id": semester.id,
                    "duration": 18,   # weeks-per-semester, overridden from CountWeek during load sync
                    "students_now": LAB_SPLIT_THRESHOLD,
                    },
                )
            self._apply_reference_fields(group_semester, {"duration": 18}, created=True)
        self.session.flush()

    # ------------------------------------------------------------------
    # Semester-scoped load sync (new logic)
    # ------------------------------------------------------------------

    @staticmethod
    def _semester_relative_semestr(*, start_year: int, admission_year: int, number: int) -> int:
        """Return the relative semester number for the given admission year and target semester.

        Example: target = (number=2, start_year=2025), admission_year=2023
          → relative = (2025 - 2023)*2 + 2 = 6
          → course   = (2025 - 2023) + 1 = 3
        """
        return (start_year - admission_year) * 2 + number

    @staticmethod
    def _course_from_semester(*, start_year: int, admission_year: int) -> int:
        """Return the course (year of study) for the given admission year and academic year."""
        return (start_year - admission_year) + 1

    @staticmethod
    def _admission_year_from_course(*, start_year: int, course: int) -> int:
        """Inverse of _course_from_semester: derive admission year from course + target year."""
        # Allow non-integer course values defensively; floor fractional courses.
        try:
            c = int(math.floor(float(course)))
        except Exception:
            c = int(course)
        return start_year - (c - 1)

    def _resolve_target_semester(self, semester_id: int) -> Optional[SemesterModel]:
        return self.session.get(SemesterModel, semester_id)

    def _reset_semester_scope(self, target: SemesterModel) -> None:
        """Reset only the load data (curriculum_streams and their cascade) for the target semester.

        student_group_semesters are intentionally PRESERVED — they were pre-generated for the
        group's full study lifetime in _sync_student_groups and must survive re-imports so the
        scheduler can always see all semesters for a group.

        ON DELETE CASCADE on curriculum_streams removes:
          curriculum_streams
            → study_load_requirements (via stream_id)
              → teaching_assignments (via load_requirement_id)
        Other semesters are untouched.
        """
        gs_ids = [
            gs.id for gs in
            self.session.query(StudentGroupSemesterModel)
            .filter_by(semester_id=target.id).all()
        ]
        if gs_ids:
            self.session.query(CurriculumStreamModel).filter(
                CurriculumStreamModel.group_semester_id.in_(gs_ids)
            ).delete(synchronize_session="fetch")
        self.session.flush()
        logger.info(
            "Reset load scope for semester_id=%s (number=%s %s/%s): "
            "deleted curriculum_streams for %s group-semesters.",
            target.id, target.number, target.start_year, target.end_year, len(gs_ids),
        )

    def _resolve_activity_type(self, kind: str, context: SyncContext) -> Optional[int]:
        """Resolve or create an activity_type for the given internal kind (LECT/LAB/PRACT).

        Matching strategy (per plan):
        1. Lookup by normalised short_name keyword in existing activity_types.
        2. If not found, auto-create a canonical record.
        """
        # Use the explicit code/short-name crosswalk built from Vid_TipZan.
        # A substring such as "пр" also occurs in "курсовой проект" and is
        # not sufficient evidence for a practical-lesson activity.
        mapped = context.activity_by_short.get(kind)
        if mapped is not None:
            return mapped
        keywords = ACTIVITY_NAME_KEYWORDS.get(kind, ())
        for row in self.session.query(ActivityTypeModel).all():
            sn = (row.short_name or "").lower()
            nm = (row.name or "").lower()
            for kw in keywords:
                if kw in sn or kw in nm:
                    return row.id

        # Auto-create canonical entry.
        canonical = ACTIVITY_CANONICAL_NAMES.get(kind)
        if canonical is None:
            return None
        name, short_name = canonical
        entry = self._get_or_create(
            ActivityTypeModel,
            lookup={"short_name": short_name},
            values={"name": name, "short_name": short_name},
        )
        return entry.id

    def _merge_hours_rows(self, rows: Sequence[Dict[str, Any]], *, ambiguous: Optional[list[Dict[str, Any]]] = None, conflicts: Optional[list[Dict[str, Any]]] = None) -> list[Dict[str, Any]]:
        """Collapse repetitions of one plan discipline while keeping its longest period.

        Legacy exports repeat identical plan hours for each VidObCode/CountWeek.
        DisNum distinguishes independent plan disciplines with the same subject.
        Upload order determines which version wins; rows without provenance keep
        their input order. Overlapping rows without DisNum are held for review.
        """
        keys = ("GodBeg", "SpCode", "Semestr", "DisCode", "KafCode", "DisNum")
        merged: Dict[tuple, Dict[str, Any]] = {}
        ordered = sorted(rows, key=lambda row: row.get("__excel_processor_source_order__", ("", 0)), reverse=True)
        identified = {tuple(self._code(row.get(col)) for col in keys[:-1])
                      for row in ordered if self._code(row.get("DisNum"))}
        for row in ordered:
            key = tuple(self._code(row.get(col)) for col in keys)
            if not key[-1] and key[:-1] in identified:
                if ambiguous is not None:
                    ambiguous.append(row)
                continue
            existing = merged.get(key)
            if existing is None:
                merged[key] = dict(row)
                continue
            if row.get("__excel_processor_source_order__") != existing.get("__excel_processor_source_order__"):
                continue
            weeks = self._to_int(row.get("CountWeek")) or 0
            if weeks > (self._to_int(existing.get("CountWeek")) or 0):
                existing["CountWeek"] = weeks
        # A requirement may sum several DisNum records. Never replace that
        # total with a partial sum when one of those records is contradictory.
        blocked = {key[:-1] for key, row in merged.items() if row.get("__excel_processor_hours_conflict__")}
        if conflicts is not None:
            conflicts.extend(row for key, row in merged.items() if row.get("__excel_processor_hours_conflict__"))
        return [row for key, row in merged.items() if key[:-1] not in blocked]

    def _apply_imported_hours(self, requirement: StudyLoadRequirementModel, hours: int, *, created: bool) -> bool:
        """Update only a value that still matches the last importer-written value."""
        state = self.session.get(ImportedLoadStateModel, requirement.id)
        if state is None:
            if not created and requirement.hours_assigned != hours:
                return False
            state = ImportedLoadStateModel(requirement_id=requirement.id, last_imported_hours=hours)
            self.session.add(state)
        elif requirement.hours_assigned != state.last_imported_hours:
            return False
        else:
            state.last_imported_hours = hours
        requirement.hours_assigned = hours
        return True

    @staticmethod
    def _invalid_nonnegative_integer(value: Any) -> bool:
        if value is None or (isinstance(value, str) and not value.strip()):
            return False
        if isinstance(value, bool):
            return True
        try:
            number = Decimal(str(value).strip().replace(",", "."))
            return not number.is_finite() or number < 0 or number != number.to_integral_value()
        except (InvalidOperation, ValueError):
            return True

    def _sync_load_from_hours(
        self,
        datasets: Dict[str, list[Dict[str, Any]]],
        context: SyncContext,
        target: SemesterModel,
    ) -> Dict[str, Any]:
        """Build curriculum streams + study load requirements from the canonical hours files.

        One study_load_requirement per (stream, activity_type). hours_assigned = ChLect/ChLab/ChPract.
        Only rows whose relative Semestr matches the target semester are processed.
        """
        ambiguous_plan_rows: list[Dict[str, Any]] = []
        conflicting_plan_rows: list[Dict[str, Any]] = []
        hours_rows = self._merge_hours_rows(
            datasets.get("hours_cohort", []) + datasets.get("hours", []), ambiguous=ambiguous_plan_rows,
            conflicts=conflicting_plan_rows,
        )
        def relevant(rows: list[Dict[str, Any]]) -> list[Dict[str, Any]]:
            return [
                row for row in rows
                if self._to_int(row.get("GodBeg")) is not None
                and self._to_int(row.get("Semestr")) == self._semester_relative_semestr(
                    start_year=target.start_year, admission_year=self._to_int(row.get("GodBeg")), number=target.number
                )
            ]
        ambiguous_plan_rows = relevant(ambiguous_plan_rows)
        conflicting_plan_rows = relevant(conflicting_plan_rows)
        invalid_hours_rows = relevant([
            row for row in hours_rows
            if any(self._invalid_nonnegative_integer(self._first_present(row, *columns))
                   for columns in HOURS_ACTIVITY_COLUMNS.values())
        ])
        ambiguous_plan_count = len(ambiguous_plan_rows)
        conflicting_plan_count = len(conflicting_plan_rows)
        invalid_hours_count = len(invalid_hours_rows)
        def examples(rows: list[Dict[str, Any]]) -> list[Dict[str, Any]]:
            return [{"file_id": row.get("__excel_processor_source_order__", ("", None))[1],
                     "row_number": row.get("__excel_processor_row_number__"),
                     "plan_code": self._code(row.get("SpCode")),
                     "subject_code": self._code(row.get("DisCode")),
                     "discipline_number": self._code(row.get("DisNum"))}
                    for row in rows[:20]]
        review_examples = {"ambiguous_plan_rows": examples(ambiguous_plan_rows),
                           "conflicting_plan_rows": examples(conflicting_plan_rows),
                           "invalid_hours_rows": examples(invalid_hours_rows)}

        if conflicting_plan_count or invalid_hours_count:
            # Multiple plans can contribute to one requirement, so applying a
            # partial sum could overwrite a correct existing value. Retry this
            # semester when a consistent newer source is uploaded.
            return {"reason": "conflicting_hours_rows" if conflicting_plan_count else "invalid_hours_rows",
                    "ambiguous_plan_rows": ambiguous_plan_count, "conflicting_plan_rows": conflicting_plan_count,
                    "invalid_hours_rows": invalid_hours_count, "review_examples": review_examples}

        if not hours_rows:
            logger.warning("No 'hours_cohort' or 'hours' dataset found — load sync skipped.")
            return {"reason": "no_hours_rows", "ambiguous_plan_rows": ambiguous_plan_count,
                    "conflicting_plan_rows": conflicting_plan_count, "review_examples": review_examples}

        # Pre-resolve activity type IDs once.
        activity_ids: Dict[str, Optional[int]] = {
            kind: self._resolve_activity_type(kind, context)
            for kind in HOURS_ACTIVITY_COLUMNS
        }

        # (group_semester_id, subject_id, kafedra_id, course) → CurriculumStreamModel
        stream_cache: Dict[Tuple[int, int, int, int], CurriculumStreamModel] = {}
        # (stream_id, activity_type_id, split_strategy) → StudyLoadRequirementModel
        requirement_cache: Dict[Tuple[int, int, str], StudyLoadRequirementModel] = {}
        desired_hours: Dict[Tuple[int, int, str], int] = defaultdict(int)
        created_requirements: set[int] = set()

        processed = skipped_no_bridge = skipped_no_hours = skipped_no_subject = skipped_no_department = skipped_ambiguous = invalid = 0
        missing_sp_codes: set[str] = set()

        expanded_rows = []
        for row in hours_rows:
            bridge_key = (self._code(row.get("SpCode")), self._to_int(row.get("GodBeg")))
            specialities = context.spcode_bridge.get(bridge_key, [])
            if not specialities:
                expanded_rows.append((row, None))
            else:
                expanded_rows.extend((row, speciality_id) for speciality_id in specialities)

        for row, speciality_id in expanded_rows:
            admission_year = self._to_int(row.get("GodBeg"))
            sp_code = self._code(row.get("SpCode"))
            relative_semestr = self._to_int(row.get("Semestr"))
            if not admission_year or not sp_code or relative_semestr is None:
                invalid += 1
                continue

            # Filter to the target semester only.
            expected = self._semester_relative_semestr(
                start_year=target.start_year,
                admission_year=admission_year,
                number=target.number,
            )
            if relative_semestr != expected:
                continue

            if speciality_id is None:
                skipped_no_bridge += 1
                if sp_code:
                    missing_sp_codes.add(sp_code)
                continue

            bridge_year = admission_year
            cohort_key = (speciality_id, bridge_year)
            if cohort_key in getattr(context, "ambiguous_cohorts", set()):
                skipped_ambiguous += 1
                continue
            group = context.group_by_speciality_and_year.get(cohort_key)
            if group is None:
                # Group not in context yet — create it and provision semesters.
                admission_date = date(bridge_year, 9, 1)
                group = self._get_or_create(
                    StudentGroupModel,
                    lookup={"speciality_id": speciality_id, "year_of_admission": admission_date},
                    values={"speciality_id": speciality_id, "year_of_admission": admission_date},
                )
                context.group_by_speciality_and_year[cohort_key] = group
                duration = context.speciality_duration_by_id.get(speciality_id, 4)
                cnt_sem_plan = context.cnt_sem_plan_by_cohort.get(cohort_key)
                self._provision_all_semesters_for_group(group, duration, cnt_sem_plan=cnt_sem_plan)
                logger.info(
                    "Auto-created student group for speciality_id=%s admission_year=%s.",
                    speciality_id, bridge_year,
                )

            # Get or create the group-semester pivot; update duration from CountWeek.
            count_week = self._to_int(row.get("CountWeek"))
            gs = self.session.query(StudentGroupSemesterModel).filter_by(
                group_id=group.id, semester_id=target.id
            ).first()
            if gs is None:
                gs = self._get_or_create(
                    StudentGroupSemesterModel,
                    lookup={"group_id": group.id, "semester_id": target.id},
                    values={"group_id": group.id, "semester_id": target.id, "duration": 18, "students_now": LAB_SPLIT_THRESHOLD},
                )
                self._apply_reference_fields(gs, {"duration": 18}, created=True)
            if count_week and count_week > (gs.duration or 0):
                self._apply_reference_fields(gs, {"duration": count_week}, created=False)

            subject_id = context.subject_by_code.get(self._code(row.get("DisCode")))
            if subject_id is None:
                skipped_no_subject += 1
                continue

            kafedra_id = context.kafedra_by_code.get(self._code(row.get("KafCode")))
            if kafedra_id is None:
                skipped_no_department += 1
                continue
            course = self._course_from_semester(
                start_year=target.start_year, admission_year=admission_year
            )

            stream_key = (gs.id, subject_id, kafedra_id, course)
            stream = stream_cache.get(stream_key)
            if stream is None:
                stream = self._get_or_create(
                    CurriculumStreamModel,
                    lookup={"group_semester_id": gs.id, "subject_id": subject_id,
                            "kafedra_id": kafedra_id, "course": course},
                    values={"group_semester_id": gs.id, "subject_id": subject_id,
                            "kafedra_id": kafedra_id, "course": course},
                )
                stream_cache[stream_key] = stream

            row_has_hours = False
            for kind, columns in HOURS_ACTIVITY_COLUMNS.items():
                hours = self._to_int(self._first_present(row, *columns))
                if hours is None or hours < 0:
                    continue
                if hours > 0:
                    row_has_hours = True

                activity_type_id = activity_ids.get(kind)
                if activity_type_id is None:
                    continue

                split_strategy = "SEPARATE" if kind == "LAB" and (gs.students_now or 0) >= LAB_SPLIT_THRESHOLD else "TOGETHER"
                req_key = (stream.id, activity_type_id, split_strategy)
                req = requirement_cache.get(req_key)
                if req is None:
                    req = self.session.query(StudyLoadRequirementModel).filter_by(
                        stream_id=stream.id, activity_type_id=activity_type_id,
                        split_strategy=split_strategy,
                    ).first()
                    if req is None:
                        # A changed default must not duplicate or override an existing
                        # requirement with a different, possibly manual split strategy.
                        existing = self.session.query(StudyLoadRequirementModel).filter_by(
                            stream_id=stream.id, activity_type_id=activity_type_id,
                        ).all()
                        if len(existing) == 1:
                            req = existing[0]
                            req_key = (stream.id, activity_type_id, req.split_strategy)
                    if req is None and hours == 0:
                        continue
                    if req is None:
                        req = StudyLoadRequirementModel(
                            stream_id=stream.id, activity_type_id=activity_type_id,
                            hours_per_event=2, requires_consecutive_pairs=False,
                            split_strategy=split_strategy, hours_assigned=None,
                        )
                        self.session.add(req)
                        self.session.flush()
                        created_requirements.add(req.id)
                    requirement_cache[req_key] = req
                # hours_assigned is the budget for EACH subgroup. The scheduler
                # generates that budget independently for subgroup 1 and 2.
                desired_hours[req_key] += hours

            if not row_has_hours:
                skipped_no_hours += 1
            else:
                processed += 1

        manual_conflicts = 0
        for key, hours in desired_hours.items():
            requirement = requirement_cache[key]
            if not self._apply_imported_hours(requirement, hours, created=requirement.id in created_requirements):
                manual_conflicts += 1
        if manual_conflicts:
            logger.warning("Preserved %s workload values changed or created outside the importer.", manual_conflicts)

        logger.info(
            "Load sync: processed=%s, skipped(no_bridge=%s, no_hours=%s).",
            processed, skipped_no_bridge, skipped_no_hours,
        )
        if missing_sp_codes:
            logger.warning(
                "The following SpCode values (%s) were found in the hours files but have no "
                "entry in Spr_Sp_Spec — the corresponding rows were skipped. "
                "Upload an updated Spr_Sp_Spec file to resolve them: %s",
                len(missing_sp_codes),
                sorted(missing_sp_codes),
            )

        return {"processed": processed, "missing_plan_link": skipped_no_bridge,
                "missing_subject": skipped_no_subject, "missing_department": skipped_no_department, "ambiguous_plan_rows": ambiguous_plan_count, "conflicting_plan_rows": conflicting_plan_count, "review_examples": review_examples, "no_hours": skipped_no_hours,
                "ambiguous_group": skipped_ambiguous, "manual_conflicts": manual_conflicts, "invalid_keys": invalid, "missing_plan_codes": sorted(missing_sp_codes)}

    @staticmethod
    def _workload_activity_kinds(row: Dict[str, Any]) -> set[str]:
        columns = {"LECT": "Sum_ChLect", "PRACT": "Sum_ChPract", "LAB": "Sum_Chlab"}
        result = set()
        for kind, column in columns.items():
            try:
                if float(str(row.get(column) or "0").replace(",", ".")) > 0:
                    result.add(kind)
            except (TypeError, ValueError):
                continue
        return result

    @staticmethod
    def _unsupported_workload_columns(row: Dict[str, Any]) -> list[str]:
        """Keep other nonzero workload components visible even on mixed rows."""
        supported = {"sum_chlect", "sum_chpract", "sum_chlab"}
        result = []
        for column, value in row.items():
            if not column.lower().startswith("sum_") or column.lower() in supported:
                continue
            try:
                if float(str(value or "0").replace(",", ".")) != 0:
                    result.append(column)
            except (TypeError, ValueError):
                if value is not None and str(value).strip():
                    result.append(column)
        return sorted(result)

    def _distribution_subject_codes(self, value: Any) -> list[str]:
        """Read one legacy code or an explicitly delimited list of codes."""
        raw = self._text(value)
        if not raw:
            return []
        if re.fullmatch(r"\d+(?:[\s,;/]+\d+)+", raw):
            return list(dict.fromkeys(re.split(r"[\s,;/]+", raw)))
        return [self._code(value)]

    def _replace_pending_assignments(self, semester_id: int, pending: list[Dict[str, Any]]) -> None:
        """Replace only this semester's review queue in the sync transaction."""
        records: Dict[str, Dict[str, Any]] = {}
        for item in pending:
            data = {str(key): _json_cell(value) for key, value in item["source_data"].items()
                    if key != "__excel_processor_row_number__"}
            identity = [semester_id, item.get("source_file_id"), item["row_position"],
                        item.get("group_name"), item["reason"], item.get("detail"), data]
            encoded = json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
            fingerprint = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
            records[fingerprint] = {**item, "semester_id": semester_id,
                                    "fingerprint": fingerprint, "source_data": data}
        self.session.query(PendingAssignmentModel).filter_by(semester_id=semester_id).delete(synchronize_session=False)
        if records:
            self.session.bulk_insert_mappings(PendingAssignmentModel, list(records.values()))
        self.session.flush()

    def _assign_teachers_from_distribution(
        self,
        datasets: Dict[str, list[Dict[str, Any]]],
        context: SyncContext,
        target: SemesterModel,
    ) -> Dict[str, Any]:
        """Assign teachers to pre-built load from распреднагрузкаВСЕ.

        Only rows where sem == target.number are processed (e.g. sem=2 for 2nd semester).
        For each row: resolve the speciality-year cohort from skod, find the curriculum_stream
        that was already created by _sync_load_from_hours, and create teaching_assignments
        for each of its study_load_requirements.
        """
        distribution_rows = datasets.get("workloads", [])
        if not distribution_rows:
            logger.warning("No 'workloads' (распреднагрузкаВСЕ) dataset found — teacher assignment skipped.")
            return {"reason": "no_distribution_rows"}

        # Build lookup: (group_semester_id, subject_id, kafedra_id) → stream id
        # Only include streams that belong to the target semester.
        stream_by_key: Dict[Tuple[int, int, int], int] = {}
        reqs_by_stream: Dict[int, list[Tuple[int, int]]] = defaultdict(list)
        activity_ids = {kind: self._resolve_activity_type(kind, context) for kind in HOURS_ACTIVITY_COLUMNS}

        for gs in self.session.query(StudentGroupSemesterModel).filter_by(semester_id=target.id).all():
            for stream in self.session.query(CurriculumStreamModel).filter_by(group_semester_id=gs.id).all():
                key = (gs.id, stream.subject_id, stream.kafedra_id)
                stream_by_key[key] = stream.id
                for req in self.session.query(StudyLoadRequirementModel).filter_by(stream_id=stream.id).all():
                    reqs_by_stream[stream.id].append((req.id, req.activity_type_id))

        assigned = skipped = 0
        missing_reasons: Dict[str, int] = defaultdict(int)
        no_activity = 0
        pending: list[Dict[str, Any]] = []
        expected_teachers: Dict[int, set[int]] = defaultdict(set)
        requirement_source: Dict[int, Tuple[Dict[str, Any], int, str]] = {}
        source = next((f for f in self.file_repo.find_all_processed_by_title("workloads")
                       if f.semester_id == target.id), None)
        source_file_id = source.id if source else None

        def defer(row: Dict[str, Any], row_position: int, reason: str,
                  group_name: Optional[str] = None, detail: Optional[str] = None) -> None:
            pending.append({"source_file_id": source_file_id, "row_position": row_position,
                            "group_name": group_name, "reason": reason, "detail": detail,
                            "source_data": row})

        for dataset_position, row in enumerate(distribution_rows, start=2):
            row_position = row.get("__excel_processor_row_number__", dataset_position)
            sem = self._to_int(row.get("sem"))
            if sem != target.number:
                continue

            kinds = self._workload_activity_kinds(row)
            unsupported_columns = self._unsupported_workload_columns(row)
            if unsupported_columns:
                no_activity += 1
                defer(row, row_position, "unsupported_activity", detail=", ".join(unsupported_columns))
            if not kinds:
                if not unsupported_columns:
                    no_activity += 1
                    defer(row, row_position, "unsupported_activity")
                continue
            allowed_activity_ids = {activity_ids[kind] for kind in kinds}
            subject_codes = self._distribution_subject_codes(
                self._first_present(row, "sdiscod", "sdiscode", "sdisCode")
            )
            subject_ids = list(dict.fromkeys(
                context.subject_by_code[code] for code in subject_codes if code in context.subject_by_code
            ))
            unknown_subjects = sum(code not in context.subject_by_code for code in subject_codes)
            if unknown_subjects:
                missing_reasons["unknown_subject_code"] += unknown_subjects
                for code in subject_codes:
                    if code not in context.subject_by_code:
                        defer(row, row_position, "unknown_subject_code", detail=code)
            if not subject_ids:
                skipped += 1
                missing_reasons["subject"] += 1
                if not unknown_subjects:
                    defer(row, row_position, "subject_missing")
                continue

            department_code = self._code(row.get("KafCode"))
            kafedra_id = context.kafedra_by_code.get(department_code)
            if kafedra_id is None:
                skipped += 1
                missing_reasons["department"] += 1
                defer(row, row_position, "department_missing", detail=department_code)
                continue
            prep_code = self._code(row.get("PrepCode"))
            teacher_id = context.teacher_by_prep_code.get(prep_code)
            if teacher_id is None:
                skipped += 1
                missing_reasons["teacher"] += 1
                defer(row, row_position, "teacher_missing", detail=prep_code)
                continue

            # Resolve teacher_on_kafedra.
            relation_key = (teacher_id, kafedra_id)
            relation_id = context.teacher_on_kafedra_by_key.get(relation_key)
            if relation_id is None:
                relation = self._get_or_create(
                    TeacherOnKafedraModel,
                    lookup={"teacher_id": teacher_id, "kafedra_id": kafedra_id},
                    values={"teacher_id": teacher_id, "kafedra_id": kafedra_id, "pochasovoy": 0},
                )
                relation_id = relation.id
                context.teacher_on_kafedra_by_key[relation_key] = relation_id

            raw_group_value = self._text(self._first_present(row, "skod", "skode", "sKod"))
            group_specs = self._parse_group_specs(raw_group_value)
            if not group_specs:
                skipped += 1
                missing_reasons["unrecognized_group"] += 1
                defer(row, row_position, "unrecognized_group")

            for group_name, explicit_course in group_specs:
                # Preserve the exact distance-learning prefix when it names a
                # real speciality; only try the alternate form as a fallback.
                ambiguous_names = getattr(context, "ambiguous_speciality_names", set())
                if group_name in ambiguous_names:
                    skipped += 1
                    missing_reasons["ambiguous_speciality"] += 1
                    defer(row, row_position, "ambiguous_speciality", group_name)
                    continue
                speciality_id = context.speciality_id_by_name.get(group_name)
                if speciality_id is None:
                    alternate = group_name[1:] if self._starts_with_z(group_name) else f"З{group_name}"
                    if alternate in ambiguous_names:
                        skipped += 1
                        missing_reasons["ambiguous_speciality"] += 1
                        defer(row, row_position, "ambiguous_speciality", group_name, alternate)
                        continue
                    speciality_id = context.speciality_id_by_name.get(alternate)
                if speciality_id is None:
                    skipped += 1
                    missing_reasons["speciality"] += 1
                    defer(row, row_position, "speciality_missing", group_name)
                    continue

                if explicit_course is None:
                    skipped += 1
                    missing_reasons["missing_course"] += 1
                    defer(row, row_position, "missing_course", group_name)
                    continue
                admission_year = self._admission_year_from_course(
                    start_year=target.start_year, course=explicit_course
                )
                cohort_key = (speciality_id, admission_year)
                if cohort_key in getattr(context, "ambiguous_cohorts", set()):
                    skipped += 1
                    missing_reasons["ambiguous_group"] += 1
                    defer(row, row_position, "ambiguous_group", group_name)
                    continue
                group = context.group_by_speciality_and_year.get(cohort_key)
                if group is None:
                    skipped += 1
                    missing_reasons["group"] += 1
                    defer(row, row_position, "group_missing", group_name)
                    continue

                gs = (
                    self.session.query(StudentGroupSemesterModel)
                    .filter_by(group_id=group.id, semester_id=target.id)
                    .first()
                )
                if gs is None:
                    skipped += 1
                    missing_reasons["group_semester"] += 1
                    defer(row, row_position, "group_semester_missing", group_name)
                    continue

                req_ids = list(dict.fromkeys(
                    req_id
                    for subject_id in subject_ids
                    for req_id, activity_id in reqs_by_stream.get(
                        stream_by_key.get((gs.id, subject_id, kafedra_id), 0), []
                    )
                    if activity_id in allowed_activity_ids
                ))
                if not req_ids:
                    skipped += 1
                    missing_reasons["load_requirement"] += 1
                    defer(row, row_position, "load_requirement_missing", group_name)
                    continue

                matched_activity_ids = {
                    activity_id
                    for subject_id in subject_ids
                    for _, activity_id in reqs_by_stream.get(
                        stream_by_key.get((gs.id, subject_id, kafedra_id), 0), []
                    )
                    if activity_id in allowed_activity_ids
                }
                for kind in sorted(kinds):
                    if activity_ids[kind] not in matched_activity_ids:
                        skipped += 1
                        missing_reasons["activity_requirement_missing"] += 1
                        defer(row, row_position, "activity_requirement_missing", group_name, kind)

                for req_id in req_ids:
                    expected_teachers[req_id].add(relation_id)
                    requirement_source.setdefault(req_id, (row, row_position, group_name))
                    exists = (
                        self.session.query(TeachingAssignmentModel)
                        .filter_by(load_requirement_id=req_id, teacher_on_kafedra_id=relation_id)
                        .first()
                    )
                    if exists is None:
                        assignment = TeachingAssignmentModel(
                            load_requirement_id=req_id,
                            teacher_on_kafedra_id=relation_id,
                        )
                        self.session.add(assignment)
                        assigned += 1

        self.session.flush()
        additional_existing = 0
        if expected_teachers:
            existing_assignments = self.session.query(TeachingAssignmentModel).filter(
                TeachingAssignmentModel.load_requirement_id.in_(expected_teachers)
            ).all()
            for assignment in existing_assignments:
                if assignment.teacher_on_kafedra_id in expected_teachers[assignment.load_requirement_id]:
                    continue
                source_row, source_position, source_group = requirement_source[assignment.load_requirement_id]
                defer(source_row, source_position, "additional_existing_assignment", source_group,
                      f"assignment_id={assignment.id}; requirement_id={assignment.load_requirement_id}")
                additional_existing += 1
        self._replace_pending_assignments(target.id, pending)
        logger.info("Teacher assignment: created=%s, skipped=%s, review rows=%s.", assigned, skipped, len(pending))
        return {"created": assigned, "skipped": skipped, "skipped_reasons": dict(missing_reasons),
                "no_supported_activity": no_activity, "additional_existing_assignments": additional_existing,
                "pending_review": len(pending)}

    def _parse_group_specs(self, raw_group_value: str) -> list[Tuple[str, Optional[int]]]:
        if not raw_group_value:
            return []

        cleaned = re.sub(r"\s+", " ", raw_group_value.strip())
        if not cleaned:
            return []

        global_course = None
        match = re.search(r"(?:курс|kurs|course)\s*(\d+)", cleaned, flags=re.IGNORECASE)
        if match:
            global_course = self._to_int(match.group(1))

        specs: list[Tuple[str, Optional[int]]] = []
        pattern = re.compile(r"([A-Za-zА-Яа-яЁё0-9.]+)\s*-\s*(\d{1,2})")
        for item in pattern.finditer(cleaned):
            name = item.group(1).strip(" .")
            digits = item.group(2)
            if not name:
                continue
            course = int(digits[0]) if len(digits) >= 2 else int(digits)
            specs.append((name, course))

        stripped = pattern.sub(" ", cleaned)
        tokens = re.split(r"[,\s;/]+", stripped)
        for token in tokens:
            candidate = token.strip().strip(".")
            if not candidate:
                continue
            lowered = candidate.lower()
            if lowered in {"курс", "kurs", "course", "сем", "sem", "уст", "зим", "zim", "лет", "let", "осен", "вес", "весн"}:
                continue
            if re.fullmatch(r"\d+", lowered):
                continue
            if lowered.startswith(("курс", "kurs", "course")):
                continue

            # Some exports append the group number without a hyphen, while the
            # actual course is written once for the whole stream ("курс 1").
            # Do not guess a course from this suffix when that context is absent.
            suffix = re.fullmatch(r"([A-Za-zА-Яа-яЁё.]+)\d+", candidate)
            name = suffix.group(1).strip(".") if suffix and global_course is not None else candidate
            specs.append((name, global_course))

        unique: list[Tuple[str, Optional[int]]] = []
        seen: set[Tuple[str, Optional[int]]] = set()
        for name, course in specs:
            key = (name, course)
            if key in seen:
                continue
            seen.add(key)
            unique.append((name, course))

        return unique

    def _group_lookup_keys(self, group_name: str) -> set[str]:
        normalized = self._text(group_name).lower()
        if not normalized:
            return set()

        keys = {normalized}
        if normalized.startswith("з"):
            keys.add(normalized[1:])
        else:
            keys.add(f"з{normalized}")
        return keys

    @staticmethod
    def _starts_with_z(value: str) -> bool:
        if not value:
            return False
        lowered = value.strip().lower()
        return lowered.startswith("з") or lowered.startswith("z")

    def _ensure_default_activity_type(self) -> ActivityTypeModel:
        return self._get_or_create_with_id(
            ActivityTypeModel,
            entity_id=0,
            values={"name": "Unknown", "short_name": "UNKN"},
        )

    def _ensure_default_building_type(self) -> BuildingTypeModel:
        return self._get_or_create_with_id(
            BuildingTypeModel,
            entity_id=0,
            values={"name": "Unknown", "short_name": "UNKNOWN"},
        )

    def _ensure_default_building(self, context: SyncContext) -> BuildingModel:
        building_type = self._ensure_default_building_type()
        building = self._get_or_create_with_id(
            BuildingModel,
            entity_id=0,
            values={"building_type_id": building_type.id, "number": 0},
        )
        context.building_by_code.setdefault("UNKNOWN", building.id)
        return building

    def _ensure_default_room_type(self, context: SyncContext) -> RoomTypeModel:
        activity = self._ensure_default_activity_type()
        room_type = self._get_or_create_with_id(
            RoomTypeModel,
            entity_id=0,
            values={"name": "Unknown", "activity_type_id": activity.id},
        )
        context.room_type_by_code.setdefault("UNKNOWN", room_type.id)
        return room_type

    def _ensure_default_faculty(self) -> FacultyModel:
        return self._get_or_create_with_id(
            FacultyModel,
            entity_id=0,
            values={"name": "Unknown", "short_name": "UNKNOWN"},
        )

    def _ensure_default_kafedra(self, context: SyncContext) -> KafedraModel:
        faculty = self._ensure_default_faculty()
        kafedra = self._get_or_create_with_id(
            KafedraModel,
            entity_id=0,
            values={"faculty_id": faculty.id, "name": "Unknown", "short_name": "UNKNOWN"},
        )
        context.kafedra_by_code.setdefault("UNKNOWN", kafedra.id)
        return kafedra

    def _ensure_default_post(self) -> PostModel:
        return self._get_or_create_with_id(
            PostModel,
            entity_id=0,
            values={"name": "Unknown", "short_name": "UNKN"},
        )

    def _ensure_default_degree(self) -> AcademicDegreeModel:
        return self._get_or_create_with_id(
            AcademicDegreeModel,
            entity_id=0,
            values={"name": "Unknown", "short_name": "UNKNOWN"},
        )

    def _ensure_default_title(self) -> AcademicTitleModel:
        return self._get_or_create_with_id(
            AcademicTitleModel,
            entity_id=0,
            values={"name": "Unknown", "short_name": "UNKNOWN"},
        )
