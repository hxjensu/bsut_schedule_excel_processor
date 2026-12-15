import io
import json
import unittest
from datetime import datetime
from unittest.mock import MagicMock

import pandas as pd

from src.infrastructure.source_archive import archive_excel_source


class SourceArchiveTests(unittest.TestCase):
    def test_keeps_all_sheets_duplicate_columns_and_cell_positions(self):
        content = io.BytesIO()
        with pd.ExcelWriter(content, engine='openpyxl') as writer:
            pd.DataFrame([['code', 'code', None], [1, 2, datetime(2023, 9, 1)]]).to_excel(
                writer, sheet_name='first', index=False, header=False)
            pd.DataFrame([['another'], ['value']]).to_excel(
                writer, sheet_name='second', index=False, header=False)
        session = MagicMock()
        result = archive_excel_source(session, file_id=7, structure_code='test', content=content.getvalue())
        self.assertEqual([(x['name'], x['rows']) for x in result['sheets']], [('first', 2), ('second', 2)])
        batches = [call.args[1] for call in session.execute.call_args_list if isinstance(call.args[1], list)]
        rows = [row for batch in batches for row in batch]
        self.assertEqual(json.loads(rows[0]['cells']), ['code', 'code', None])
        self.assertEqual(json.loads(rows[1]['cells']), [1, 2, '2023-09-01T00:00:00'])
        self.assertEqual(json.loads(rows[3]['cells']), ['value'])
        self.assertEqual(rows[3]['row_number'], 2)


if __name__ == '__main__':
    unittest.main()
