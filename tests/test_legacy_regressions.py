import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from src.infrastructure.excel import StructureAwareExcelParser
from src.application.data_sync_service import UniversityDataSyncService


class LegacyRegressions(unittest.TestCase):
    def test_repeated_workload_header_as_read_by_pandas(self):
        import io
        import pandas as pd
        from src.infrastructure.excel_handlers.registry import StructureHandlerRegistry
        registry = StructureHandlerRegistry(Path('src/infrastructure/excel_handlers/structures.json'))
        handler = next(h for h in registry._handlers if h.structure_code == 'workloads')
        data = pd.DataFrame([[0] * len(handler.definition.columns)], columns=handler.definition.columns)
        buffer = io.BytesIO()
        data.to_excel(buffer, index=False)
        self.assertEqual(StructureAwareExcelParser().parse_and_analyze(buffer.getvalue())['structure']['code'], 'workloads')

    def test_recognized_case_insensitive_headers_are_read_canonically(self):
        import io
        import pandas as pd
        buffer = io.BytesIO()
        pd.DataFrame([{'idgrup': 1, 'speccode': 9, 'godbeg': 2022}]).to_excel(buffer, index=False)
        self.assertEqual(StructureAwareExcelParser().parse_and_analyze(buffer.getvalue())['structure']['code'], 'student_groups')
        svc = object.__new__(UniversityDataSyncService)
        svc.storage = SimpleNamespace(download_file=lambda _: buffer.getvalue())
        rows = svc._read_rows(SimpleNamespace(storage_id='x', title='student_groups'))
        self.assertEqual(rows[0]['SpecCode'], 9)
        self.assertEqual(rows[0]['GodBeg'], 2022)

    def test_workbook_row_numbers_preserve_internal_blank_rows(self):
        import io
        from openpyxl import Workbook
        buffer = io.BytesIO()
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(['IdGrup', 'SpecCode', 'GodBeg'])
        sheet.append([1, 9, 2022])
        sheet.append([None, None, None])
        sheet.append([2, 9, 2022])
        workbook.save(buffer)
        svc = object.__new__(UniversityDataSyncService)
        svc.storage = SimpleNamespace(download_file=lambda _: buffer.getvalue())
        rows = svc._read_rows(SimpleNamespace(storage_id='x', title='student_groups'))
        self.assertEqual([r['__excel_processor_row_number__'] for r in rows], [2, 4])

    def test_multiple_specialities_and_years_for_one_plan(self):
        svc = object.__new__(UniversityDataSyncService)
        ctx = SimpleNamespace(spcode_bridge={}, speciality_by_spec_code={'1': 1, '3': 3}, cnt_sem_plan_by_cohort={})
        rows = [dict(SpCode=15, SpecCode=1, UchGod=2021),
                dict(SpCode=15, SpecCode=3, UchGod=2021),
                dict(SpCode=15, SpecCode=1, UchGod=2022)]
        svc._build_spcode_bridge({'sp_sp_spec': rows}, ctx)
        self.assertEqual(ctx.spcode_bridge, {('15', 2021): [1, 3], ('15', 2022): [1]})

    def test_duplicate_speciality_names_are_not_resolved_arbitrarily(self):
        svc = object.__new__(UniversityDataSyncService)
        context = SimpleNamespace(speciality_id_by_name={}, ambiguous_speciality_names=set())
        svc._register_speciality_name(context, 'А', 1)
        svc._register_speciality_name(context, 'А', 1)
        self.assertEqual(context.speciality_id_by_name['А'], 1)
        svc._register_speciality_name(context, 'А', 2)
        svc._register_speciality_name(context, 'А', 1)
        self.assertNotIn('А', context.speciality_id_by_name)
        self.assertEqual(context.ambiguous_speciality_names, {'А'})
        self.assertTrue(svc._has_sync_issues({'specialities': {'ambiguous_names': 1}}))

    def test_hours_precedence_across_formats_and_periods(self):
        svc = object.__new__(UniversityDataSyncService)
        base = dict(GodBeg=2025, SpCode=1, Semestr=1, DisCode=1, KafCode=1, DisNum=1)
        older = dict(base, ChLect=10, CountWeek=18, __excel_processor_source_order__=('2025-01-01', 1))
        newer = dict(base, ChLect=20, CountWeek=8, __excel_processor_source_order__=('2026-01-01', 2))
        newer_repeat = dict(newer, CountWeek=12)
        historical = dict(older, GodBeg=2021)
        merged = svc._merge_hours_rows([older, historical, newer, newer_repeat])
        selected = next(row for row in merged if row['GodBeg'] == 2025)
        self.assertEqual((selected['ChLect'], selected['CountWeek']), (20, 12))
        self.assertEqual({row['GodBeg'] for row in merged}, {2021, 2025})

    def test_hours_files_retain_upload_priority_across_formats(self):
        from datetime import datetime
        svc = object.__new__(UniversityDataSyncService)
        older = SimpleNamespace(id=1, created_at=datetime(2025, 1, 1), title='hours_cohort')
        newer = SimpleNamespace(id=2, created_at=datetime(2026, 1, 1), title='hours')
        svc.file_repo = SimpleNamespace(find_all_processed_by_title=lambda title: [older] if title == 'hours_cohort' else [newer])
        svc._read_rows = lambda source: [dict(GodBeg=2025, SpCode=1, Semestr=1, DisCode=1,
                                              KafCode=1, DisNum=1, ChLect=10 if source.id == 1 else 20)]
        cohort = svc._load_accumulating_structure('hours_cohort')
        simple = svc._load_accumulating_structure('hours')
        self.assertEqual(svc._merge_hours_rows(cohort + simple)[0]['ChLect'], 20)

    def test_short_hours_row_does_not_duplicate_identified_plan_disciplines(self):
        svc = object.__new__(UniversityDataSyncService)
        base = dict(GodBeg=2025, SpCode=1, Semestr=1, DisCode=1, KafCode=1, ChLect=10)
        ambiguous = []
        merged = svc._merge_hours_rows([dict(base), dict(base, DisNum=7), dict(base, DisNum=8)], ambiguous=ambiguous)
        self.assertEqual({row['DisNum'] for row in merged}, {7, 8})
        self.assertEqual(len(ambiguous), 1)
        self.assertTrue(svc._has_sync_issues({'semesters': {'1': {'hours': {'ambiguous_plan_rows': 1}}}}))

    def test_conflicting_hours_hold_semester_until_corrected(self):
        from datetime import datetime
        svc = object.__new__(UniversityDataSyncService)
        newer = SimpleNamespace(id=2, created_at=datetime(2026, 1, 1), title='hours')
        older = SimpleNamespace(id=1, created_at=datetime(2025, 1, 1), title='hours')
        svc.file_repo = SimpleNamespace(find_all_processed_by_title=lambda _: [newer, older])
        base = dict(GodBeg=2025, SpCode=1, Semestr=1, DisCode=1, KafCode=1, DisNum=7, CountWeek=18,
                    __excel_processor_row_number__=2)
        svc._read_rows = lambda source: ([dict(base, ChLect=20), dict(base, ChLect=30)]
                                         if source.id == 2 else [dict(base, ChLect=10)])
        rows = svc._load_accumulating_structure('hours')
        result = svc._sync_load_from_hours({'hours': rows}, SimpleNamespace(),
                                           SimpleNamespace(id=1, start_year=2025, number=1))
        self.assertEqual(result['reason'], 'conflicting_hours_rows')
        self.assertEqual(result['conflicting_plan_rows'], 1)
        self.assertEqual(result['review_examples']['conflicting_plan_rows'][0]['file_id'], 2)
        self.assertEqual(result['review_examples']['conflicting_plan_rows'][0]['row_number'], 2)
        self.assertTrue(svc._has_sync_issues({'semesters': {'1': {'hours': result}}}))
        corrected = SimpleNamespace(id=3, created_at=datetime(2027, 1, 1), title='hours')
        svc.file_repo.find_all_processed_by_title = lambda _: [corrected, newer, older]
        read = svc._read_rows
        svc._read_rows = lambda source: [dict(base, ChLect=25)] if source.id == 3 else read(source)
        merged = svc._merge_hours_rows(svc._load_accumulating_structure('hours'))
        self.assertEqual(merged[0]['ChLect'], 25)

    def test_invalid_hours_preserve_semester_load(self):
        svc = object.__new__(UniversityDataSyncService)
        for invalid in (1.5, '1,5', -1, 'invalid', True, 'NaN', 'Infinity'):
            row = dict(GodBeg=2025, SpCode=1, Semestr=1, DisCode=1, KafCode=1, DisNum=1, ChLect=invalid)
            result = svc._sync_load_from_hours({'hours': [row]}, SimpleNamespace(),
                                               SimpleNamespace(id=1, start_year=2025, number=1))
            self.assertEqual(result['reason'], 'invalid_hours_rows', repr(invalid))
            self.assertEqual(result['invalid_hours_rows'], 1)
        for valid in (None, '', 0, 2, '2,0'):
            self.assertFalse(svc._invalid_nonnegative_integer(valid), repr(valid))

    def test_additional_existing_teacher_is_preserved_and_reported(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from src.infrastructure.db.models import Base, PendingAssignmentModel
        from src.infrastructure.db.university_models import (StudentGroupSemesterModel,
            CurriculumStreamModel, StudyLoadRequirementModel, TeachingAssignmentModel)
        engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            session.add_all([StudentGroupSemesterModel(id=1, group_id=1, semester_id=1, duration=18, students_now=1),
                CurriculumStreamModel(id=1, group_semester_id=1, subject_id=1, kafedra_id=1, course=1),
                StudyLoadRequirementModel(id=1, stream_id=1, activity_type_id=1, split_strategy='TOGETHER', hours_assigned=10),
                TeachingAssignmentModel(id=1, load_requirement_id=1, teacher_on_kafedra_id=11)])
            session.flush()
            svc = UniversityDataSyncService(session=session, file_repo=MagicMock(), storage=MagicMock())
            svc.file_repo.find_all_processed_by_title.return_value = [SimpleNamespace(id=10, semester_id=1)]
            svc._resolve_activity_type = lambda kind, context: {'LECT': 1, 'LAB': 2, 'PRACT': 3}[kind]
            ctx = SimpleNamespace(subject_by_code={'1': 1}, kafedra_by_code={'1': 1},
                teacher_by_prep_code={'2': 2}, teacher_on_kafedra_by_key={(2, 1): 22},
                speciality_id_by_name={'А': 3}, ambiguous_cohorts=set(),
                group_by_speciality_and_year={(3, 2025): SimpleNamespace(id=1)})
            row = dict(sem=1, sdiscod=1, KafCode=1, PrepCode=2, skod='А-11', Sum_ChLect=10,
                       __excel_processor_row_number__=7)
            result = svc._assign_teachers_from_distribution({'workloads': [row]}, ctx,
                                                             SimpleNamespace(id=1, number=1, start_year=2025))
            self.assertEqual(result['additional_existing_assignments'], 1)
            self.assertEqual(session.query(TeachingAssignmentModel).count(), 2)
            pending = session.query(PendingAssignmentModel).filter_by(reason='additional_existing_assignment').one()
            self.assertEqual((pending.source_file_id, pending.row_position), (10, 7))
            ctx.ambiguous_speciality_names = {'А'}
            result = svc._assign_teachers_from_distribution({'workloads': [row]}, ctx,
                                                             SimpleNamespace(id=1, number=1, start_year=2025))
            self.assertEqual(result['skipped_reasons']['ambiguous_speciality'], 1)
            self.assertEqual(session.query(TeachingAssignmentModel).count(), 2)
            self.assertEqual(session.query(PendingAssignmentModel).filter_by(reason='ambiguous_speciality').count(), 1)
        engine.dispose()

    def test_groups_are_created_from_student_group_rows(self):
        svc = object.__new__(UniversityDataSyncService)
        svc.session = MagicMock()
        svc.file_repo = MagicMock()
        svc.session.query.return_value.all.return_value = []
        svc._get_or_create = MagicMock(side_effect=lambda model, lookup, values: SimpleNamespace(id=1, **values))
        svc._provision_all_semesters_for_group = MagicMock()
        ctx = SimpleNamespace(spcode_bridge={}, speciality_by_spec_code={'9': 9},
                              group_by_speciality_and_year={}, speciality_duration_by_id={},
                              cnt_sem_plan_by_cohort={})
        svc._sync_student_groups({'student_groups': [{'SpecCode': 9, 'GodBeg': 2022}]}, ctx)
        self.assertIn((9, 2022), ctx.group_by_speciality_and_year)

    def test_existing_duplicate_groups_are_not_assigned_arbitrarily(self):
        from datetime import date
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from src.infrastructure.db.models import Base, LegacyStudentGroupModel
        from src.infrastructure.db.university_models import StudentGroupModel
        engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            session.add_all([StudentGroupModel(id=1, speciality_id=9, year_of_admission=date(2022, 9, 1)),
                             StudentGroupModel(id=2, speciality_id=9, year_of_admission=date(2022, 9, 1))])
            session.flush()
            svc = UniversityDataSyncService(session=session, file_repo=MagicMock(), storage=MagicMock())
            svc.file_repo.get_latest_processed_by_title.return_value = SimpleNamespace(id=11)
            svc._provision_all_semesters_for_group = MagicMock()
            ctx = SimpleNamespace(spcode_bridge={}, speciality_by_spec_code={'9': 9}, ambiguous_cohorts=set(),
                                  group_by_speciality_and_year={}, speciality_duration_by_id={}, cnt_sem_plan_by_cohort={})
            result = svc._sync_student_groups({'student_groups': [{'IdGrup': 55, 'SpecCode': 9, 'GodBeg': 2022}]}, ctx)
            self.assertEqual(result['database_ambiguous_cohorts'], 1)
            self.assertIn((9, 2022), ctx.ambiguous_cohorts)
            self.assertIsNone(session.get(LegacyStudentGroupModel, '55').group_id)
        engine.dispose()

    def test_workload_assignment_uses_only_teachers_activity_types(self):
        svc = object.__new__(UniversityDataSyncService)
        self.assertEqual(svc._workload_activity_kinds(
            {'Sum_ChLect': 0, 'Sum_ChPract': '0,5', 'Sum_Chlab': 12}), {'PRACT', 'LAB'})
        self.assertEqual(svc._workload_activity_kinds({'Sum_ekz': 12}), set())
        self.assertEqual(svc._unsupported_workload_columns(
            {'Sum_ChLect': 10, 'Sum_zach': 3, 'Sum_ekz': None, 'Sum_Kp': 0}), ['Sum_zach'])

    def test_hours_repeated_by_teaching_period_are_not_added_twice(self):
        svc = object.__new__(UniversityDataSyncService)
        base = dict(GodBeg=2023, SpCode=216, Semestr=1, DisCode=1052,
                    KafCode=58, DisNum=82829, ChLect=2, ChLab=1, ChPract=1)
        rows = [dict(base, CountWeek=2, VidObCode=8),
                dict(base, CountWeek=18, VidObCode=1),
                dict(base, DisNum=82830, CountWeek=3, VidObCode=1)]
        result = svc._merge_hours_rows(rows)
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]['CountWeek'], 18)
        self.assertEqual(result[0]['ChLect'], 2)

    def test_distribution_snapshot_is_scoped_to_semester(self):
        svc = object.__new__(UniversityDataSyncService)
        svc.STRUCTURES = ('workloads',)
        svc.file_repo = MagicMock()
        svc.file_repo.find_all_processed_by_title.return_value = [
            SimpleNamespace(semester_id=2, storage_id='newer'),
            SimpleNamespace(semester_id=1, storage_id='older'),
        ]
        svc._read_rows = lambda entity: [{'source': entity.storage_id}]
        self.assertEqual(svc._load_latest_datasets(1)['workloads'], [{'source': 'older'}])
        self.assertEqual(svc._load_latest_datasets(2)['workloads'], [{'source': 'newer'}])
        self.assertNotIn('workloads', svc._load_latest_datasets(3))

    def test_duplicate_delivery_does_not_reprocess_old_files(self):
        from src.application.file_processor import ProcessFileUseCase
        from src.domain.models import ExcelFile, FileStatus
        for status in (FileStatus.PROCESSED, FileStatus.COMPLETED, FileStatus.INVALID):
            repo, storage, parser, sync = MagicMock(), MagicMock(), MagicMock(), MagicMock()
            repo.get_by_id.return_value = ExcelFile(id=1, title='hours', storage_id='file', status=status)
            ProcessFileUseCase(repo, storage, parser, sync).execute(1)
            storage.download_file.assert_not_called()
            repo.save.assert_not_called()
            sync.sync_from_latest_files.assert_not_called()

    def test_older_reference_processed_late_cannot_replace_newer_upload(self):
        from datetime import datetime, timedelta
        from src.application.file_processor import ProcessFileUseCase
        from src.domain.models import ExcelFile, FileStatus
        now = datetime.utcnow()
        older = ExcelFile(id=1, title='old.xlsx', storage_id='old', status=FileStatus.UPLOADED,
                          created_at=now - timedelta(days=1))
        newer = ExcelFile(id=2, title='faculties', storage_id='new', status=FileStatus.PROCESSED,
                          created_at=now)
        repo = SimpleNamespace(get_by_id=lambda _: older, save=MagicMock(),
                               find_processed_by_title=lambda *args, **kwargs: [newer])
        parser = SimpleNamespace(parse_and_analyze=lambda _: {'structure': {'short_name': 'faculties'}})
        sync = SimpleNamespace(sync_from_latest_files=lambda **kwargs: {})
        ProcessFileUseCase(repo, SimpleNamespace(download_file=lambda _: b'data'), parser, sync).execute(1)
        self.assertEqual(older.status, FileStatus.INVALID)
        self.assertEqual(older.metadata['replaced_by_file_id'], 2)
        self.assertEqual(newer.status, FileStatus.PROCESSED)

    def test_repository_domain_metadata_is_independent(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from src.infrastructure.db.models import Base
        from src.infrastructure.db.repository import SqlAlchemyRepository
        from src.infrastructure.db.models import ExcelFileModel
        engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            record = ExcelFileModel(id=1, title='x', storage_id='x', status='processed', metadata_={'nested': {'a': 1}})
            session.add(record)
            session.commit()
            repo = SqlAlchemyRepository(session)
            domain = repo.get_by_id(1)
            domain.metadata['nested']['a'] = 2
            self.assertEqual(record.metadata_['nested']['a'], 1)
            repo.save(domain)
            session.commit()
            session.expire_all()
            self.assertEqual(session.get(ExcelFileModel, 1).metadata_['nested']['a'], 2)
        engine.dispose()

    def test_fractional_legacy_codes_are_not_collapsed(self):
        svc = object.__new__(UniversityDataSyncService)
        self.assertEqual(svc._code('1.5'), '1.5')
        self.assertEqual(svc._code('1,9'), '1.9')
        self.assertEqual(svc._code('001.0'), '1')

    def test_distribution_subject_codes_support_explicit_lists(self):
        svc = object.__new__(UniversityDataSyncService)
        self.assertEqual(svc._distribution_subject_codes('3958  3960'), ['3958', '3960'])
        self.assertEqual(svc._distribution_subject_codes('180; 181;180'), ['180', '181'])
        self.assertEqual(svc._distribution_subject_codes(762.0), ['762'])
        self.assertEqual(svc._distribution_subject_codes('subject 3958'), ['subject 3958'])

    def test_activity_mapping_uses_reference_code_before_ambiguous_name(self):
        svc = object.__new__(UniversityDataSyncService)
        svc.session = MagicMock()
        svc.session.query.return_value.all.return_value = [SimpleNamespace(id=12, name='курсовой проект', short_name='кп')]
        ctx = SimpleNamespace(activity_by_short={'PRACT': 2})
        self.assertEqual(svc._resolve_activity_type('PRACT', ctx), 2)
        svc.session.query.assert_not_called()

    def test_load_for_multiple_indistinguishable_groups_is_not_assigned_to_an_umbrella(self):
        svc = object.__new__(UniversityDataSyncService)
        svc.session = MagicMock()
        svc._ensure_default_kafedra = MagicMock(return_value=SimpleNamespace(id=0))
        svc._resolve_activity_type = MagicMock(return_value=1)
        ctx = SimpleNamespace(spcode_bridge={('1', 2025): [2]}, ambiguous_cohorts={(2, 2025)})
        target = SimpleNamespace(id=1, number=1, start_year=2025)
        result = svc._sync_load_from_hours({'hours': [dict(GodBeg=2025, SpCode=1, Semestr=1,
                                                         DisCode=1, ChLect=2)]}, ctx, target)
        self.assertEqual(result['ambiguous_group'], 1)
        self.assertEqual(result['processed'], 0)
        svc.session.add.assert_not_called()

    def test_teacher_codes_available_without_teacher_file(self):
        svc = object.__new__(UniversityDataSyncService)
        svc.session = MagicMock()
        svc.session.query.return_value.filter.return_value.all.return_value = [SimpleNamespace(prep_code='42', id=11)]
        ctx = SimpleNamespace(teacher_by_prep_code={})
        svc._sync_teachers({}, ctx)
        self.assertEqual(ctx.teacher_by_prep_code, {'42': 11})

    def test_same_named_existing_teachers_are_not_selected_arbitrarily(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from src.infrastructure.db.models import Base
        from src.infrastructure.db.university_models import TeacherModel
        engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            for ident in (1, 2):
                session.add(TeacherModel(id=ident, first_name='Иван', middle_name='Иванович', last_name='Иванов',
                                         post_id=1, academic_degree_id=1, academic_title_id=1))
            session.flush()
            svc = UniversityDataSyncService(session=session, file_repo=MagicMock(), storage=MagicMock())
            for name in ('_ensure_default_post', '_ensure_default_degree', '_ensure_default_title'):
                setattr(svc, name, lambda: SimpleNamespace(id=1))
            ctx = SimpleNamespace(teacher_by_prep_code={}, post_by_code={}, degree_by_code={}, title_by_code={})
            row = dict(PrepCode=42, PrepFioF='Иванов', PrepFioI='Иван', PrepFioO='Иванович')
            result = svc._sync_teachers({'teachers': [row]}, ctx)
            self.assertEqual(result['ambiguous_existing_names'], 1)
            self.assertNotIn(ctx.teacher_by_prep_code['42'], (1, 2))
            self.assertIsNone(session.get(TeacherModel, 1).prep_code)
            self.assertIsNone(session.get(TeacherModel, 2).prep_code)
            svc._sync_teachers({'teachers': [row]}, ctx)
            self.assertEqual(session.query(TeacherModel).count(), 3)
            no_code = dict(row, PrepCode=None)
            svc._sync_teachers({'teachers': [no_code]}, ctx)
            self.assertEqual(session.query(TeacherModel).count(), 3)
        engine.dispose()

    def test_teacher_manual_name_is_not_overwritten_without_import_history(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from src.infrastructure.db.models import Base
        from src.infrastructure.db.university_models import TeacherModel
        engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            teacher = TeacherModel(id=1, prep_code='42', first_name='Иван', middle_name='Иванович',
                                   last_name='Ручная фамилия', post_id=1, academic_degree_id=1, academic_title_id=1)
            session.add(teacher); session.flush()
            svc = UniversityDataSyncService(session=session, file_repo=MagicMock(), storage=MagicMock())
            for name in ('_ensure_default_post', '_ensure_default_degree', '_ensure_default_title'):
                setattr(svc, name, lambda: SimpleNamespace(id=1))
            ctx = SimpleNamespace(teacher_by_prep_code={}, post_by_code={}, degree_by_code={}, title_by_code={})
            svc._sync_teachers({'teachers': [dict(PrepCode=42, PrepFioF='Фамилия из файла',
                                                    PrepFioI='Иван', PrepFioO='Иванович')]}, ctx)
            self.assertEqual(teacher.last_name, 'Ручная фамилия')
            self.assertEqual(svc._reference_conflicts['teachers.last_name'], 1)
        engine.dispose()

    def test_teacher_update_uses_resolved_codes_without_clearing_missing_references(self):
        svc = object.__new__(UniversityDataSyncService)
        svc.session = MagicMock()
        teacher = SimpleNamespace(id=11, prep_code='42', first_name='Иван', middle_name='Иванович',
                                  last_name='Иванов', post_id=1, academic_degree_id=2,
                                  academic_title_id=3, sovmestitel=0, __tablename__='teachers')
        svc._reference_field_states = {('teachers', 11, 'post_id'): SimpleNamespace(last_imported_value=1)}
        svc.session.query.return_value.all.return_value = [teacher]
        svc.session.query.return_value.filter.return_value.all.return_value = [teacher]
        svc.session.get.return_value = teacher
        svc._ensure_default_post = lambda: SimpleNamespace(id=90)
        svc._ensure_default_degree = lambda: SimpleNamespace(id=91)
        svc._ensure_default_title = lambda: SimpleNamespace(id=92)
        ctx = SimpleNamespace(teacher_by_prep_code={}, post_by_code={'7': 7}, degree_by_code={}, title_by_code={})
        svc._sync_teachers({'teachers': [dict(PrepCode=42, PrepFioF='Иванов', PrepFioI='Иван',
                                            PrepFioO='Иванович', PostCode=7, UchStepCode=55)]}, ctx)
        self.assertEqual(teacher.post_id, 7)
        self.assertEqual(teacher.academic_degree_id, 2)
        self.assertEqual(teacher.academic_title_id, 3)

    def test_later_reference_upload_revisits_each_semester_with_scoped_workloads(self):
        svc = object.__new__(UniversityDataSyncService)
        svc.file_repo = MagicMock()
        svc.file_repo.find_all_processed_by_title.side_effect = lambda title: (
            [SimpleNamespace(semester_id=1), SimpleNamespace(semester_id=2)] if title == 'hours' else []
        )
        for name in ('_sync_identity_sequences', '_sync_rooms_and_aviability', '_sync_teachers',
                     '_sync_teacher_on_kafedras', '_sync_specialities', '_build_spcode_bridge',
                     '_sync_student_groups', '_sync_load_from_hours', '_assign_teachers_from_distribution'):
            setattr(svc, name, MagicMock())
        svc._load_latest_datasets = MagicMock(return_value={'hours': [{'x': 1}], 'workloads': [{'semester': 1}]})
        svc._load_workloads_for_semester = MagicMock(return_value=[{'semester': 2}])
        svc._sync_reference_data = MagicMock(return_value=object())
        svc._resolve_target_semester = lambda sid: SimpleNamespace(id=sid)
        result = svc.sync_from_latest_files()
        self.assertEqual(result['semesters'], [1, 2])
        self.assertEqual(svc._sync_load_from_hours.call_count, 2)
        calls = svc._assign_teachers_from_distribution.call_args_list
        self.assertEqual(calls[0].args[0]['workloads'], [{'semester': 1}])
        self.assertEqual(calls[1].args[0]['workloads'], [{'semester': 2}])

    def test_missing_hours_does_not_reset_load(self):
        svc = object.__new__(UniversityDataSyncService)
        for name in ('_sync_identity_sequences', '_sync_rooms_and_aviability', '_sync_teachers',
                     '_sync_teacher_on_kafedras', '_sync_specialities', '_build_spcode_bridge',
                     '_sync_student_groups', '_reset_semester_scope', '_sync_load_from_hours',
                     '_assign_teachers_from_distribution'):
            setattr(svc, name, MagicMock())
        svc.file_repo = MagicMock()
        svc.file_repo.find_all_processed_by_title.return_value = []
        svc._load_latest_datasets = MagicMock(return_value={'workloads': [{}]})
        svc._sync_reference_data = MagicMock(return_value=object())
        svc._resolve_target_semester = MagicMock(return_value=object())
        svc.sync_from_latest_files(1)
        svc._reset_semester_scope.assert_not_called()
        svc._sync_load_from_hours.assert_not_called()

    def test_conflicting_hours_do_not_create_teacher_assignments(self):
        svc = object.__new__(UniversityDataSyncService)
        svc.file_repo = MagicMock()
        svc.file_repo.find_all_processed_by_title.return_value = []
        for name in ('_sync_identity_sequences', '_sync_rooms_and_aviability', '_sync_teachers',
                     '_sync_teacher_on_kafedras', '_sync_specialities', '_build_spcode_bridge',
                     '_sync_student_groups'):
            setattr(svc, name, MagicMock(return_value={}))
        svc._load_latest_datasets = MagicMock(return_value={'hours': [{}], 'workloads': [{}]})
        svc._sync_reference_data = MagicMock(return_value=object())
        svc._resolve_target_semester = MagicMock(return_value=object())
        svc._sync_load_from_hours = MagicMock(return_value={'reason': 'conflicting_hours_rows', 'conflicting_plan_rows': 1})
        svc._assign_teachers_from_distribution = MagicMock()
        result = svc.sync_from_latest_files(1)
        svc._assign_teachers_from_distribution.assert_not_called()
        self.assertEqual(result['diagnostics']['semesters']['1']['assignments']['reason'], 'hours_conflict')

    def test_unavailable_historical_hours_prevent_partial_updates(self):
        svc = object.__new__(UniversityDataSyncService)
        svc.file_repo = MagicMock()
        svc.file_repo.find_all_processed_by_title.return_value = []
        for name in ('_sync_identity_sequences', '_sync_rooms_and_aviability', '_sync_teachers',
                     '_sync_teacher_on_kafedras', '_sync_specialities', '_build_spcode_bridge',
                     '_sync_student_groups'):
            setattr(svc, name, MagicMock(return_value={}))
        def load(**kwargs):
            svc._unavailable_sources.append({'file_id': 1, 'structure': 'hours_cohort', 'error_type': 'FileNotFoundError'})
            return {'hours': [{}], 'workloads': [{}]}
        svc._load_latest_datasets = load
        svc._sync_reference_data = MagicMock(return_value=object())
        svc._resolve_target_semester = MagicMock(return_value=object())
        svc._sync_load_from_hours = MagicMock()
        svc._assign_teachers_from_distribution = MagicMock()
        result = svc.sync_from_latest_files(1)
        svc._sync_load_from_hours.assert_not_called()
        svc._assign_teachers_from_distribution.assert_not_called()
        self.assertEqual(result['diagnostics']['semesters']['1']['hours']['reason'], 'unavailable_sources')
        self.assertEqual(result['quality'], 'needs_review')

    def test_unavailable_only_source_is_reported(self):
        svc = object.__new__(UniversityDataSyncService)
        svc.file_repo = MagicMock()
        svc.file_repo.find_all_processed_by_title.return_value = []
        def load(**kwargs):
            svc._unavailable_sources.append({'file_id': 1, 'structure': 'hours', 'error_type': 'FileNotFoundError'})
            return {}
        svc._load_latest_datasets = load
        result = svc.sync_from_latest_files(1)
        self.assertEqual(result['reason'], 'unavailable_sources')
        self.assertEqual(result['quality'], 'needs_review')

    def test_load_without_semester_is_reported_for_review(self):
        svc = object.__new__(UniversityDataSyncService)
        svc.file_repo = MagicMock()
        svc.file_repo.find_all_processed_by_title.return_value = []
        for name in ('_sync_identity_sequences', '_sync_rooms_and_aviability', '_sync_teachers',
                     '_sync_teacher_on_kafedras', '_sync_specialities', '_build_spcode_bridge',
                     '_sync_student_groups'):
            setattr(svc, name, MagicMock(return_value={}))
        svc._load_latest_datasets = MagicMock(return_value={'hours': [{'x': 1}]})
        svc._sync_reference_data = MagicMock(return_value=object())
        result = svc.sync_from_latest_files()
        self.assertTrue(result['diagnostics']['missing_semester'])
        self.assertEqual(result['quality'], 'needs_review')

    def test_unknown_semester_is_reported_for_review(self):
        self.assertTrue(UniversityDataSyncService._has_sync_issues({'unknown_semesters': [123]}))

    def test_teacher_department_waits_for_reference_then_replays(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from src.infrastructure.db.models import Base
        from src.infrastructure.db.university_models import TeacherOnKafedraModel
        engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            svc = UniversityDataSyncService(session=session, file_repo=MagicMock(), storage=MagicMock())
            for name in ('_ensure_default_post', '_ensure_default_degree', '_ensure_default_title'):
                setattr(svc, name, lambda: SimpleNamespace(id=1))
            context = SimpleNamespace(teacher_on_kafedra_by_key={}, teacher_by_prep_code={'42': 5},
                                      kafedra_by_code={})
            data = {'teacher_on_kafedras': [{'PrepCode': 42, 'KafCode': 9}]}
            self.assertEqual(svc._sync_teacher_on_kafedras(data, context)['missing_departments'], 1)
            self.assertEqual(session.query(TeacherOnKafedraModel).count(), 0)
            context.kafedra_by_code['9'] = 7
            self.assertEqual(svc._sync_teacher_on_kafedras(data, context)['missing_departments'], 0)
            self.assertEqual(session.query(TeacherOnKafedraModel).count(), 1)
        engine.dispose()

    def test_department_waits_for_its_faculty(self):
        svc = object.__new__(UniversityDataSyncService)
        svc._legacy_get_or_create = MagicMock(return_value=SimpleNamespace(id=7))
        svc._add_existing_ids_to_code_map = MagicMock()
        row = {'KafCode': 1, 'FacCode': 9, 'KafNameS': 'Кафедра'}
        self.assertEqual(svc._sync_kafedras([row], {}), {})
        self.assertEqual(svc._missing_department_faculties, 1)
        svc._legacy_get_or_create.assert_not_called()
        self.assertEqual(svc._sync_kafedras([row], {'9': 4}), {'1': 7})
        self.assertEqual(svc._missing_department_faculties, 0)
        self.assertEqual(svc._legacy_get_or_create.call_args.kwargs['values']['faculty_id'], 4)

class SpecialityPlaceholderTests(unittest.TestCase):
    def setUp(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from src.infrastructure.db.models import Base
        self.engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        self.svc = UniversityDataSyncService(session=self.session, file_repo=MagicMock(), storage=MagicMock())

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    @staticmethod
    def context():
        return SimpleNamespace(faculty_by_code={'14': 14, '15': 15}, speciality_by_spec_code={},
                               speciality_id_by_name={}, speciality_duration_by_id={},
                               placeholder_speciality_codes=set())

    def test_known_code_and_faculty_are_marked_and_later_replaced(self):
        from src.infrastructure.db.university_models import SpecialityModel
        data = {'sp_plans': [dict(SpCode=131, FacCode=14)],
                'sp_sp_spec': [dict(SpCode=131, SpecCode=470, UchGod=2022, SpSrokOb=4)]}
        context = self.context()
        self.svc._sync_specialities(data, context)
        placeholder = self.session.get(SpecialityModel, context.speciality_by_spec_code['470'])
        self.assertTrue(placeholder.legacy_placeholder)
        self.assertEqual(placeholder.faculty_id, 14)
        self.assertEqual(context.speciality_by_spec_code['470'], placeholder.id)
        self.assertIn('470', context.placeholder_speciality_codes)
        context = self.context()
        data['spacialities'] = [dict(SpecCode=470, FacCode=14, SpecNameS='ИУЛ')]
        self.svc._sync_specialities(data, context)
        self.assertEqual(placeholder.name, 'ИУЛ')
        self.assertFalse(placeholder.legacy_placeholder)
        self.assertNotIn('470', context.placeholder_speciality_codes)

    def test_ambiguous_faculty_does_not_create_a_guess(self):
        from src.infrastructure.db.university_models import SpecialityModel
        data = {'sp_plans': [dict(SpCode=1, FacCode=14), dict(SpCode=2, FacCode=15)],
                'sp_sp_spec': [dict(SpCode=1, SpecCode=470), dict(SpCode=2, SpecCode=470)]}
        context = self.context()
        self.svc._sync_specialities(data, context)
        self.assertEqual(self.session.query(SpecialityModel).count(), 0)
        self.assertNotIn('470', context.speciality_by_spec_code)

class PendingEquipmentTests(unittest.TestCase):
    def test_later_room_reference_resolves_pending_equipment(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from src.infrastructure.db.models import Base, PendingRoomEquipmentModel
        from src.infrastructure.db.university_models import RoomAviabilityModel
        engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            repo = MagicMock()
            repo.get_latest_processed_by_title.return_value = SimpleNamespace(id=42)
            svc = UniversityDataSyncService(session=session, file_repo=repo, storage=MagicMock())
            svc._ensure_default_building = lambda context: SimpleNamespace(id=0)
            svc._ensure_default_room_type = lambda context: SimpleNamespace(id=0)
            context = SimpleNamespace(building_by_code={'1': 1}, room_type_by_code={'1': 1},
                aviability_by_name={}, aviability_by_oborud_code={'7': 7}, aviability_name_by_id={7: 'Projector'})
            equipment = [dict(AudCode=123, OborudCode=7, OborudCount=2)]
            svc._sync_rooms_and_aviability({'auditory_obround_count': equipment}, context)
            self.assertEqual(session.query(PendingRoomEquipmentModel).count(), 1)
            svc._sync_rooms_and_aviability({'auditory_obround_count': equipment,
                'auditories': [dict(AudCode=123, AudHousing=1, AudTypeCode=1, AudNum='101', AudName='101')]}, context)
            self.assertEqual(session.query(PendingRoomEquipmentModel).count(), 0)
            self.assertEqual(session.query(RoomAviabilityModel).one().number, 2)
        engine.dispose()

    def test_unresolved_rows_survive_until_a_later_successful_reconciliation(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from src.infrastructure.db.models import Base, PendingRoomEquipmentModel
        engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            repo = MagicMock()
            repo.get_latest_processed_by_title.return_value = SimpleNamespace(id=42)
            svc = UniversityDataSyncService(session=session, file_repo=repo, storage=MagicMock())
            rows = [dict(AudCode=123, OborudCode=7, OborudCount=2)]
            report = svc._sync_rooms_and_aviability({'auditory_obround_count': rows}, SimpleNamespace())
            self.assertEqual(report['missing_rooms'], 1)
            record = session.query(PendingRoomEquipmentModel).one()
            self.assertEqual((record.room_code, record.equipment_code, record.source_file_id), ('123', '7', 42))
            self.assertEqual(record.source_data['OborudCount'], 2)
            session.commit()
            svc._replace_pending_room_equipment([])
            session.rollback()
            self.assertEqual(session.query(PendingRoomEquipmentModel).count(), 1)
            svc._replace_pending_room_equipment([])
            session.commit()
            self.assertEqual(session.query(PendingRoomEquipmentModel).count(), 0)
        engine.dispose()

class LegacyGroupMappingTests(unittest.TestCase):
    def test_multiple_legacy_ids_are_preserved_and_unresolved_group_can_be_matched_later(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from src.infrastructure.db.models import Base, LegacyStudentGroupModel
        engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            repo = MagicMock()
            repo.get_latest_processed_by_title.return_value = SimpleNamespace(id=42)
            svc = UniversityDataSyncService(session=session, file_repo=repo, storage=MagicMock())
            svc._provision_all_semesters_for_group = MagicMock()
            rows = [dict(IdGrup=25, SpecCode=2, GodBeg=2001),
                    dict(IdGrup=26, SpecCode=2, GodBeg=2001),
                    dict(IdGrup=27, SpecCode=99, GodBeg=2001)]
            def context(codes):
                return SimpleNamespace(spcode_bridge={}, speciality_by_spec_code=codes,
                    group_by_speciality_and_year={}, speciality_duration_by_id={}, cnt_sem_plan_by_cohort={})
            report = svc._sync_student_groups({'student_groups': rows}, context({'2': 2}))
            mappings = {r.legacy_id: r for r in session.query(LegacyStudentGroupModel).all()}
            self.assertEqual(len(mappings), 3)
            self.assertEqual(mappings['25'].group_id, mappings['26'].group_id)
            self.assertIsNone(mappings['27'].group_id)
            self.assertEqual(report['cohorts_with_multiple_legacy_group_ids'], 1)
            svc._sync_student_groups({'student_groups': rows}, context({'2': 2, '99': 99}))
            self.assertIsNotNone(mappings['27'].group_id)
            self.assertEqual(session.query(LegacyStudentGroupModel).count(), 3)
        engine.dispose()

class ImportedHoursOwnershipTests(unittest.TestCase):
    def test_preserves_manual_changes_and_updates_unmodified_imported_values(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from src.infrastructure.db.models import Base
        from src.infrastructure.db.university_models import StudyLoadRequirementModel
        engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            svc = UniversityDataSyncService(session=session, file_repo=MagicMock(), storage=MagicMock())
            req = StudyLoadRequirementModel(id=1, stream_id=1, activity_type_id=1, hours_assigned=10)
            session.add(req)
            session.flush()
            self.assertFalse(svc._apply_imported_hours(req, 12, created=False))
            self.assertEqual(req.hours_assigned, 10)
            self.assertTrue(svc._apply_imported_hours(req, 10, created=False))
            session.flush()
            self.assertTrue(svc._apply_imported_hours(req, 12, created=False))
            self.assertEqual(req.hours_assigned, 12)
            req.hours_assigned = 15
            session.flush()
            self.assertFalse(svc._apply_imported_hours(req, 20, created=False))
            self.assertEqual(req.hours_assigned, 15)
        engine.dispose()

    def test_explicit_zero_updates_an_unmodified_imported_requirement(self):
        from datetime import date
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from src.infrastructure.db.models import Base, ImportedLoadStateModel
        from src.infrastructure.db.university_models import (StudentGroupModel, StudentGroupSemesterModel,
            CurriculumStreamModel, StudyLoadRequirementModel)
        engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            group = StudentGroupModel(id=1, speciality_id=2, year_of_admission=date(2025, 9, 1))
            gs = StudentGroupSemesterModel(id=1, group_id=1, semester_id=1, duration=18, students_now=1)
            stream = CurriculumStreamModel(id=1, group_semester_id=1, subject_id=1, kafedra_id=1, course=1)
            req = StudyLoadRequirementModel(id=1, stream_id=1, activity_type_id=1,
                                            split_strategy='TOGETHER', hours_assigned=10)
            session.add_all([group, gs, stream, req, ImportedLoadStateModel(requirement_id=1, last_imported_hours=10)])
            session.flush()
            svc = UniversityDataSyncService(session=session, file_repo=MagicMock(), storage=MagicMock())
            svc._ensure_default_kafedra = lambda context: SimpleNamespace(id=1)
            svc._resolve_activity_type = lambda kind, context: 1
            ctx = SimpleNamespace(spcode_bridge={('1', 2025): [2]}, ambiguous_cohorts=set(),
                group_by_speciality_and_year={(2, 2025): group}, subject_by_code={'1': 1}, kafedra_by_code={})
            row = dict(GodBeg=2025, SpCode=1, Semestr=1, DisCode=1, KafCode=1, ChLect=0)
            missing = svc._sync_load_from_hours({'hours': [row]}, ctx, SimpleNamespace(id=1, number=1, start_year=2025))
            self.assertEqual(missing['missing_department'], 1)
            self.assertEqual(req.hours_assigned, 10)
            ctx.kafedra_by_code['1'] = 1
            result = svc._sync_load_from_hours({'hours': [row]}, ctx, SimpleNamespace(id=1, number=1, start_year=2025))
            self.assertEqual(result['manual_conflicts'], 0)
            self.assertEqual(req.hours_assigned, 0)
        engine.dispose()

class HistoricalSnapshotTests(unittest.TestCase):
    def test_superseded_hours_remain_replayable_in_original_upload_order(self):
        from datetime import datetime, timedelta
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from src.infrastructure.db.models import Base, ExcelFileModel
        from src.infrastructure.db.repository import SqlAlchemyRepository
        engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(engine)
        now = datetime(2026, 1, 1)
        with Session(engine) as session:
            session.add_all([
                ExcelFileModel(id=1, title='hours', storage_id='old', status='invalid',
                    metadata_={'invalid_reason': 'Superseded by newer upload'}, created_at=now, updated_at=now + timedelta(days=3)),
                ExcelFileModel(id=2, title='hours', storage_id='new', status='processed',
                    metadata_={}, created_at=now + timedelta(days=1), updated_at=now + timedelta(days=1)),
                ExcelFileModel(id=3, title='hours', storage_id='bad', status='invalid',
                    metadata_={'invalid_reason': 'bad content'}, created_at=now + timedelta(days=2), updated_at=now + timedelta(days=2)),
                ExcelFileModel(id=4, title='student_groups', storage_id='groups', status='invalid',
                    metadata_={'invalid_reason': 'Superseded by newer upload'}, created_at=now, updated_at=now),
            ])
            session.flush()
            repo = SqlAlchemyRepository(session)
            self.assertEqual([x.id for x in repo.find_all_processed_by_title('hours')], [2, 1])
            self.assertEqual(repo.find_all_processed_by_title('student_groups'), [])
        engine.dispose()

    def test_unavailable_historical_file_does_not_drop_available_files(self):
        svc = object.__new__(UniversityDataSyncService)
        svc.file_repo = MagicMock()
        files = [SimpleNamespace(id=1, title='hours'), SimpleNamespace(id=2, title='hours')]
        svc.file_repo.find_all_processed_by_title.return_value = files
        def read(entity):
            if entity.id == 1:
                raise FileNotFoundError()
            return [dict(GodBeg=2025, SpCode=1, Semestr=1, DisCode=2)]
        svc._read_rows = read
        rows = svc._load_accumulating_structure('hours')
        self.assertEqual(len(rows), 1)
        self.assertEqual(svc._unavailable_sources[0]['file_id'], 1)


class PendingAssignmentTests(unittest.TestCase):
    def test_queue_is_transactional_and_scoped_to_one_semester(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from src.infrastructure.db.models import Base, PendingAssignmentModel
        engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            svc = UniversityDataSyncService(session=session, file_repo=MagicMock(), storage=MagicMock())
            item = {'source_file_id': 7, 'row_position': 3, 'group_name': 'ГИ',
                    'reason': 'ambiguous_group', 'detail': None, 'source_data': {'PrepCode': 9, 'sem': 1}}
            svc._replace_pending_assignments(1, [item])
            svc._replace_pending_assignments(2, [item])
            session.commit()
            self.assertEqual(session.query(PendingAssignmentModel).count(), 2)
            svc._replace_pending_assignments(1, [])
            session.rollback()
            self.assertEqual(session.query(PendingAssignmentModel).count(), 2)
            svc._replace_pending_assignments(1, [])
            session.commit()
            remaining = session.query(PendingAssignmentModel).one()
            self.assertEqual(remaining.semester_id, 2)
            self.assertEqual(remaining.source_data['PrepCode'], 9)
        engine.dispose()

class LegacyEntityMappingTests(unittest.TestCase):
    def setUp(self):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from src.infrastructure.db.models import Base
        self.engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        self.svc = UniversityDataSyncService(session=self.session, file_repo=MagicMock(), storage=MagicMock())

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def test_legacy_code_does_not_overwrite_unrelated_primary_key(self):
        from src.infrastructure.db.university_models import FacultyModel
        from src.infrastructure.db.models import LegacyEntityMappingModel
        original = FacultyModel(id=1, name='Existing faculty', short_name='DVF')
        self.session.add(original)
        self.session.flush()
        mapping = self.svc._sync_faculties([{'FacCode': 1, 'FacNameS': 'M', 'FacNameLALL': 'Mechanical'}])
        self.assertNotEqual(mapping['1'], 1)
        self.assertEqual(original.name, 'Existing faculty')
        imported = self.session.get(FacultyModel, mapping['1'])
        self.assertEqual(imported.name, 'Mechanical')
        self.assertEqual(self.session.get(LegacyEntityMappingModel, ('faculties', '1')).entity_id, imported.id)
        changed = self.svc._sync_faculties([{'FacCode': 1, 'FacNameS': 'M', 'FacNameLALL': 'Mechanical updated'}])
        self.assertEqual(changed['1'], imported.id)
        self.assertEqual(imported.name, 'Mechanical updated')
        self.assertEqual(original.name, 'Existing faculty')

    def test_reference_fields_preserve_manual_edits_and_update_imported_values(self):
        from src.infrastructure.db.university_models import FacultyModel
        row = {'FacCode': 5, 'FacNameS': 'M', 'FacNameLALL': 'Mechanical'}
        faculty_id = self.svc._sync_faculties([row])['5']
        faculty = self.session.get(FacultyModel, faculty_id)
        self.svc._sync_faculties([dict(row, FacNameLALL='Mechanical updated')])
        self.assertEqual(faculty.name, 'Mechanical updated')
        faculty.name = 'Manual faculty name'
        self.session.flush()
        self.svc._sync_faculties([dict(row, FacNameLALL='New source name')])
        self.assertEqual(faculty.name, 'Manual faculty name')
        self.assertGreater(self.svc._reference_conflicts['faculties.name'], 0)

    def test_room_uses_stable_legacy_mapping_when_its_number_changes(self):
        from src.infrastructure.db.university_models import RoomModel, RoomAviabilityModel
        room = RoomModel(id=99, building_id=1, room_type_id=1, number='101', name='101')
        self.session.add(room)
        self.session.flush()
        self.svc._ensure_default_building = lambda context: SimpleNamespace(id=0)
        self.svc._ensure_default_room_type = lambda context: SimpleNamespace(id=0)
        ctx = SimpleNamespace(building_by_code={'1': 1}, room_type_by_code={'1': 1},
            aviability_by_name={}, aviability_by_oborud_code={'7': 7}, aviability_name_by_id={7: 'Projector'})
        row = dict(AudCode=123, AudHousing=1, AudTypeCode=1, AudNum='101', AudName='Room')
        self.svc._sync_rooms_and_aviability({'auditories': [row]}, ctx)
        row['AudNum'] = '102'
        self.svc._sync_rooms_and_aviability({'auditories': [row]}, ctx)
        self.assertEqual(self.session.query(RoomModel).count(), 1)
        self.assertEqual(room.number, '102')
        equipment = [dict(AudCode=123, OborudCode=7, OborudCount=2)]
        result = self.svc._sync_rooms_and_aviability({'auditory_obround_count': equipment}, ctx)
        self.assertEqual(result['missing_rooms'], 0)
        self.assertEqual(self.session.query(RoomAviabilityModel).one().room_id, 99)

    def test_room_waits_for_building_and_type_references(self):
        from src.infrastructure.db.university_models import RoomModel
        ctx = SimpleNamespace(building_by_code={}, room_type_by_code={}, aviability_by_name={},
                              aviability_by_oborud_code={}, aviability_name_by_id={})
        row = dict(AudCode=123, AudHousing=1, AudTypeCode=1, AudNum='101', AudName='Room')
        result = self.svc._sync_rooms_and_aviability({'auditories': [row]}, ctx)
        self.assertEqual((result['missing_buildings'], result['missing_room_types']), (1, 1))
        self.assertEqual(self.session.query(RoomModel).count(), 0)
        ctx.building_by_code['1'] = 1
        ctx.room_type_by_code['1'] = 1
        result = self.svc._sync_rooms_and_aviability({'auditories': [row]}, ctx)
        self.assertEqual((result['missing_buildings'], result['missing_room_types']), (0, 0))
        self.assertEqual(self.session.query(RoomModel).count(), 1)

    def test_room_voltage_preserves_single_value_and_reports_multiple_values(self):
        self.assertEqual(self.svc._room_voltage_value('220В'), 220)
        self.assertEqual(self.svc._room_voltage_value('220V'), 220)
        self.assertEqual(self.svc._room_voltage_value(220.0), 220)
        self.assertIsNone(self.svc._room_voltage_value('380, 220В'))
        self.assertIsNone(self.svc._room_voltage_value('220В, 380В'))
        self.assertEqual(self.svc._availability_numeric_value(False), 0)
        self.assertEqual(self.svc._availability_numeric_value(True), 1)
        self.assertIsNone(self.svc._availability_numeric_value('unknown'))

    def test_room_with_multiple_voltages_is_reported_without_zero(self):
        from src.infrastructure.db.university_models import RoomAviabilityModel
        ctx = SimpleNamespace(building_by_code={'1': 1}, room_type_by_code={'1': 1},
                              aviability_by_name={'Voltage': 5}, aviability_by_oborud_code={}, aviability_name_by_id={})
        row = dict(AudCode=123, AudHousing=1, AudTypeCode=1, AudNum='101', AudName='Room', AudVoltage='380, 220В')
        result = self.svc._sync_rooms_and_aviability({'auditories': [row]}, ctx)
        self.assertEqual(result['unrepresentable_room_attributes'], 1)
        self.assertEqual(self.session.query(RoomAviabilityModel).count(), 0)
        self.assertTrue(self.svc._has_sync_issues({'room_equipment': result}))
        row['AudVoltage'] = '220В'
        result = self.svc._sync_rooms_and_aviability({'auditories': [row]}, ctx)
        self.assertEqual(result['unrepresentable_room_attributes'], 0)
        self.assertEqual(self.session.query(RoomAviabilityModel).one().number, 220)

    def test_room_equipment_updates_only_when_importer_owned_value_is_unchanged(self):
        from src.infrastructure.db.university_models import RoomAviabilityModel
        self.session.add(RoomAviabilityModel(id=1, room_id=1, aviability_type_id=2, name='Projector', number=10))
        self.session.flush()
        write = lambda number: self.svc._sync_room_availability(room_id=1, type_id=2, name='Projector', number=number)
        record = self.session.get(RoomAviabilityModel, 1)
        self.assertFalse(write(12))
        self.assertEqual(record.number, 10)
        self.assertTrue(write(10))
        self.session.flush()
        self.assertTrue(write(12))
        self.assertEqual(record.number, 12)
        self.session.flush()
        record.number = 15
        self.session.flush()
        self.assertFalse(write(20))
        self.assertEqual(record.number, 15)

    def test_conflicting_room_equipment_rows_are_held_for_review(self):
        from src.infrastructure.db.models import PendingRoomEquipmentModel
        from src.infrastructure.db.university_models import RoomAviabilityModel
        ctx = SimpleNamespace(building_by_code={'1': 1}, room_type_by_code={'1': 1}, aviability_by_name={},
                              aviability_by_oborud_code={'7': 7}, aviability_name_by_id={7: 'Projector'})
        room = dict(AudCode=123, AudHousing=1, AudTypeCode=1, AudNum='101', AudName='Room')
        original = dict(AudCode=123, OborudCode=7, OborudCount=2)
        self.svc._sync_rooms_and_aviability({'auditories': [room], 'auditory_obround_count': [original]}, ctx)
        self.svc.file_repo.get_latest_processed_by_title.return_value = SimpleNamespace(id=10)
        changed = [dict(original, OborudCount=3, __excel_processor_row_number__=2),
                   dict(original, OborudCount=4, __excel_processor_row_number__=3)]
        result = self.svc._sync_rooms_and_aviability({'auditory_obround_count': changed}, ctx)
        self.assertEqual(result['conflicting_equipment_rows'], 2)
        self.assertEqual(self.session.query(RoomAviabilityModel).one().number, 2)
        self.assertEqual(self.session.query(PendingRoomEquipmentModel).filter_by(reason='conflicting_source_values').count(), 2)
        self.assertTrue(self.svc._has_sync_issues({'room_equipment': result}))
        for invalid in (1.5, -1, 'unknown'):
            result = self.svc._sync_rooms_and_aviability({'auditory_obround_count': [dict(original, OborudCount=invalid)]}, ctx)
            self.assertEqual(result['invalid_values'], 1)
            self.assertEqual(self.session.query(RoomAviabilityModel).one().number, 2)

    def test_subject_code_collision_does_not_replace_existing_subject(self):
        from src.infrastructure.db.university_models import SubjectModel
        original = SubjectModel(id=1, name='Existing topic', short_name='EX')
        self.session.add(original)
        self.session.flush()
        mapping = self.svc._sync_subjects([{'DisCode': 1, 'DisNameS': 'MATH', 'DisNameL': 'Mathematics'}])
        self.assertNotEqual(mapping['1'], 1)
        self.assertEqual(original.name, 'Existing topic')
        self.assertEqual(self.session.get(SubjectModel, mapping['1']).legacy_full_name, 'Mathematics')

    def test_matching_preexisting_legacy_row_is_adopted(self):
        from src.infrastructure.db.university_models import FacultyModel
        existing = FacultyModel(id=1, name='Mechanical', short_name='M')
        self.session.add(existing)
        self.session.flush()
        mapping = self.svc._sync_faculties([{'FacCode': 1, 'FacNameS': 'M', 'FacNameLALL': 'Mechanical'}])
        self.assertEqual(mapping['1'], 1)
        self.assertEqual(existing.name, 'Mechanical')
        self.assertEqual(self.session.query(FacultyModel).count(), 1)


class ImportedSubgroupDefaultsTests(unittest.TestCase):
    def setUp(self):
        from datetime import date
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from src.infrastructure.db.models import Base
        from src.infrastructure.db.university_models import StudentGroupModel, SemesterModel
        self.engine = create_engine('sqlite:///:memory:')
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        self.group = StudentGroupModel(id=1, speciality_id=2, year_of_admission=date(2025, 9, 1))
        self.target = SemesterModel(id=1, start_year=2025, end_year=2026, number=1)
        self.session.add_all([self.group, self.target])
        self.session.flush()
        self.svc = UniversityDataSyncService(session=self.session, file_repo=MagicMock(), storage=MagicMock())
        self.svc._resolve_activity_type = lambda kind, context: {'LECT': 1, 'PRACT': 2, 'LAB': 3}[kind]
        self.ctx = SimpleNamespace(spcode_bridge={('1', 2025): [2]}, ambiguous_cohorts=set(),
            group_by_speciality_and_year={(2, 2025): self.group}, subject_by_code={'1': 1}, kafedra_by_code={'1': 1})
        self.rows = {'hours': [dict(GodBeg=2025, SpCode=1, Semestr=1, DisCode=1, KafCode=1, ChLect=6, ChLab=10)]}

    def tearDown(self):
        self.session.close()
        self.engine.dispose()

    def test_new_semesters_default_to_threshold_and_existing_counts_are_preserved(self):
        from src.infrastructure.db.university_models import StudentGroupSemesterModel
        self.svc._provision_all_semesters_for_group(self.group, 1)
        pivots = self.session.query(StudentGroupSemesterModel).all()
        self.assertEqual([p.students_now for p in pivots], [18, 18])
        pivots[0].students_now = 1
        self.session.flush()
        self.svc._provision_all_semesters_for_group(self.group, 1)
        self.assertEqual(pivots[0].students_now, 1)
        self.assertEqual(self.session.query(StudentGroupSemesterModel).count(), 2)

    def test_new_lab_splits_at_threshold_with_full_hours_per_subgroup(self):
        from src.infrastructure.db.university_models import StudyLoadRequirementModel, StudentGroupSemesterModel
        # Exercise the fallback pivot creation used by a newly encountered load.
        self.svc._sync_load_from_hours(self.rows, self.ctx, self.target)
        self.assertEqual(self.session.query(StudentGroupSemesterModel).one().students_now, 18)
        requirements = {r.activity_type_id: r for r in self.session.query(StudyLoadRequirementModel).all()}
        self.assertEqual((requirements[1].split_strategy, requirements[1].hours_assigned), ('TOGETHER', 6))
        self.assertEqual((requirements[3].split_strategy, requirements[3].hours_assigned), ('SEPARATE', 10))
        self.svc._sync_load_from_hours(self.rows, self.ctx, self.target)
        self.assertEqual(self.session.query(StudyLoadRequirementModel).count(), 2)
        self.assertEqual(requirements[3].hours_assigned, 10)

    def test_existing_group_and_manual_lab_settings_are_preserved(self):
        from src.infrastructure.db.university_models import (StudentGroupSemesterModel,
            CurriculumStreamModel, StudyLoadRequirementModel)
        gs = StudentGroupSemesterModel(id=1, group_id=1, semester_id=1, duration=18, students_now=1)
        stream = CurriculumStreamModel(id=1, group_semester_id=1, subject_id=1, kafedra_id=1, course=1)
        lab = StudyLoadRequirementModel(id=1, stream_id=1, activity_type_id=3,
                                       split_strategy='SEPARATE', hours_assigned=99)
        self.session.add_all([gs, stream, lab])
        self.session.flush()
        result = self.svc._sync_load_from_hours(self.rows, self.ctx, self.target)
        self.assertEqual(gs.students_now, 1)
        self.assertEqual((lab.split_strategy, lab.hours_assigned), ('SEPARATE', 99))
        self.assertEqual(self.session.query(StudyLoadRequirementModel).filter_by(activity_type_id=3).count(), 1)
        self.assertEqual(result['manual_conflicts'], 1)
