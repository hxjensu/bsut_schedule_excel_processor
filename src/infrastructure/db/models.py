from sqlalchemy import Column, Integer, BigInteger, String, DateTime, JSON, ForeignKey
from sqlalchemy.orm import declarative_base
from src.domain.models import ExcelFile, FileStatus
from datetime import datetime
from copy import deepcopy

Base = declarative_base()

class ExcelFileModel(Base):
    __tablename__ = 'excel_files'

    id = Column(Integer, primary_key=True)
    title = Column(String, nullable=False)
    storage_id = Column(String, nullable=False)
    status = Column(String, nullable=False, default="uploaded")
    metadata_ = Column("metadata", JSON, default=dict)  # "metadata" is reserved in MetaData
    semester_id = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_domain(self) -> ExcelFile:
        try:
            status = FileStatus(self.status)
        except ValueError:
            status = FileStatus.UPLOADED

        return ExcelFile(
            id=self.id,
            title=self.title,
            storage_id=self.storage_id,
            status=status,
            # Do not mutate SQLAlchemy's JSON value in place: plain JSON columns
            # do not track nested changes unless a fresh value is assigned.
            metadata=deepcopy(self.metadata_ or {}),
            updated_at=self.updated_at or datetime.utcnow(),
            semester_id=self.semester_id,
            created_at=self.created_at or datetime.utcnow(),
        )


class PendingRoomEquipmentModel(Base):
    __tablename__ = "excel_processor_pending_room_equipment"

    fingerprint = Column(String, primary_key=True)
    source_file_id = Column(BigInteger)
    source_row_number = Column(Integer)
    room_code = Column(String)
    equipment_code = Column(String)
    reason = Column(String, nullable=False)
    source_data = Column(JSON, nullable=False)


class LegacyStudentGroupModel(Base):
    __tablename__ = "excel_processor_legacy_student_groups"

    legacy_id = Column(String, primary_key=True)
    group_id = Column(Integer, ForeignKey("student_groups.id", ondelete="SET NULL"))
    source_file_id = Column(BigInteger)
    source_row_number = Column(Integer)
    speciality_code = Column(String)
    admission_year = Column(Integer)
    source_data = Column(JSON, nullable=False)


class ImportedLoadStateModel(Base):
    __tablename__ = "excel_processor_imported_load_state"

    requirement_id = Column(Integer, ForeignKey("study_load_requirements.id", ondelete="CASCADE"), primary_key=True)
    last_imported_hours = Column(Integer, nullable=False)


class ImportedRoomAvailabilityStateModel(Base):
    __tablename__ = "excel_processor_imported_room_availability_state"

    availability_id = Column(Integer, ForeignKey("room_avialabilities.id", ondelete="CASCADE"), primary_key=True)
    last_imported_number = Column(Integer, nullable=False)


class ImportedReferenceFieldStateModel(Base):
    __tablename__ = "excel_processor_imported_reference_field_state"

    entity_type = Column(String, primary_key=True)
    entity_id = Column(Integer, primary_key=True)
    field_name = Column(String, primary_key=True)
    last_imported_value = Column(JSON, nullable=False)


class PendingAssignmentModel(Base):
    __tablename__ = "excel_processor_pending_assignments"

    fingerprint = Column(String, primary_key=True)
    semester_id = Column(Integer, ForeignKey("semesters.id", ondelete="CASCADE"), nullable=False)
    source_file_id = Column(BigInteger)
    row_position = Column(Integer, nullable=False)
    group_name = Column(String)
    reason = Column(String, nullable=False)
    detail = Column(String)
    source_data = Column(JSON, nullable=False)


class LegacyEntityMappingModel(Base):
    __tablename__ = "excel_processor_legacy_entities"

    entity_type = Column(String, primary_key=True)
    external_code = Column(String, primary_key=True)
    entity_id = Column(Integer, nullable=False)
