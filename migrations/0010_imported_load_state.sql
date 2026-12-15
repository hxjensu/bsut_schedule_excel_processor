-- Track the last importer-written value so later uploads do not silently
-- overwrite workload changes made by other services or administrators.
CREATE TABLE IF NOT EXISTS excel_processor_imported_load_state (
    requirement_id INTEGER PRIMARY KEY REFERENCES study_load_requirements(id) ON DELETE CASCADE,
    last_imported_hours INTEGER NOT NULL
);
