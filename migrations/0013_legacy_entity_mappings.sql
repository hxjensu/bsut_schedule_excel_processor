-- Legacy identifiers are external keys, not application primary keys.
-- A separate map prevents an import from overwriting unrelated existing rows.
CREATE TABLE IF NOT EXISTS excel_processor_legacy_entities (
    entity_type TEXT NOT NULL,
    external_code TEXT NOT NULL,
    entity_id INTEGER NOT NULL,
    PRIMARY KEY (entity_type, external_code)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_excel_processor_legacy_entity_id
    ON excel_processor_legacy_entities(entity_type, entity_id);
