This folder contains idempotent SQL migrations for the `excel_processor` service.

Usage:

- The runner `apply_migrations.py` will apply any SQL files in lexicographic order
  and record applied filenames in the `excel_processor_migrations` table.
- Concurrent processor replicas serialize migration execution with a PostgreSQL
  session advisory lock; the lock is released when the runner disconnects.
- Migration files should be safe to re-run (use `IF NOT EXISTS`, avoid destructive operations).

Files:
- `0001_create_migrations_table.sql` — creates migration tracking table.
- `0002_create_schemas_table.sql` — creates `excel_processor_schemas` for optional JSON registry.

- `0003_add_external_codes.sql` — adds legacy codes for teachers and buildings.
- `0004_archive_excel_source.sql`, `0006_archive_excel_bytes.sql` — retain parsed sheets and deduplicated original workbook bytes.
- `0005_subject_legacy_full_name.sql` — preserves long subject names alongside the existing API field.
- `0007_speciality_placeholder.sql` — marks incomplete specialties reconstructed from plan links.
- `0008_pending_room_equipment.sql` — keeps equipment awaiting its room or equipment type.
- `0009_legacy_group_ids.sql` — retains legacy group IDs and their current cohort links.
- `0010_imported_load_state.sql` — detects changes to workload hours made outside the importer.
- `0011_pending_assignments.sql` — retains per-semester distribution rows awaiting reconciliation.
- `0012_source_row_positions.sql` — records worksheet row positions for pending equipment and legacy group mappings.
- `0013_legacy_entity_mappings.sql` — maps external legacy codes to database identities without overwriting unrelated records.
- `0014_imported_room_availability_state.sql` — detects room-equipment values changed outside the importer.
- `0015_imported_reference_field_state.sql` — records imported reference values so external edits can be preserved on later uploads.
