-- Preserve each legacy IdGrup even when several rows map to one cohort in
-- the current student_groups schema. NULL marks an unresolved speciality.
CREATE TABLE IF NOT EXISTS excel_processor_legacy_student_groups (
    legacy_id TEXT PRIMARY KEY,
    group_id INTEGER REFERENCES student_groups(id) ON DELETE SET NULL,
    source_file_id BIGINT,
    speciality_code TEXT,
    admission_year INTEGER,
    source_data JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_excel_processor_legacy_group_cohort
    ON excel_processor_legacy_student_groups(group_id);
