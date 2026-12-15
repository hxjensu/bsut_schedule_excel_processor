-- Current unresolved equipment links. Original rows and source workbook bytes
-- remain in the source archive; these records can be matched on a later import.
CREATE TABLE IF NOT EXISTS excel_processor_pending_room_equipment (
    fingerprint TEXT PRIMARY KEY,
    source_file_id BIGINT,
    room_code TEXT,
    equipment_code TEXT,
    reason TEXT NOT NULL,
    source_data JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_excel_processor_pending_room_code
    ON excel_processor_pending_room_equipment(room_code);
