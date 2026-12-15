from src.infrastructure.excel_handlers.base import BaseExcelStructureHandler


class TeacherOnKafedrasHandler(BaseExcelStructureHandler):
    """Handles Spr_Prep_Kaf — teacher ↔ kafedra junction file.

    Matched by exact column list. Columns include KafCode + PrepCode as the
    join keys, plus FIO/rank fields used as fallback when a PrepCode is not
    yet in the DB from Spr_Prep.
    """

    structure_code = "teacher_on_kafedras"
