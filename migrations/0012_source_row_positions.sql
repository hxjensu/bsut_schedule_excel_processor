-- Preserve exact worksheet row positions for diagnostics and reconciliation.
ALTER TABLE excel_processor_pending_room_equipment ADD COLUMN IF NOT EXISTS source_row_number INTEGER;
ALTER TABLE excel_processor_legacy_student_groups ADD COLUMN IF NOT EXISTS source_row_number INTEGER;
