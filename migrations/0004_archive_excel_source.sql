-- Retain the parsed source of every upload, including secondary sheets and
-- columns which do not yet have a destination in the university schema.
-- The original object in storage remains the authoritative byte-exact copy.
CREATE TABLE IF NOT EXISTS excel_processor_source_workbooks (
    file_id BIGINT PRIMARY KEY,
    structure_code TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    sheet_count INTEGER NOT NULL,
    archived_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS excel_processor_source_rows (
    file_id BIGINT NOT NULL REFERENCES excel_processor_source_workbooks(file_id) ON DELETE CASCADE,
    sheet_index INTEGER NOT NULL,
    sheet_name TEXT NOT NULL,
    row_number INTEGER NOT NULL,
    cells JSONB NOT NULL,
    PRIMARY KEY (file_id, sheet_index, row_number)
);
