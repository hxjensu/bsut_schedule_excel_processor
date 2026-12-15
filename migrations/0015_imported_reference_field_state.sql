-- Last source value applied per reference field; protects externally edited data.
CREATE TABLE IF NOT EXISTS excel_processor_imported_reference_field_state (
    entity_type TEXT NOT NULL,
    entity_id INTEGER NOT NULL,
    field_name TEXT NOT NULL,
    last_imported_value JSONB NOT NULL,
    PRIMARY KEY (entity_type, entity_id, field_name)
);
