
from sqlalchemy import Boolean, Column, Date, ForeignKey, Integer, String, BigInteger, Numeric

from .models import Base


class ActivityTypeModel(Base):
    __tablename__ = "activity_types"

    id = Column(Integer, primary_key=True)
    name = Column(String(30), nullable=False)
    short_name = Column(String(10))


class RoomTypeModel(Base):
    __tablename__ = "room_types"

    id = Column(Integer, primary_key=True)
    activity_type_id = Column(Integer, ForeignKey("activity_types.id"), nullable=False)
    name = Column(String(25), nullable=False)


class BuildingTypeModel(Base):
    __tablename__ = "building_types"

    id = Column(Integer, primary_key=True)
    name = Column(String(30), nullable=False)
    short_name = Column(String(30), nullable=False)


class BuildingModel(Base):
    __tablename__ = "buildings"

    id = Column(Integer, primary_key=True)
    building_type_id = Column(Integer, ForeignKey("building_types.id"), nullable=False)
    number = Column(Integer)
    external_code = Column(String(50), unique=True)


class FloorModel(Base):
    __tablename__ = "floors"

    id = Column(BigInteger, primary_key=True)
    level = Column(Integer)
    name = Column(String)
    elevation_m = Column(Numeric(10, 3), default=0)


class RoomModel(Base):
    __tablename__ = "rooms"

    id = Column(Integer, primary_key=True)
    building_id = Column(Integer, ForeignKey("buildings.id"), nullable=False)
    room_type_id = Column(Integer, ForeignKey("room_types.id"), nullable=False)
    name = Column(String(30))
    number = Column(String(20))


class AviabilityTypeModel(Base):
    __tablename__ = "aviability_types"

    id = Column(Integer, primary_key=True)
    name = Column(String(30), nullable=False)


class RoomAviabilityModel(Base):
    __tablename__ = "room_avialabilities"

    id = Column(Integer, primary_key=True)
    room_id = Column(Integer, ForeignKey("rooms.id"), nullable=False)
    aviability_type_id = Column(Integer, ForeignKey("aviability_types.id"), nullable=False)
    name = Column(String(30), nullable=False)
    number = Column(Integer)


class FacultyModel(Base):
    __tablename__ = "faculties"

    id = Column(Integer, primary_key=True)
    name = Column(String(255), nullable=False)
    short_name = Column(String(25), nullable=False)


class KafedraModel(Base):
    __tablename__ = "kafedras"

    id = Column(Integer, primary_key=True)
    faculty_id = Column(Integer, ForeignKey("faculties.id"), nullable=False)
    name = Column(String(255), nullable=False)
    short_name = Column(String(20), nullable=False)


# Replaces the old spr_spec / SpecCode lookup. One row per specialty.
class SpecialityModel(Base):
    __tablename__ = "specialities"

    id = Column(Integer, primary_key=True)
    faculty_id = Column(Integer, ForeignKey("faculties.id"), nullable=False)
    name = Column(String, nullable=False)
    duration_of_study = Column(Integer, nullable=False)
    legacy_placeholder = Column(Boolean, nullable=False, default=False, server_default="false")


# Aligned with current migrations:
#   - faculty_id / name / students_now were dropped
#   - speciality_id added (FK → specialities)
class StudentGroupModel(Base):
    __tablename__ = "student_groups"

    id = Column(Integer, primary_key=True)
    speciality_id = Column(Integer, ForeignKey("specialities.id"), nullable=False)
    year_of_admission = Column(Date)


# A semester: number (1 or 2) + academic year span (e.g. start=2025, end=2026).
class SemesterModel(Base):
    __tablename__ = "semesters"

    id = Column(Integer, primary_key=True)
    number = Column(Integer, nullable=False)
    start_year = Column(Integer, nullable=False)
    end_year = Column(Integer, nullable=False)


