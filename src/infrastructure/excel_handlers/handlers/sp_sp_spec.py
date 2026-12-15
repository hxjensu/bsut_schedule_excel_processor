from src.infrastructure.excel_handlers.base import BaseExcelStructureHandler


class SpSpSpecHandler(BaseExcelStructureHandler):
    """Handles Spr_Sp_Spec.xlsx (sheet 'Spr_Sp_Spec').

    This file bridges SpCode → (SpecCode, UchGod/admission year) and is the
    key link between hours files and specialities. Uses subset matching because
    the sheet has many additional columns beyond the three we need.
    """

    structure_code = "sp_sp_spec"
