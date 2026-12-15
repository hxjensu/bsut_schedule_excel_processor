from src.infrastructure.excel_handlers.base import BaseExcelStructureHandler


class HoursCohortHandler(BaseExcelStructureHandler):
    """Handles year-specific curriculum-hours files (____ВСЕ ЧАСы_NN_NN.xls).

    Requires 10 columns that are present in the cohort files but absent from
    the generic hours table: GodBeg, KafCode, FacCode, SpCode, Semestr,
    ChLect, ChLab, ChPract, CountWeek, DisCode.

    Because FacCode and CountWeek are required here, this handler is checked
    BEFORE the generic 'hours' handler in the registry — any cohort file matches
    hours_cohort first and never falls through to hours.

    Files covering different admission-year cohorts (_21_22, _23_24, _25_26)
    all match this structure. The sync layer accumulates them via
    ACCUMULATING_STRUCTURES.
    """

    structure_code = "hours_cohort"
