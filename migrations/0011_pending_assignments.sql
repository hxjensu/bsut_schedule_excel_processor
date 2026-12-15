-- Current distribution rows that cannot be linked safely to a requirement.
-- Original source rows remain in the workbook archive.
CREATE TABLE IF NOT EXISTS excel_processor_pending_assignments (
    fingerprint TEXT PRIMARY KEY,
    semester_id INTEGER NOT NULL REFERENCES semesters(id) ON DELETE CASCADE,
    source_file_id BIGINT,
    row_position INTEGER NOT NULL,
    group_name TEXT,
    reason TEXT NOT NULL,
    detail TEXT,
    source_data JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_excel_processor_pending_assignments_semester
    ON excel_processor_pending_assignments(semester_id);