# Pivot: one row per (group, semester) pair. Cascade-deleting this row
# removes all curriculum_streams → study_load_requirements → teaching_assignments.
class StudentGroupSemesterModel(Base):
    __tablename__ = "student_group_semesters"

    id = Column(Integer, primary_key=True)
    students_now = Column(Integer, default=1)
    duration = Column(Integer, nullable=False)
    semester_id = Column(Integer, ForeignKey("semesters.id"), nullable=False)
    group_id = Column(Integer, ForeignKey("student_groups.id"), nullable=False)


class SubjectModel(Base):
    __tablename__ = "subjects"

    id = Column(Integer, primary_key=True)
    name = Column(String(50), nullable=False)
    short_name = Column(String(50), nullable=False)
    legacy_full_name = Column(String)


class PostModel(Base):
    __tablename__ = "posts"

    id = Column(Integer, primary_key=True)
    name = Column(String(255), nullable=False)
    short_name = Column(String(10), nullable=False)


class AcademicTitleModel(Base):
    __tablename__ = "academic_titles"

    id = Column(Integer, primary_key=True)
    name = Column(String(50), nullable=False)
    short_name = Column(String(50), nullable=False)


class AcademicDegreeModel(Base):
    __tablename__ = "academic_degrees"

    id = Column(Integer, primary_key=True)
    name = Column(String(50), nullable=False)
    short_name = Column(String(50), nullable=False)


class TeacherModel(Base):
    __tablename__ = "teachers"

    id = Column(Integer, primary_key=True)
    prep_code = Column(String(50), unique=True)
    post_id = Column(Integer, ForeignKey("posts.id"), nullable=False)
    academic_degree_id = Column(Integer, ForeignKey("academic_degrees.id"), nullable=False)
    academic_title_id = Column(Integer, ForeignKey("academic_titles.id"), nullable=False)
    # Teacher↔kafedra is modelled via teacher_on_kafedras join table (kafedra_id dropped here).
    first_name = Column(String(50), nullable=False)
    middle_name = Column(String(50), nullable=False)
    last_name = Column(String(50), nullable=False)
    sovmestitel = Column(Integer)


class TeacherOnKafedraModel(Base):
    __tablename__ = "teacher_on_kafedras"

    id = Column(Integer, primary_key=True)
    teacher_id = Column(Integer, ForeignKey("teachers.id"), nullable=False)
    kafedra_id = Column(Integer, ForeignKey("kafedras.id"), nullable=False)
    pochasovoy = Column(Integer, default=0)


# Aligned with current migrations:
#   - group_id / semester / year were dropped; group_semester_id added.
class CurriculumStreamModel(Base):
    __tablename__ = "curriculum_streams"

    id = Column(Integer, primary_key=True)
    group_semester_id = Column(Integer, ForeignKey("student_group_semesters.id"), nullable=False)
    subject_id = Column(Integer, ForeignKey("subjects.id"), nullable=False)
    kafedra_id = Column(Integer, ForeignKey("kafedras.id"), nullable=False)
    course = Column(Integer)


# Aligned with current migrations:
#   - hours_assigned moved here FROM teaching_assignments (migration 20260524…).
class StudyLoadRequirementModel(Base):
    __tablename__ = "study_load_requirements"

    id = Column(Integer, primary_key=True)
    stream_id = Column(Integer, ForeignKey("curriculum_streams.id"), nullable=False)
    activity_type_id = Column(Integer, ForeignKey("activity_types.id"), nullable=False)
    hours_per_event = Column(Integer, default=2)
    requires_consecutive_pairs = Column(Boolean, default=False)
    split_strategy = Column(String(10))
    hours_assigned = Column(Integer)


# Aligned: hours_assigned was dropped here (moved to study_load_requirements).
class TeachingAssignmentModel(Base):
    __tablename__ = "teaching_assignments"

    id = Column(Integer, primary_key=True)
    load_requirement_id = Column(Integer, ForeignKey("study_load_requirements.id"), nullable=False)
    teacher_on_kafedra_id = Column(Integer, ForeignKey("teacher_on_kafedras.id"), nullable=False)
