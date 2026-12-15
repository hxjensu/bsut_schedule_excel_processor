from src.infrastructure.excel_handlers.base import BaseExcelStructureHandler


class HoursHandler(BaseExcelStructureHandler):
    """Handles generic curriculum-hours files that lack FacCode and CountWeek.

    Year-specific cohort files (____ВСЕ ЧАСы_NN_NN.xls) carry FacCode and
    CountWeek and are matched by HoursCohortHandler first. This handler is a
    fallback for hours files that do not include those two columns.
    """

    structure_code = "hours"
