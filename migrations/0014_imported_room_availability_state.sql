-- Protect room equipment and attribute values edited outside the importer.
CREATE TABLE IF NOT EXISTS excel_processor_imported_room_availability_state (
    availability_id INTEGER PRIMARY KEY REFERENCES room_avialabilities(id) ON DELETE CASCADE,
    last_imported_number INTEGER NOT NULL
);
